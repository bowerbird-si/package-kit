"""Build app distributions on Verify and copy the receipt-bound bytes on Finalize."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import shutil
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from urllib.parse import urlencode

from . import crate_upload
from .app import dockerfile, settings
from .config import APP_TARGETS
from .util import KIT_ROOT, KitError, run

ARCH = dict(zip(APP_TARGETS, ("amd64", "arm64"), strict=True))
# The scaffold Dockerfile uses this index to let BuildKit resolve both platforms.
BASE = "ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391"
# Pulling the same index reference for different platforms can clash in Docker's image store.
SMOKE_MANIFESTS = {
    "amd64": "sha256:b7521181b30c566b297c6b60a0a59124213353c05552c67c76285ffef2866486",
    "arm64": "sha256:0441d7a15b4d567b3e581c598cea45bd2f38cb2834c3b706550c8bebf075064f",
}
BINFMT = "tonistiigi/binfmt@sha256:400a4873b838d1b89194d982c45e5fb3cda4593fbfd7e08a02e76b03b21166f0"
BUILDKIT = "moby/buildkit@sha256:baf6138eb8c37644800c7c913fba051e840ebb9ba13eaf92d92ef9a1712d0b4c"
ARCHIVES_LIMIT = 256 * 1024**2
ARCHIVE_LIMIT = 128 * 1024**2
IMAGE_LIMIT = 512 * 1024**2
METADATA_LIMIT = 1024**2
LAYOUT = "image.oci.tar"
INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
MANIFEST_ACCEPT = (f"{INDEX}, {MANIFEST}, application/vnd.docker.distribution.manifest.list.v2+json,"
                   " application/vnd.docker.distribution.manifest.v2+json")
OCI_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _json(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def _unpack_crate(path, directory):
    # Runs only in Verify, on archives produced by Cargo.
    prefix = path.stem
    with tarfile.open(path, "r:gz") as archive:
        members = archive.getmembers()
        names = set()
        for member in members:
            relative = PurePosixPath(member.name)
            if (not relative.parts or relative.parts[0] != prefix or ".." in relative.parts
                    or relative.as_posix() != member.name or member.name in names or member.sparse is not None
                    or not (member.isfile() or member.isdir())):
                raise KitError(f"{path.name}: unsafe or duplicate crate entry")
            names.add(member.name)
        for member in members:
            target = directory / member.name
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as out, archive.extractfile(member) as file:
                    shutil.copyfileobj(file, out)
                target.chmod(0o644 | (0o111 & member.mode))
    return directory / prefix


def _install(root, settings, version, archives, scratch):
    vendor = scratch / "vendor"
    run(["cargo", "vendor", "--locked", "--versioned-dirs", str(vendor)], root, capture=True)
    vendor.mkdir(exist_ok=True)
    binary = None
    for archive in archives:
        if archive.name == f"{settings.binary}-{version}.crate":
            binary = _unpack_crate(archive, scratch)
            continue
        dep = _unpack_crate(archive, vendor)
        checksums = {path.relative_to(dep).as_posix(): sha(path) for path in dep.rglob("*") if path.is_file()}
        (dep / ".cargo-checksum.json").write_bytes(_json({"package": sha(archive), "files": checksums}))
    if binary is None:
        raise KitError("the verified crate bundle lacks the application")
    for name in ("Cargo.lock", *settings.assets, *settings.licences):
        file = binary / name
        if not file.is_file():
            raise KitError(f"packaged application lacks {name}")
        if name != "Cargo.lock" and sha(file) != sha(settings.crate_dir / name):
            raise KitError(f"packaged application has different bytes for {name}")
    run(["rustup", "toolchain", "install", settings.msrv, "--profile", "minimal"], scratch)
    # A directory source provides the actual verified sibling crates before they exist on crates.io.
    # Run outside the checkout with a fresh Cargo home and no access to the build's target directory.
    run(["cargo", f"+{settings.msrv}", "--config", 'source.crates-io.replace-with="verified"',
         "--config", f"source.verified.directory={json.dumps(str(vendor))}", "install", "--locked", "--offline",
         "--path", str(binary), "--bin", settings.binary, "--root", str(scratch / "install")], scratch,
        env={"CARGO_HOME": str(scratch / "cargo-home"), "CARGO_TARGET_DIR": str(scratch / "install-target")})
    with tempfile.TemporaryDirectory(dir=scratch) as empty:
        run([str(scratch / "install" / "bin" / settings.binary), *settings.smoke], Path(empty))


def artifact_dir(directory, channel):
    return directory.with_name(directory.name + "-" + channel)


def archive_name(binary, version, target):
    return f"{binary}-{version}-{target}.tar.gz"


def expected(cfg, version):
    app = cfg.app
    return {"channels": ["crates.io"] + (["binaries"] if app.binaries else []) + (["image"] if app.image else []),
            "bin": app.bin, "targets": list(app.targets),
            "archives": {archive_name(app.bin, version, target): None for target in app.targets} if app.binaries else {},
            "image": {"name": f"ghcr.io/bowerbird-si/{cfg.name}"} if app.image else None}


def _build_tools(root, targets):
    compiler = run(["rustc", "--version"], root, capture=True).stdout.split()[1]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", compiler):
        raise KitError("app releases require a stable Rust toolchain")
    run(["rustup", "target", "add", "--toolchain", compiler, *targets], root)
    if APP_TARGETS[1] in targets:
        if not shutil.which("aarch64-linux-gnu-gcc"):
            if os.environ.get("GITHUB_ACTIONS") != "true":
                raise KitError("install aarch64-linux-gnu-gcc to verify the arm64 archive")
            run(["sudo", "apt-get", "update"], root)
            run(["sudo", "apt-get", "install", "-y", "gcc-aarch64-linux-gnu"], root)
        # Run the digest-pinned QEMU installer once on the Docker host, not on the target platform.
        if os.environ.get("GITHUB_ACTIONS") == "true":
            run(["docker", "run", "--privileged", "--rm", BINFMT, "--install", "arm64"], root)
    return compiler


def build(root, cfg, directory, version, archives):
    spec = settings(root, cfg)
    app = cfg.app
    record = expected(cfg, version)
    with tempfile.TemporaryDirectory() as temp:
        scratch = Path(temp)
        _install(root, spec, version, archives, scratch)
        if not app.binaries and not app.image:
            return record
        compiler = _build_tools(root, app.targets)
        for target in app.targets:
            arch = ARCH[target]
            stage = scratch / "context" / arch
            stage.mkdir(parents=True)
            build_dir = scratch / "target"
            env = {"CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER": "aarch64-linux-gnu-gcc",
                   "CC_aarch64_unknown_linux_gnu": "aarch64-linux-gnu-gcc",
                   "AR_aarch64_unknown_linux_gnu": "aarch64-linux-gnu-ar"}
            run(["cargo", f"+{compiler}", "build", "--release", "--locked", "--target", target, "--target-dir", str(build_dir),
                 "-p", spec.binary, "--bin", spec.binary], root, env=env)
            binary = stage / spec.binary
            shutil.copy2(build_dir / target / "release" / spec.binary, binary)
            for name in ("LICENSE", "NOTICE", *spec.assets, *spec.licences):
                source = root / name if name in {"LICENSE", "NOTICE"} else spec.crate_dir / name
                dest = stage / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
            smoke_base = f"{BASE.split('@', 1)[0]}@{SMOKE_MANIFESTS[arch]}"
            run(["docker", "run", "--rm", "--platform", f"linux/{arch}", "--network", "none",
                 "--mount", f"type=bind,src={stage},dst=/opt/app,readonly", "--workdir", "/opt/app",
                 "--entrypoint", f"/opt/app/{spec.binary}", smoke_base, *spec.smoke], root)
            if app.binaries:
                output = artifact_dir(directory, "binaries")
                output.mkdir(exist_ok=True)
                name = archive_name(spec.binary, version, target)
                with tarfile.open(output / name, "w:gz") as archive:
                    archive.add(stage, arcname=name.removesuffix(".tar.gz"))
                if crate_upload.file_size(output / name) > ARCHIVE_LIMIT:
                    raise KitError(f"{name} exceeds the binary archive size limit")
                record["archives"][name] = sha(output / name)
        if app.binaries and sum(crate_upload.file_size(p) for p in output.iterdir()) > ARCHIVES_LIMIT:
            raise KitError("verified binary archives exceed their aggregate size limit")
        if app.image:
            output = artifact_dir(directory, "image")
            output.mkdir()
            recipe = scratch / "Dockerfile"
            recipe.write_text(dockerfile(root).read_text().rstrip() + "\n"
                              'ARG TARGETARCH\n'
                              f'LABEL org.opencontainers.image.source="https://github.com/bowerbird-si/{cfg.name}"\n'
                              'COPY ${TARGETARCH}/ /opt/app/\n')
            builder = f"kit-app-{os.getpid()}"
            # Only the builder itself runs on the Docker host. It resolves the recipe's base
            # in its own content store and exports the target images to a tar, not to the host store.
            run(["docker", "buildx", "create", "--name", builder, "--driver", "docker-container",
                 "--driver-opt", f"image={BUILDKIT}"], scratch)
            try:
                run(["docker", "buildx", "build", "--builder", builder,
                     "--platform", ",".join(f"linux/{ARCH[target]}" for target in app.targets),
                     "--provenance=false", "--sbom=false", "--file", str(recipe),
                     "--output", f"type=oci,oci-mediatypes=true,dest={output / LAYOUT}",
                     str(scratch / "context")], scratch)
            finally:
                run(["docker", "buildx", "rm", builder], scratch, check=False)
            layout = scratch / "layout"
            unpack_layout(output / LAYOUT, layout)
            digest = canonical_index(layout, app.targets)
            # Save the normalized layout so ORAS can copy a single root index by digest, even for one target.
            with tarfile.open(output / LAYOUT, "w") as archive:
                for path in sorted(layout.rglob("*")):
                    if path.is_file():
                        archive.add(path, arcname=path.relative_to(layout), recursive=False)
            if crate_upload.file_size(output / LAYOUT) > IMAGE_LIMIT:
                raise KitError("OCI layout exceeds its size limit")
            record["image"]["digest"] = digest
    return record


def unpack_layout(path, directory):
    """Extract only bounded, flat OCI metadata and SHA-addressed regular blobs."""
    if crate_upload.file_size(path) > IMAGE_LIMIT:
        raise KitError("OCI layout exceeds its size limit")
    directory.mkdir()
    with tarfile.open(path, "r:") as archive:
        seen = set()
        total = 0
        for count, member in enumerate(archive):
            name = member.name
            if count >= 1024 or name in seen:
                raise KitError("too many or duplicate OCI layout entries")
            seen.add(name)
            if member.isdir() and name in (".", "blobs", "blobs/sha256"):
                continue
            root_file = name in ("index.json", "oci-layout")
            if (not member.isfile() or member.sparse is not None
                    or not (root_file or re.fullmatch(r"blobs/sha256/[0-9a-f]{64}", name))
                    or not 0 <= member.size <= (METADATA_LIMIT if root_file else IMAGE_LIMIT)):
                raise KitError("unexpected OCI layout entry")
            total += member.size
            if total > IMAGE_LIMIT:
                raise KitError("OCI layout exceeds its extracted size limit")
            dest = directory / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, dest.open("xb") as file:
                shutil.copyfileobj(source, file)
            if not root_file and sha(dest) != dest.name:
                raise KitError("OCI blob differs from its digest")
    if json.loads(_metadata(directory / "oci-layout")) != {"imageLayoutVersion": "1.0.0"}:
        raise KitError("unsupported OCI layout version")


def _metadata(path):
    return crate_upload.read_regular(path, METADATA_LIMIT, "OCI metadata")


def blob(layout, descriptor):
    digest = descriptor.get("digest")
    size = descriptor.get("size")
    if (not isinstance(digest, str) or not OCI_DIGEST.fullmatch(digest)
            or type(size) is not int or size < 0 or descriptor.get("urls") or "data" in descriptor):
        raise KitError("invalid or external OCI descriptor")
    path = layout / "blobs" / "sha256" / digest[7:]
    if crate_upload.file_size(path) != size:
        raise KitError("OCI descriptor differs from the verified blob size")
    return path


def _platforms(layout, descriptors, targets):
    platforms = []
    for descriptor in descriptors:
        if descriptor.get("mediaType") != MANIFEST:
            raise KitError("OCI index must contain only image manifests")
        manifest = json.loads(_metadata(blob(layout, descriptor)))
        if manifest.get("schemaVersion") != 2 or manifest.get("mediaType", MANIFEST) != MANIFEST:
            raise KitError("unsupported OCI image manifest")
        cfg = json.loads(_metadata(blob(layout, manifest["config"])))
        platform = (cfg.get("os"), cfg.get("architecture"))
        declared = descriptor.get("platform")
        if platform not in {("linux", ARCH[target]) for target in targets}:
            raise KitError("OCI image configuration has an unexpected platform")
        if declared and (declared.get("os"), declared.get("architecture")) != platform:
            raise KitError("OCI descriptor platform differs from its image config")
        for layer in manifest["layers"]:
            blob(layout, layer)
        platforms.append(platform)
    if sorted(platforms) != sorted(("linux", ARCH[target]) for target in targets):
        raise KitError("OCI index platforms differ from the verified targets")
    return [{"os": system, "architecture": arch} for system, arch in platforms]


def canonical_index(layout, targets):
    index = json.loads(_metadata(layout / "index.json"))
    descriptors = index["manifests"]
    if len(descriptors) == 1 and descriptors[0].get("mediaType") == INDEX:
        descriptors = json.loads(_metadata(blob(layout, descriptors[0])))["manifests"]
    platforms = _platforms(layout, descriptors, targets)
    data = _json({"schemaVersion": 2, "mediaType": INDEX, "manifests": [
        {"mediaType": MANIFEST, "digest": d["digest"], "size": d["size"], "platform": platform}
        for d, platform in zip(descriptors, platforms, strict=True)]})
    digest = hashlib.sha256(data).hexdigest()
    (layout / "blobs" / "sha256" / digest).write_bytes(data)
    descriptor = {"mediaType": INDEX, "digest": f"sha256:{digest}", "size": len(data)}
    (layout / "index.json").write_bytes(_json({"schemaVersion": 2, "manifests": [descriptor]}))
    return descriptor["digest"]


def check_layout(layout, targets, digest):
    index = json.loads(_metadata(layout / "index.json"))
    roots = index["manifests"]
    if len(roots) != 1 or roots[0].get("mediaType") != INDEX or roots[0].get("digest") != digest:
        raise KitError("OCI layout index differs from the verified digest")
    path = blob(layout, roots[0])
    data = _metadata(path)
    if f"sha256:{hashlib.sha256(data).hexdigest()}" != digest:
        raise KitError("OCI layout index differs from the verified digest")
    index = json.loads(data)
    if index.get("mediaType") != INDEX or index.get("schemaVersion") != 2:
        raise KitError("verified OCI subject is not an image index")
    _platforms(layout, index["manifests"], targets)
    return path


def validate(record, repo, version, cfg=None):
    """Validate the manifest before using any field as a filename or registry reference."""
    if not isinstance(record, dict) or record.keys() != {"channels", "bin", "targets", "archives", "image"}:
        raise KitError("invalid application release manifest")
    from .config import NAME_RE
    binary, targets, archives, image = (record[k] for k in ("bin", "targets", "archives", "image"))
    if (not isinstance(binary, str) or not NAME_RE.fullmatch(binary) or not isinstance(targets, list)
            or not targets or any(t not in APP_TARGETS for t in targets) or len(set(targets)) != len(targets)
            or not isinstance(archives, dict)):
        raise KitError("invalid application binary or targets in verified manifest")
    wanted = {archive_name(binary, version, target) for target in targets}
    if archives and (archives.keys() != wanted or any(
            not isinstance(d, str) or not crate_upload.SHA256.fullmatch(d) for d in archives.values())):
        raise KitError("invalid archive names or digests in verified manifest")
    if image is not None and (not isinstance(image, dict) or image.keys() != {"name", "digest"}
            or image["name"] != f"ghcr.io/{repo}" or not isinstance(image["digest"], str)
            or not OCI_DIGEST.fullmatch(image["digest"])):
        raise KitError("invalid image destination or digest in verified manifest")
    channels = ["crates.io"] + (["binaries"] if archives else []) + (["image"] if image else [])
    if record["channels"] != channels:
        raise KitError("verified application channels differ from its verified assets")
    if cfg is not None:
        want = expected(cfg, version)
        if (record["bin"], record["targets"], channels) != (want["bin"], want["targets"], want["channels"]):
            raise KitError("verified application channels or targets differ from kit.toml")
    return record


def channels(record):
    return [channel for channel in record["channels"] if channel != "crates.io"] if record else []


def check_archives(directory, archive_digests):
    paths = [directory / name for name in sorted(archive_digests)]
    if {p.name for p in directory.iterdir()} != archive_digests.keys():
        raise KitError("unexpected binary archives")
    sizes = [crate_upload.file_size(p) for p in paths]
    if sum(sizes) > ARCHIVES_LIMIT or any(size > ARCHIVE_LIMIT for size in sizes):
        raise KitError("verified binary archives exceed their size limit")
    for path in paths:
        if sha(path) != archive_digests[path.name]:
            raise KitError(f"{path.name} differs from the verified digest")
    return paths


def _registry_request(url, authorization, *, accept=None, redirect=False, timeout=30):
    headers = {"User-Agent": "bowerbird-kit", "Cache-Control": "no-cache"}
    if accept:
        headers["Accept"] = accept
    request = urllib.request.Request(url, headers=headers)
    if authorization:
        request.add_unredirected_header("Authorization", authorization)
    # GHCR blob downloads can redirect to signed storage URLs. Never forward our credential.
    opener = urllib.request.build_opener() if redirect else urllib.request.build_opener(crate_upload.NoRedirect())
    with opener.open(request, timeout=timeout) as reply:
        return crate_upload._response_bytes(reply, METADATA_LIMIT)


def _missing_package(api):
    from .release_setup import request_json
    name = api.repo.partition("/")[2]
    return request_json(f"https://api.github.com/orgs/bowerbird-si/packages/container/{name}",
                        token=api.token) is None


def _request_registry_token(repo, scope, authorization, *, timeout=30):
    params = urlencode({"service": "ghcr.io", "scope": f"repository:{repo}:{scope}"})
    data = json.loads(_registry_request(f"https://ghcr.io/token?{params}", authorization, timeout=timeout))
    token = data.get("token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token or any(char.isspace() for char in token):
        raise ValueError("GHCR did not return a registry token")
    return f"Bearer {token}"


def _registry_manifest_digest(repo, reference, token, *, timeout=30):
    data = _registry_request(f"https://ghcr.io/v2/{repo}/manifests/{reference}", token,
                             accept=MANIFEST_ACCEPT, timeout=timeout)
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def _registry_token(api, name, *, writing=False):
    repo = name.removeprefix("ghcr.io/")
    if repo != api.repo or not re.fullmatch(r"bowerbird-si/[a-z][a-z0-9-]+", repo):
        raise KitError("unexpected GHCR release destination")
    actor = os.environ.get("GITHUB_ACTOR", "")
    auth = None
    if api.token:
        auth = "Basic " + base64.b64encode(f"{actor}:{api.token}".encode()).decode()
    scope = "pull,push" if writing else "pull"
    try:
        return _request_registry_token(repo, scope, auth)
    except urllib.error.HTTPError as error:
        # GHCR can deny a token before the package exists. Only treat this as missing
        # when the GitHub Packages API also finds no package under the same credential.
        if error.code in (401, 403, 404) and _missing_package(api):
            return None
        raise KitError(f"GHCR authentication failed (HTTP {error.code})") from error


def _registry_read(repo, path, token, *, accept=None, redirect=False):
    try:
        return _registry_request(f"https://ghcr.io/v2/{repo}/{path}", token, accept=accept, redirect=redirect)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise KitError(f"could not check GHCR {path} (HTTP {error.code})") from error


def registry_index(api, name, reference, *, writing=False):
    """Read the actual GHCR manifest bytes, never trusting a tag or digest header alone."""
    token = _registry_token(api, name, writing=writing)
    if token is None:
        return None
    try:
        return _registry_manifest_digest(api.repo, reference, token)
    except urllib.error.HTTPError as error:
        if error.code == 404 or error.code in (401, 403) and _missing_package(api):
            return None
        raise KitError(f"could not check GHCR manifest (HTTP {error.code})") from error


def require_public_image(image, version):
    """Check that an anonymous pull sees the receipt-bound version tag."""
    repo = image["name"].removeprefix("ghcr.io/")
    for delay in (0, 15, 15, 15):
        if delay:
            time.sleep(delay)
        try:
            token = _request_registry_token(repo, "pull", None, timeout=5)
            digest = _registry_manifest_digest(repo, version, token, timeout=5)
        except urllib.error.HTTPError as error:
            failure = f"HTTP {error.code}"
            error.close()
        except (OSError, http.client.HTTPException, ValueError):
            failure = "no valid response from GHCR"
        else:
            if digest != image["digest"]:
                raise KitError(f"{image['name']}:{version} points at a different digest ({digest})")
            return
    name = repo.partition("/")[2]
    raise KitError(f"{image['name']}:{version} could not be pulled anonymously ({failure}). "
                   f"In https://github.com/orgs/bowerbird-si/packages/container/{name}/settings, "
                   "set the package visibility to Public, then re-run the release with recover=true")


def image_bundles(api, image):
    """Fetch Sigstore bundles from GHCR using native referrers or its fallback index tag."""
    token = _registry_token(api, image["name"])
    if token is None:
        return
    subject = image["digest"]
    seen = set()
    for path in (f"referrers/{subject}", f"manifests/{subject.replace(':', '-')}"):
        index = _registry_read(api.repo, path, token, accept=INDEX)
        if index is None:
            continue
        manifests = json.loads(index)["manifests"]
        if not isinstance(manifests, list) or len(manifests) > 64:
            raise KitError("too many GHCR image referrers")
        for descriptor in manifests:
            digest = descriptor.get("digest")
            if (descriptor.get("mediaType") != MANIFEST or not OCI_DIGEST.fullmatch(str(digest))
                    or digest in seen):
                continue
            seen.add(digest)
            manifest = _registry_read(api.repo, f"manifests/{digest}", token, accept=MANIFEST)
            if manifest is None or f"sha256:{hashlib.sha256(manifest).hexdigest()}" != digest:
                raise KitError("GHCR referrer manifest differs from its digest")
            doc = json.loads(manifest)
            if doc.get("subject", {}).get("digest") != subject:
                continue
            for layer in doc["layers"]:
                layer_digest = layer.get("digest")
                if not re.fullmatch(r"application/vnd\.dev\.sigstore\.bundle\.v[0-9.]+\+json", layer.get("mediaType", "")):
                    continue
                if not OCI_DIGEST.fullmatch(str(layer_digest)):
                    raise KitError("invalid Sigstore bundle digest in GHCR")
                data = _registry_read(api.repo, f"blobs/{layer_digest}", token, redirect=True)
                if data is None or f"sha256:{hashlib.sha256(data).hexdigest()}" != layer_digest:
                    raise KitError("GHCR Sigstore bundle differs from its digest")
                yield json.loads(data)


def image_present(api, image, version, *, writing=False):
    actual = registry_index(api, image["name"], version, writing=writing)
    if actual is not None and actual != image["digest"]:
        raise KitError(f"{image['name']}:{version} points at a different digest ({actual})")
    return actual is not None


ORAS_VERSION = "1.4.0"
ORAS_SHA = "d8e1dce2fd8ce996f1d901845b688eb0cf505a6082897606f053825bb47935d1"


def _oras(directory):
    archive = directory / "oras.tar.gz"
    url = f"https://github.com/oras-project/oras/releases/download/v{ORAS_VERSION}/oras_{ORAS_VERSION}_linux_amd64.tar.gz"
    with urllib.request.urlopen(url, timeout=60) as reply:
        archive.write_bytes(crate_upload._response_bytes(reply, 20 * 1024**2))
    if sha(archive) != ORAS_SHA:
        raise KitError("ORAS download differs from its pinned SHA-256")
    binary = directory / "oras"
    with tarfile.open(archive, "r:gz") as package:
        member = package.getmember("oras")
        if not member.isfile() or not 0 < member.size <= 32 * 1024**2:
            raise KitError("unexpected ORAS executable")
        with package.extractfile(member) as source, binary.open("xb") as dest:
            shutil.copyfileobj(source, dest)
    binary.chmod(0o700)
    return binary


def _oras_registry(api, name, oras, command, *args, timeout, cwd=KIT_ROOT):
    authorization = _registry_token(api, name, writing=True)
    if not authorization:
        raise KitError("could not obtain a scoped GHCR push token")
    # ORAS consumes a GHCR bearer token as a registrytoken, not a Docker
    # identity token (which would be exchanged again as a refresh token).
    # Pass a private anonymous file descriptor, never a secret on argv or disk.
    with os.fdopen(os.memfd_create("kit-ghcr", os.MFD_CLOEXEC), "w+b") as credential:
        credential.write(_json({"auths": {"ghcr.io": {"registrytoken": authorization.removeprefix("Bearer ")}}}))
        credential.flush()
        credential.seek(0)
        flag = "--to-registry-config" if command == "cp" else "--registry-config"
        fd = credential.fileno()
        run([str(oras), command, flag, f"/proc/self/fd/{fd}", *args], cwd,
            env={"PATH": os.defpath}, inherit_env=False, pass_fds=(fd,), timeout=timeout)


def push_image(api, image, version, layout, guard):
    """Copy the exact OCI graph. Never build or start a container with publish credentials."""
    if not api.token or not os.environ.get("GITHUB_ACTOR"):
        raise KitError("GHCR publishing requires the workflow token and actor")
    name, digest = image["name"], image["digest"]
    if not image_present(api, image, version, writing=True):
        with tempfile.TemporaryDirectory() as temp:
            oras = _oras(Path(temp))
            # Upload by digest first, then recheck the version tag before pointing it at the exact index.
            _oras_registry(api, name, oras, "cp", "--from-oci-layout", f"{layout}@{digest}",
                           f"{name}@{digest}", timeout=600)
            guard()
            if not image_present(api, image, version, writing=True):
                _oras_registry(api, name, oras, "tag", f"{name}@{digest}", version, timeout=120)
    if not image_present(api, image, version, writing=True):
        raise KitError("pushed GHCR index is missing")


def push_attestation(api, image, version, bundle, guard):
    if not image_present(api, image, version, writing=True):
        raise KitError("verified image is missing from GHCR")
    # The pinned action emits one Sigstore bundle for this one digest.
    if not bundle.is_file() or bundle.stat().st_size > METADATA_LIMIT:
        raise KitError("expected a bounded Sigstore bundle")
    data = json.loads(bundle.read_bytes())
    media = data.get("mediaType", "") if isinstance(data, dict) else ""
    if not re.fullmatch(r"application/vnd\.dev\.sigstore\.bundle\.v[0-9.]+\+json", media):
        raise KitError("unexpected Sigstore bundle media type")
    name = image["name"]
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        oras = _oras(directory)
        path = directory / "bundle.json"
        path.write_bytes(_json(data))
        guard()
        _oras_registry(api, name, oras, "attach", "--artifact-type", media, f"{name}@{image['digest']}",
                       f"{path.name}:{media}", timeout=120, cwd=directory)
