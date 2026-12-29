"""Verify and publish a reviewed package commit."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import zipfile
from pathlib import Path
from urllib.parse import quote

from . import app_release, ci, config, crate_upload, go_proxy, oss_check, release, release_setup, release_target
from .util import KIT_ROOT, KitError, git, kit_commit, kit_version, run


def _output(**values):
    if path := os.environ.get("GITHUB_OUTPUT"):
        with Path(path).open("a") as out:
            for name, value in values.items():
                print(f"{name}={value}", file=out)


def changelog_notes(root, version, crate_name=None):
    release._version(version)
    return _changelog_notes(release_target.changelog(root, crate_name).read_text(), version)


def _changelog_notes(changelog, version):
    changelog = changelog.replace("\r\n", "\n")
    pattern = rf"(?m)^## \[{re.escape(version)}\](?=[ \t]|$).*$"
    headings = list(re.finditer(pattern, changelog))
    heading = None
    if len(headings) == 1:
        heading = re.fullmatch(r"## \[.+\] - ([0-9]{4}-[0-9]{2}-[0-9]{2})[ \t]*", headings[0][0])
    if not heading:
        raise KitError(f"CHANGELOG.md needs one dated '## [{version}] - YYYY-MM-DD' section")
    try:
        dt.date.fromisoformat(heading[1])
    except ValueError as error:
        raise KitError(f"invalid changelog date: {heading[1]}") from error
    notes = re.split(r"(?m)^## ", changelog[headings[0].end():], maxsplit=1)[0].strip()
    return notes or headings[0][0]


def crates(root, version=None, crate_name=None):
    top, members = oss_check.cargo_manifests(root)
    if version is not None or crate_name:
        release_target.member(root, config.load(root), crate_name)
    if version is not None and release._rust_files(root, version, crate_name):
        raise KitError(f"Cargo manifest versions and workspace dependency requirements must match {version}")
    names, excluded = [], []
    for _, manifest in members:
        name = manifest["package"]["name"]
        if not oss_check.publishable(manifest) or (crate_name and name != crate_name):
            excluded.append(name)
        elif isinstance(publish := manifest["package"].get("publish"), list) and "crates-io" not in publish:
            raise KitError(f"{name} cannot be published to crates.io")
        else:
            if version is not None and oss_check._field(manifest, top, "version") != version:
                raise KitError(f"Cargo manifest for {name} must declare version {version}")
            names.append(name)
    if excluded and (root / "kit.toml").is_file() and config.load(root).app:
        raise KitError("every app-port crate must publish to crates.io")
    if not names:
        raise KitError("there are no publishable workspace crates")
    return sorted(names), sorted(excluded)


def go_tags(root, version, repo=None):
    major, _, _ = release._version(version)
    tags = {}
    for module in ci.go_modules(root):
        path = oss_check.go_module(module).strip('"')
        suffix = re.search(r"/v([0-9]+)$", path)
        if not path or (major >= 2 and (not suffix or suffix[1] != str(major))) or (major < 2 and suffix):
            raise KitError(f"{(module / 'go.mod').relative_to(root)}: module path does not match v{major}")
        prefix = ci.go_tag_prefix(root, module)
        if repo:
            expected = f"github.com/{repo}/{prefix}".rstrip("/")
            if major >= 2:
                expected += f"/v{major}"
            if path != expected:
                raise KitError(f"{(module / 'go.mod').relative_to(root)}: module path must be {expected}")
        tag = f"{prefix}v{version}"
        if tag in tags or any(path == existing for existing, _ in tags.values()):
            raise KitError(f"{path}: duplicate module path or tag {tag}")
        tags[tag] = (path, module)
    if f"v{version}" not in tags:
        raise KitError("no root Go module found")
    return tags


def _branch():
    # A local bootstrap always uses main, regardless of the caller's checkout.
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return "main"
    ref = os.environ.get("GITHUB_REF", "")
    if ref == "refs/heads/main":
        return "main"
    branch = ref.removeprefix("refs/heads/")
    if branch != ref and release.SUPPORT_BRANCH.fullmatch(branch):
        if os.environ.get("GITHUB_REF_PROTECTED") != "true":
            raise KitError("support branch must be protected")
        return branch
    raise KitError("publishing requires a workflow_dispatch run on main or release/X.Y")


def _dispatch(repo, head):
    if (os.environ.get("GITHUB_ACTIONS"), os.environ.get("GITHUB_EVENT_NAME")) != ("true", "workflow_dispatch"):
        raise KitError("publishing requires a workflow_dispatch run on main or release/X.Y")
    if os.environ.get("GITHUB_SHA") != head or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise KitError("HEAD differs from the dispatched or verified commit")
    if os.environ.get("GITHUB_REPOSITORY", "").lower() != repo or (
            os.environ.get("GITHUB_WORKFLOW_REF") != f"{repo}/.github/workflows/release.yml@refs/heads/{_branch()}"):
        raise KitError("release workflow must run in the package repository")


def _candidate(root, expected=None, *, publish=False):
    cfg = config.load(root)
    env = _child_env() if publish else None
    head = git(["rev-parse", "HEAD"], root, env=env)
    actions = os.environ.get("GITHUB_ACTIONS") == "true"
    repo = f"bowerbird-si/{cfg.name}"
    if actions or publish:
        _dispatch(repo, expected if publish and expected else head)
        if publish and expected != head:
            raise KitError("HEAD differs from the dispatched or verified commit")
        if cfg.kit_commit != kit_commit(env=env):
            raise KitError("the checked out kit differs from the kit.toml pin")
        if publish or _branch() != "main":
            # The release environment's branch policy is enforced by GitHub on each job that names it;
            # `kit release --setup` checks its configuration. Runs don't read it.
            _require_current_head(release_setup.GitHub(repo, root, public=True), head)
    if git(["status", "--porcelain", "--untracked-files=all"], root, env=env):
        raise KitError("release checks require a clean, committed package checkout")
    return cfg, head, repo


def _require_current_head(api, head):
    branch = _branch()
    if branch == "main":
        ref = api("git/ref/heads/main")
        current = ref and ref["object"]["sha"]
    else:
        info = api(f"branches/{quote(branch, safe='')}")
        if not info or info.get("name") != branch or info.get("protected") is not True:
            raise KitError(f"{branch} must be protected")
        current = info["commit"]["sha"]
    if current != head:
        raise KitError(f"{branch} no longer points to the verified commit")


def _check_bump(root, language, version, prefixes, notes, crate_name=None):
    branch = _branch()
    backport = branch != "main"
    go_bases = None
    selection = {"crate_name": crate_name} if crate_name else {}
    if language == "go":
        head = git(["rev-parse", "HEAD"], root)
        for prefix in prefixes:
            target = f"{prefix}v{version}"
            tagged = git(["rev-parse", "--verify", f"refs/tags/{target}^{{commit}}"], root, check=False)
            if tagged and tagged != head:
                raise KitError(f"{target} already points to a different commit")
        go_bases = ci.go_baselines(root, exclude_version=version)
    if backport:
        line = branch.removeprefix("release/")
        patch = release.support_patch(root, line, prefixes, exclude_version=version, go_bases=go_bases)
        if version != patch:
            raise KitError(f"{branch} requires the next patch {patch}")
    if language == "go":
        tag, base = release._go_changelog_base(go_bases)
        api_bump = ci.required_bump(root, exclude_version=version, go_bases=go_bases, backport=backport)
    else:
        tags = []
        for prefix in prefixes:
            tag = ci.latest_tag(root, prefix)
            if tag == f"{prefix}v{version}":
                if git(["rev-parse", f"{tag}^{{commit}}"], root) != git(["rev-parse", "HEAD"], root):
                    raise KitError(f"{tag} already points to a different commit")
                tag = ci.latest_tag(root, prefix, exclude_version=version)
            if tag:
                tags.append((tag, tag[len(prefix) + 1:]))
        tag, base = max(tags, key=lambda pair: release._version(pair[1]), default=(None, None))
        api_bump = ci.required_bump(root, exclude_version=version, **selection)
    if not base and language == "rust" and api_bump:
        base = max(ci.rust_registry_baselines(root, exclude_version=version, **selection).values(),
                   key=release._version, default=None)
    if not base:
        if release._version(version) < (0, 1, 0):
            raise KitError("a first release must be at least 0.1.0")
        return
    crate_path = release_target.changelog(root, crate_name).parent if crate_name else None
    _, breaking, feature = release._draft(root, tag, crate_path=crate_path)
    breaking |= bool(re.search(r"(?m)^\s*[-*] \*\*Breaking:\*\*", notes))
    bump = max(release._commit_bump(base, breaking, feature), api_bump, key=ci.BUMP_ORDER.__getitem__)
    minimum = release.bump_version(base, bump)
    if release._version(version) < release._version(minimum):
        raise KitError(f"version {version} is below the required {minimum}")


def _sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _artifact_digest(artifacts):
    rows = [f"{path.name} {_sha(path)}" for path in sorted(artifacts)]
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()


def _rust_artifacts(directory, names, version):
    return [directory / f"{name}-{version}.crate" for name in names]


def _preview_archives(build_dir, names, version):
    # Cargo publish leaves the upload bytes in its scratch area. Only cargo
    # package copies them to target/package (the public artifact directory).
    return _rust_artifacts(Path(build_dir) / "package" / "tmp-crate", names, version)


def _selection(excluded):
    return [option for name in excluded for option in ("--exclude", name)]


def _rust_verify(root, directory, version, names, excluded, cfg):
    top, members = oss_check.cargo_manifests(root)
    notices = {m["package"]["name"]: oss_check.icon_licence_files(m, top, cfg)
               for _, m in members if oss_check.publishable(m)}
    # Pin the compiler for the packaging and dry-run invocations.
    compiler = run(["rustc", "--version"], root, capture=True).stdout.split()[1]
    release._version(compiler)
    print(f"Release Rust toolchain: {compiler}")
    env = {"RUSTUP_TOOLCHAIN": compiler} if os.environ.get("GITHUB_ACTIONS") == "true" else {}
    common = ["--workspace", "--locked", "--registry", "crates-io", *_selection(excluded)]
    with tempfile.TemporaryDirectory() as temp:
        env["CARGO_BUILD_BUILD_DIR"] = temp
        run(["cargo", "package", *common, "--target-dir", temp], root, env=env)
        run(["cargo", "publish", *common, "--target-dir", temp, "--dry-run"], root, env=env)
        sources = _rust_artifacts(Path(temp) / "package", names, version)
        if set((Path(temp) / "package").glob("*.crate")) != set(sources):
            raise KitError("Cargo produced an unexpected set of crate archives")
        if _artifact_digest(_preview_archives(temp, names, version)) != _artifact_digest(sources):
            raise KitError("cargo publish --dry-run produced different archives from cargo package")
        for name, source in zip(names, sources, strict=True):
            archive = directory / source.name
            archive.write_bytes(source.read_bytes())
            with tarfile.open(archive, "r:gz") as tar:
                required = {"LICENSE", "README.md", *notices[name]}
                if cfg.is_port or (root / "NOTICE").is_file():
                    required.add("NOTICE")
                files = {m.name for m in tar if m.isfile()}
                if missing := {name for name in required if f"{archive.stem}/{name}" not in files}:
                    raise KitError(f"{archive.name} lacks {', '.join(sorted(missing))}")
            print(f"Verified crate archive: {archive.name} ({_sha(archive)})")


def _go_consumer(tags, version, *, local):
    env = {"GOWORK": "off", "GOFLAGS": "", "GOENV": "off"}
    if not local:
        env.update(GITHUB_TOKEN="", GH_TOKEN="", ACTIONS_ID_TOKEN_REQUEST_TOKEN="",
                   ACTIONS_ID_TOKEN_REQUEST_URL="", GOPROXY=go_proxy.PROXY, GOPRIVATE="", GONOPROXY="none",
                   GONOSUMDB="none", GOSUMDB="sum.golang.org", GOINSECURE="")
    toolchains = []
    for _, directory in tags.values():
        toolchain = run(["go", "env", "GOVERSION"], directory, env=env, capture=True).stdout.strip()
        if not (match := re.fullmatch(r"go([0-9]+)\.([0-9]+)(?:\.([0-9]+))?", toolchain)):
            raise KitError(f"expected a stable Go toolchain, got {toolchain!r}")
        toolchains.append((tuple(int(part or 0) for part in match.groups()), toolchain))
    env["GOTOOLCHAIN"] = max(toolchains)[1]
    # Resolve and build from an empty consumer module so the package's own
    # go.work, go.mod replacements and vendor directories are out of scope.
    with tempfile.TemporaryDirectory() as temp:
        consumer = Path(temp)
        retry = go_proxy.Retry()

        def consumer_go(*argv, capture=False):
            command = ["go", *argv]
            result = retry.run(lambda: run(command, consumer, env=env, check=False, capture=True))
            if result.returncode or not capture:
                print(result.stdout, end="")
                print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                raise KitError(f"go {' '.join(argv)} failed in the clean release consumer")
            return result

        run(["go", "mod", "init", "example.test/release-consumer"], consumer, env=env)
        for path, directory in tags.values():
            if local:
                run(["go", "mod", "edit", f"-replace={path}={directory}"], consumer, env=env)
            else:
                consumer_go("list", "-m", f"{path}@v{version}")
            run(["go", "mod", "edit", f"-require={path}@v{version}"], consumer, env=env)
        patterns = [f"{path}/..." for path, _ in tags.values()]
        for pattern in patterns:
            packages = consumer_go("list", "-mod=mod", pattern, capture=True).stdout
            if not packages.strip():
                raise KitError(f"no buildable Go packages matched {pattern}")
        consumer_go("build", "-mod=mod", *patterns)
        if not local:
            for path, _ in tags.values():
                resolved = consumer_go("list", "-m", "-f", "{{.Version}}", path, capture=True)
                if resolved.stdout.strip() != f"v{version}":
                    raise KitError(f"consumer did not resolve {path} at v{version}")
        print(f"Built a clean Go consumer for {', '.join(patterns)}.")


def _source_archive(root, directory, head, version):
    archive = directory / f"source-v{version}.tar.gz"
    run(["git", "archive", "--format=tar.gz", f"--prefix=source-v{version}/", f"--output={archive}", head], root,
        env=_child_env(), inherit_env=False)
    return archive


def verify(root, version, directory, crate_name=None):
    cfg, head, repo = _candidate(root)
    notes = changelog_notes(root, version, crate_name)
    tags = go_tags(root, version, repo) if cfg.language == "go" else {}
    names, excluded = crates(root, version, crate_name) if cfg.language == "rust" else ([], [])
    prefixes = [tag.removesuffix(f"v{version}") for tag in tags] or [f"{crate_name}/" if crate_name else ""]

    def enforce_bump():
        _check_bump(root, cfg.language, version, prefixes, notes, crate_name)

    if ci.main(root, [], list_only=False, release_semver=enforce_bump):
        raise KitError("kit ci failed")
    if git(["status", "--porcelain", "--untracked-files=all"], root):
        raise KitError("kit ci changed the package checkout")
    directory.mkdir(parents=True, exist_ok=True)
    if cfg.language == "rust":
        _rust_verify(root, directory, version, names, excluded, cfg)
        artifacts = _rust_artifacts(directory, names, version)
    else:
        _go_consumer(tags, version, local=True)
        artifacts = []
    app = app_release.build(root, cfg, directory, version, artifacts) if cfg.app else None
    if git(["rev-parse", "HEAD"], root) != head or git(["status", "--porcelain", "--untracked-files=all"], root):
        raise KitError("release verification changed the package checkout")
    if set(directory.iterdir()) != set(artifacts):
        raise KitError("release artifacts directory contains unexpected files")
    digest = ""
    if cfg.language == "rust":
        checksums = {name: _sha(path) for name, path in zip(names, artifacts, strict=True)}
        manifest = directory / MANIFEST
        manifest.write_text(json.dumps({
            "repo": repo, "commit": head, "version": version,
            "run_id": os.environ.get("GITHUB_RUN_ID", ""),
            "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", ""),
            "crates": checksums,
            **({"app": app} if app else {}),
        }, sort_keys=True) + "\n")
        digest = _sha(manifest)
        bundle = _bundle(directory, repo, head, version, digest, os.environ.get("GITHUB_RUN_ID", ""),
                         os.environ.get("GITHUB_RUN_ATTEMPT", ""))
        list(crate_upload.ordered(bundle))
    else:
        digest = _module_digest(tags)
    _output(commit=head, digest=digest, attempt=os.environ.get("GITHUB_RUN_ATTEMPT", ""))
    if app:
        _output(binaries=str(bool(app["archives"])).lower(), image=str(bool(app["image"])).lower())
    print(f"Verified v{version} at {head}.")
    if artifacts:
        print(f"Release artifacts: {directory}")


MANIFEST = "verified.json"
RECEIPT = "receipt.json"
MAX_RELEASE_JSON = 64 * 1024
MAX_BUNDLE_ZIP = 60 * 1024**2
ID = re.compile(r"[1-9][0-9]*")
RECEIPT_TRAILER = "Kit-Release-Receipt:"


def _module_paths(tags):
    return sorted(path for path, _ in tags.values())


def _module_digest(tags):
    return hashlib.sha256(json.dumps(_module_paths(tags)).encode()).hexdigest()


def _read_release_json(path, label):
    if not path.exists():
        raise KitError(f"missing {label}")
    return crate_upload.read_regular(path, MAX_RELEASE_JSON, label)


def _bundle(directory, repo, head, version, digest, run_id, run_attempt, *, approved=None):
    data = _read_release_json(directory / MANIFEST, "verified manifest")
    if hashlib.sha256(data).hexdigest() != digest:
        raise KitError("release manifest differs from verification")
    manifest = json.loads(data)
    if not isinstance(manifest, dict) or tuple(manifest.get(key) for key in (
            "repo", "commit", "version", "run_id", "run_attempt")) != (repo, head, version, run_id, run_attempt):
        raise KitError("verified manifest belongs to a different release run attempt")
    if "app" in manifest:
        app_release.validate(manifest["app"], repo, version)
    checksums = manifest.get("crates")
    if not isinstance(checksums, dict) or not checksums or any(
            not crate_upload.NAME.fullmatch(name) or not isinstance(checksum, str)
            or not crate_upload.SHA256.fullmatch(checksum) for name, checksum in checksums.items()):
        raise KitError("invalid verified crate checksums")
    if approved is not None and sorted(checksums) != approved:
        raise KitError("verified crate names differ from the tag receipt or checked-out Cargo manifests")
    files = _rust_artifacts(directory, checksums, version)
    if {path.name for path in directory.iterdir()} != {MANIFEST, *(path.name for path in files)}:
        raise KitError("release artifacts directory contains an unexpected set of verified files")
    sizes = [crate_upload.file_size(path) for path in files]
    if any(size > crate_upload.MAX_CRATE for size in sizes) or sum(sizes) > crate_upload.MAX_BUNDLE:
        raise KitError("verified crate archives exceed the compressed size limit")
    return [crate_upload.Archive.load(directory, name, version, checksum) for name, checksum in checksums.items()]


def _receipt(repo, head, version, run_id, attempt, artifact, digest, *, crates=None, modules=None, app_artifacts=None):
    return {"repo": repo, "commit": head, "version": version, "run_id": run_id, "run_attempt": attempt,
            "artifact_id": artifact, "digest": digest, "crates": crates, "modules": modules,
            **({"app_artifacts": app_artifacts} if app_artifacts is not None else {})}


def _validate_rust_receipt(receipt, repo, head, version, run_id, attempt, artifact, digest):
    if not isinstance(receipt, dict):
        raise KitError("invalid tag receipt")
    names = receipt.get("crates")
    if (not isinstance(names, list) or not names or
            not all(isinstance(name, str) and crate_upload.NAME.fullmatch(name) for name in names) or
            names != sorted(set(names))):
        raise KitError("invalid crate names in tag receipt")
    app_artifacts = receipt.get("app_artifacts")
    if "app_artifacts" in receipt:
        _validate_app_artifacts(app_artifacts)
    if (not ID.fullmatch(artifact) or not crate_upload.SHA256.fullmatch(digest) or receipt !=
            _receipt(repo, head, version, run_id, attempt, artifact, digest, crates=names, app_artifacts=app_artifacts)):
        raise KitError("tag receipt differs from the verified release bundle")
    return names


def _validate_app_artifacts(artifacts):
    if not isinstance(artifacts, dict) or set(artifacts) - {"binaries", "image"}:
        raise KitError("invalid application artifacts in tag receipt")
    for record in artifacts.values():
        if (not isinstance(record, dict) or record.keys() != {"artifact_id", "zip_digest"}
                or not isinstance(record["artifact_id"], str) or not ID.fullmatch(record["artifact_id"])
                or not isinstance(record["zip_digest"], str) or not crate_upload.SHA256.fullmatch(record["zip_digest"])):
            raise KitError("invalid application artifact ID or SHA-256 in tag receipt")


def _verified_app(directory, cfg, repo, version):
    app = json.loads(_read_release_json(directory / MANIFEST, "verified manifest")).get("app")
    if bool(app is not None) != bool(cfg.app):
        raise KitError("verified manifest and kit.toml differ on the application kind")
    return app_release.validate(app, repo, version, cfg) if cfg.app else None


def _app_artifact_name(channel, attempt, digest):
    return f"release-{channel}-{attempt}-{digest}"


def _match_app_artifacts(receipt, app):
    records = receipt.get("app_artifacts")
    if (app is None) != (records is None) or (records is not None and set(records) != set(app_release.channels(app))):
        raise KitError("application artifacts in the receipt differ from the verified channels")
    return records or {}


def _download_app(api, receipt, app, directory, *, original=None, channels=None):
    records = _match_app_artifacts(receipt, app)
    for channel, record in records.items():
        if channels is not None and channel not in channels:
            continue
        artifact, digest = record["artifact_id"], record["zip_digest"]
        if original is not None:
            _run_artifact_digest(original, _app_artifact_name(channel, receipt["run_attempt"], receipt["digest"]),
                                 artifact, receipt["run_id"], receipt["commit"], expected=digest)
        if channel == "binaries":
            files = dict.fromkeys(app["archives"], app_release.ARCHIVE_LIMIT)
            limit = app_release.ARCHIVES_LIMIT
        else:
            files, limit = {app_release.LAYOUT: app_release.IMAGE_LIMIT}, app_release.IMAGE_LIMIT
        _artifact_files(api, artifact, digest, files, app_release.artifact_dir(directory, channel),
                        limit + 1024**2, expanded_limit=limit)


def _app_assets(app, directory, *, extract=False, check_image=True):
    archives = app_release.check_archives(app_release.artifact_dir(directory, "binaries"), app["archives"]) if app["archives"] else []
    index = None
    if check_image and (image := app["image"]):
        image_dir = app_release.artifact_dir(directory, "image")
        layout = image_dir / "layout"
        if extract:
            app_release.unpack_layout(image_dir / app_release.LAYOUT, layout)
        index = app_release.check_layout(layout, app["targets"], image["digest"])
    return archives, index


def _receipt_binding():
    artifact_id = os.environ.get("RECEIPT_ARTIFACT", "")
    digest = os.environ.get("RECEIPT_DIGEST", "")
    if not ID.fullmatch(artifact_id) or not crate_upload.SHA256.fullmatch(digest):
        raise KitError("missing receipt artifact ID or SHA-256 from the tag job")
    return artifact_id, digest


def _tag_receipt(tag, annotated, expected=None):
    lines = [line for line in annotated.get("message", "").splitlines() if line.startswith(RECEIPT_TRAILER)]
    match = re.fullmatch(rf"{RECEIPT_TRAILER} artifact=({ID.pattern}) sha256=({crate_upload.SHA256.pattern})",
                         lines[0]) if len(lines) == 1 else None
    if not match:
        raise KitError(f"tag {tag} needs exactly one valid {RECEIPT_TRAILER} line")
    binding = match.groups()
    if expected is not None and binding != expected:
        raise KitError(f"tag {tag} receipt binding differs from the tag job output")
    return binding


def _tag_object(api, tag, head=None):
    ref = api(f"git/ref/tags/{quote(tag, safe='/')}")
    if ref is None:
        return None
    obj = ref["object"]
    if obj["type"] != "tag":
        raise KitError(f"existing tag {tag} is not annotated")
    annotated = api(f"git/tags/{obj['sha']}")
    target = annotated.get("object", {}) if annotated else {}
    sha = target.get("sha", "")
    if (target.get("type") != "commit" or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha)
            or (head is not None and sha != head)):
        raise KitError(f"existing tag {tag} does not name the verified commit")
    return annotated


def _tag(api, tag, head, binding):
    artifact_id, digest = binding
    message = f"{tag}\n\n{RECEIPT_TRAILER} artifact={artifact_id} sha256={digest}"
    obj = api("git/tags", method="POST", body={"tag": tag, "message": message, "object": head, "type": "commit"})
    api("git/refs", method="POST", body={"ref": f"refs/tags/{tag}", "sha": obj["sha"]})


def _find_github_release(api, tag):
    records = [row for row in api.pages("releases") if row["tag_name"] == tag]
    if len(records) > 1:
        raise KitError(f"multiple GitHub releases match {tag}; review them before resuming")
    return records[0] if records else None


def _release_assets(api, tag, record, notes, artifacts, *, allow_missing=False):
    if record.get("tag_name") != tag:
        raise KitError(f"GitHub release {tag} has a different tag; review it before resuming")
    if record.get("prerelease") is not False:
        raise KitError(f"GitHub release {tag} is not a stable release; review it before resuming")
    if (record.get("body") or "").strip() != notes:
        raise KitError(f"GitHub release {tag} has different notes; review it before resuming")
    expected = {path.name: f"sha256:{_sha(path)}" for path in artifacts}
    assets = set()
    for asset in api.pages(f"releases/{record['id']}/assets"):
        name = asset["name"]
        if name in assets or name not in expected:
            raise KitError(f"GitHub release {tag} has an unexpected asset {name}")
        if asset.get("digest") != expected[name] or asset["state"] != "uploaded":
            raise KitError(f"GitHub release {tag} has an incomplete or different asset {name}")
        assets.add(name)
    if assets != expected.keys() and not record["draft"] and not allow_missing:
        raise KitError(f"published GitHub release {tag} is missing expected assets")
    return assets


def _check_recovery_release(api, tag):
    record = _find_github_release(api, tag)
    if record and record.get("draft") is not False:
        raise KitError(f"GitHub release {tag} is a draft; review it before recovering")
    if record and record.get("prerelease") is not False:
        raise KitError(f"GitHub release {tag} is not a stable release; review it before recovering")
    return record


SLSA_PROVENANCE = "https://slsa.dev/provenance/v1"
RECOVERY_PROVENANCE = "https://github.com/bowerbird-si/package-kit/attestations/release-recovery/v1"


def _verified_provenance(api, path, bundle_file, predicate_type, *, commit=None):
    identity = f"https://github.com/{api.repo}/{oss_check.RELEASE_WORKFLOW}@refs/heads/{_branch()}"
    command = ["gh", "attestation", "verify", str(path.resolve()), "--hostname", "github.com",
               "--bundle", str(bundle_file), "--repo", api.repo, "--cert-identity", identity,
               "--source-ref", f"refs/heads/{_branch()}", "--predicate-type", predicate_type, "--format", "json"]
    if commit is not None:
        command.extend(["--source-digest", commit, "--signer-digest", commit])
    # The API client may have a write token. gh receives only the bundles and no credentials.
    temp = str(bundle_file.parent)
    env = dict(_child_env(), GH_CONFIG_DIR=temp, XDG_CACHE_HOME=temp, GH_PROMPT_DISABLED="1")
    try:
        result = run(command, KIT_ROOT, env=env, inherit_env=False, check=False, capture=True, timeout=120)
    except subprocess.TimeoutExpired as error:
        raise KitError("gh attestation verify timed out after 120 seconds") from error
    except OSError as error:
        raise KitError(f"could not run gh attestation verify: {error.strerror or error}") from error
    if result.returncode:
        # gh filters the local bundles by predicate and reports an error if none match.
        if (result.returncode == 1 and result.stderr.rstrip().endswith(
                f"Error: no attestations found with predicate type: {predicate_type}")):
            return []
        raise KitError(f"gh attestation verify exited with status {result.returncode}")
    try:
        verified = json.loads(result.stdout)
    except ValueError as error:
        raise KitError("gh attestation verify returned invalid JSON") from error
    if not isinstance(verified, list):
        raise KitError("gh attestation verify returned an unexpected result")
    return verified


def _matches_release_provenance(result, root, tag, receipt, binding):
    try:
        verified = result["verificationResult"]
        statement = verified["statement"]
        predicate = statement["predicate"]
        commit, repo = receipt["commit"], receipt["repo"]
        if statement["predicateType"] == SLSA_PROVENANCE:
            return any(dependency["uri"] == f"git+https://github.com/{repo}@refs/heads/{_branch()}"
                       and dependency["digest"]["gitCommit"] == commit
                       for dependency in predicate["buildDefinition"]["resolvedDependencies"])
        if statement["predicateType"] != RECOVERY_PROVENANCE or (
                predicate["source"] != {"repository": repo, "commit": commit}
                or predicate["tag"] != tag or predicate["verification"] != _predicate_verification(receipt, binding)):
            return False
        certificate = verified["signature"]["certificate"]
        signer = certificate["buildSignerDigest"]
        if (not re.fullmatch(r"[0-9a-f]{40}", signer)
                or signer != certificate["sourceRepositoryDigest"] or signer != predicate["signer"]["commit"]):
            return False
        _require_ancestor(root, commit, signer)
        return True
    except (KeyError, TypeError, KitError):
        return False


def _matching_attestation(api, root, tag, path, receipt, binding, *, subject=None, bundles=None):
    digest = f"sha256:{_sha(path)}"
    with tempfile.TemporaryDirectory() as temp:
        bundle_file = Path(temp) / "bundles.jsonl"
        if bundles is None:
            bundles = (record.get("bundle") for record in
                       api.pages(f"attestations/{digest}", "attestations", allow_missing_first_page=True))
        with bundle_file.open("w") as out:
            for bundle in bundles:
                if isinstance(bundle, dict) and bundle:
                    print(json.dumps(bundle), file=out)
        failures = []
        if bundle_file.stat().st_size:
            for predicate_type, commit in ((SLSA_PROVENANCE, receipt["commit"]), (RECOVERY_PROVENANCE, None)):
                try:
                    verified = _verified_provenance(api, path, bundle_file, predicate_type, commit=commit)
                except KitError as error:
                    failures.append(str(error))
                    continue
                for result in verified:
                    if not _matches_release_provenance(result, root, tag, receipt, binding):
                        continue
                    if subject is None or any(
                            item.get("name") == subject and item.get("digest", {}).get("sha256") == digest[7:]
                            for item in result["verificationResult"]["statement"].get("subject", [])):
                        return True
        if failures:
            detail = "; ".join(dict.fromkeys(failures))
            raise KitError(f"could not verify release provenance for {path.name} ({digest}): {detail}")
        return False


def _require_attestations(api, root, tag, artifacts, receipt, binding):
    for path in artifacts:
        if not _matching_attestation(api, root, tag, path, receipt, binding):
            raise KitError(f"published GitHub release {tag} is missing a matching attestation for {path.name} "
                           f"(sha256:{_sha(path)}); review it before recovering")


def _app_recovery_needed(api, root, tag, record, notes, assets, index, app, receipt, binding):
    image = app["image"]
    # Check for tag conflicts even if the GitHub release itself is missing.
    present = app_release.image_present(api, image, receipt["version"]) if image else True
    if not record:
        return True
    existing = _release_assets(api, tag, record, notes, assets, allow_missing=True)
    if existing != {path.name for path in assets}:
        if record.get("immutable") and not record["draft"]:
            raise KitError(f"immutable GitHub release {tag} is missing assets")
        return True
    if record["draft"] or not present:
        return True
    for path in assets:
        subject = path.name if path.name in app["archives"] else None
        if not _matching_attestation(api, root, tag, path, receipt, binding, subject=subject):
            return True
    if image:
        if not _matching_attestation(api, root, tag, index, receipt, binding, subject=image["name"],
                                     bundles=app_release.image_bundles(api, image)):
            return True
        app_release.require_public_image(image, receipt["version"])
    return False


def _github_release(api, tag, notes, artifacts, head, *, dispatch=None, binding=None, receipt=None, app=False, recovering=False):
    record = (_check_recovery_release(api, tag) if recovering or (binding and not app)
              else _find_github_release(api, tag))
    if not record:
        record = api("releases", method="POST", body={
            "tag_name": tag, "name": tag, "body": notes, "draft": True, "prerelease": False,
        })
    existing = _release_assets(api, tag, record, notes, artifacts, allow_missing=app)
    if record["draft"] or app and existing != {path.name for path in artifacts}:
        if not record["draft"]:
            if record.get("immutable"):
                raise KitError(f"immutable GitHub release {tag} is missing assets")
            _require_current_head(api, dispatch or head)
            if binding:
                _tag_receipt(tag, _require_tag(api, tag, head), binding)
        for path in artifacts:
            if path.name not in existing:
                api.upload_release_asset(record["id"], path)
        if not record["draft"]:
            current = api(f"releases/{record['id']}")
            if not current or current.get("draft") is not False:
                raise KitError(f"published GitHub release {tag} changed while uploading assets")
            _release_assets(api, tag, current, notes, artifacts)
            print(f"GitHub release: https://github.com/{api.repo}/releases/tag/{tag}")
            return
        _require_current_head(api, dispatch or head)
        annotated = _require_tag(api, tag, head)
        if binding:
            _tag_receipt(tag, annotated, binding)
        release_id = record["id"]
        endpoint = f"releases/{release_id}"
        draft = api(endpoint)
        if not draft or draft.get("id") != release_id or draft.get("draft") is not True:
            raise KitError(f"GitHub release {tag} is no longer the expected draft")
        if draft.get("prerelease") is not False:
            raise KitError(f"GitHub release {tag} is no longer a stable draft")
        if _release_assets(api, tag, draft, notes, artifacts) != {path.name for path in artifacts}:
            raise KitError(f"GitHub release {tag} is missing expected assets")
        publication = {"draft": False, "prerelease": False}
        if _branch() != "main":
            publication["make_latest"] = "false"
        api(endpoint, method="PATCH", body=publication)
    elif binding and not app:
        _require_attestations(api, api.root, tag, artifacts, receipt, binding)
    print(f"GitHub release: https://github.com/{api.repo}/releases/tag/{tag}")


def _require_tag(api, tag, head=None, *, delays=()):
    annotated = _tag_object(api, tag, head)
    for delay in delays:
        if annotated is not None:
            break
        time.sleep(delay)
        annotated = _tag_object(api, tag, head)
    if annotated is None:
        raise KitError(f"missing verified annotated tag {tag}")
    return annotated


def _workflow_bundle(args, repo, attempt, *, approved=None):
    run_key = "VERIFIED_RUN_ID" if getattr(args, "recover", False) else "GITHUB_RUN_ID"
    return _bundle(args.artifacts, repo, args.commit, args.target, args.digest, os.environ[run_key], attempt,
                   approved=approved)


def _child_env():
    # Keep registry credentials, Git overrides and interpreter settings out of child processes.
    paths = os.environ.get("PATH", os.defpath).split(os.pathsep)
    return {"PATH": os.pathsep.join(path for path in paths if os.path.isabs(path)) or os.defpath}


def _registry_ready(registry, archives, crate_name=None):
    ready, blocked, new = registry.plan(archives)
    if new:
        release_setup.first_publish(new, crate_name=crate_name)
    if blocked and not ready:
        raise KitError("new crates require bootstrap before remaining registry uploads")
    return ready, blocked


def upload(args, *, root=None):
    recovering = getattr(args, "recover", False)
    if recovering:
        cfg, dispatch, repo = _recovery_dispatch(root, commit=args.commit)
        if cfg.language != "rust":
            raise KitError("only Rust packages use registry upload")
        if (os.environ.get("VERIFIED_COMMIT"), os.environ.get("VERIFIED_DIGEST")) != (args.commit, args.digest):
            raise KitError("registry upload inputs differ from the recovered commit or digest")
        _require_ancestor(root, args.commit, dispatch)
    else:
        repo = os.environ.get("GITHUB_REPOSITORY", "").lower()
        dispatch = args.commit
        _dispatch(repo, dispatch)
        if not re.fullmatch(r"bowerbird-si/[a-z0-9_-]+", repo) or kit_commit(env=_child_env()) != os.environ.get("KIT_SHA"):
            raise KitError("the uploader requires the pinned kit and the package repository")
    api = release_setup.GitHub(repo, None, public=True)
    crate_name = getattr(args, "crate_name", None) or None
    tag = release_target.tag(args.target, crate_name)
    _require_current_head(api, dispatch)
    binding = _receipt_binding()
    _tag_receipt(tag, _require_tag(api, tag, args.commit), binding)
    attempt = os.environ.get("TAG_ATTEMPT", "")
    artifact = os.environ.get("VERIFIED_ARTIFACT", "")
    zip_digest = os.environ.get("VERIFIED_ZIP_DIGEST", "")
    if not ID.fullmatch(attempt) or not args.receipt:
        raise KitError("registry upload requires a tag receipt from the verified run")
    if recovering:
        download = release_setup.GitHub(repo, None)
        receipt, original = _recovery_proof(download, tag, args.commit, args.target, binding, from_outputs=True)
        run_id = receipt["run_id"]
        _require_bundle_origin(original, receipt, zip_digest)
    else:
        run_id = os.environ["GITHUB_RUN_ID"]
        if args.stage == "registry-check":
            download = release_setup.GitHub(repo, None)
            _artifact_files(download, *binding, {RECEIPT: MAX_RELEASE_JSON}, args.receipt.parent, 2 * MAX_RELEASE_JSON)
        receipt = json.loads(_read_release_json(args.receipt, "tag receipt"))
    names = _validate_rust_receipt(receipt, repo, args.commit, args.target, run_id, attempt, artifact, args.digest)
    if args.stage == "registry-check":
        _download_verified_bundle(download, artifact, zip_digest, args.artifacts, names, args.target)
    if crate_name and names != [crate_name]:
        raise KitError("tag receipt names a different crate than --crate")
    if recovering and names != crates(root, args.target, crate_name)[0]:
        raise KitError("tag receipt differs from the checked-out Cargo manifests")
    archives = _workflow_bundle(args, repo, attempt, approved=names)
    registry = crate_upload.Registry()
    ready, blocked = _registry_ready(registry, archives, crate_name)
    if args.stage == "registry-check":
        _output(upload=str(bool(ready)).lower())
        return
    token = os.environ.get("CARGO_REGISTRY_TOKEN")
    if ready and not token:
        raise KitError("the crates.io OIDC action did not provide a token")
    for archive in ready:
        _require_current_head(api, dispatch)
        _tag_receipt(tag, _require_tag(api, tag, args.commit), binding)
        registry.publish(archive, token)
    if blocked:
        raise KitError("bootstrap the new crates and re-run the upload job")


def package_stage(root, args):
    recovering = getattr(args, "recover", False)
    crate_name = getattr(args, "crate_name", None) or None
    tag = release_target.tag(args.target, crate_name)
    dispatch = binding = receipt = None
    if recovering:
        cfg, dispatch, repo = _recovery_dispatch(root, commit=args.commit)
        head = args.commit
        api = release_setup.GitHub(repo, root)
        _require_current_head(api, dispatch)
        _require_ancestor(root, head, dispatch)
        binding = _receipt_binding()
        _tag_receipt(tag, _require_tag(api, tag, head), binding)
        receipt, original = _recovery_proof(api, tag, head, args.target, binding, from_outputs=True)
    else:
        cfg, head, repo = _candidate(root, args.commit, publish=True)
        api = release_setup.GitHub(repo, root, public=args.stage in {"archive", "consumer"}, child_env=_child_env())
    notes = changelog_notes(root, args.target, crate_name)
    tagging = args.stage in {"prepare-tag", "tag"}
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT" if tagging else "TAG_ATTEMPT", "")
    if tagging and (not ID.fullmatch(attempt) or os.environ.get("VERIFY_ATTEMPT") != attempt):
        raise KitError("tagging requires verification from the same run attempt; re-run all jobs")
    names = modules = artifact = app = None
    tags = {tag: None} if cfg.language == "rust" else go_tags(root, args.target, repo)
    if args.stage == "tag":
        binding = _receipt_binding()
        if crate_name or cfg.app:
            with tempfile.TemporaryDirectory() as temp:
                receipt = _download_receipt(api, binding, Path(temp))
            approved = _validate_rust_receipt(
                receipt, repo, head, args.target, os.environ["GITHUB_RUN_ID"], attempt,
                os.environ.get("VERIFIED_ARTIFACT", ""), os.environ.get("VERIFIED_DIGEST", ""))
            if crate_name and approved != [crate_name]:
                raise KitError("tag receipt names a different crate than --crate")
        missing = []
        for candidate in tags:
            annotated = _tag_object(api, candidate, head)
            if annotated is None:
                missing.append(candidate)
            else:
                _tag_receipt(candidate, annotated, binding)
        for candidate in missing:
            _require_current_head(api, head)
            _tag(api, candidate, head, binding)
            # A newly created ref may not be visible on the first read.
            _tag_receipt(candidate, _require_tag(api, candidate, head, delays=(1, 2, 4, 8, 15)), binding)
        _output(attempt=attempt)
        return
    if cfg.language == "rust":
        names, _ = crates(root, args.target, crate_name)
        if recovering:
            _require_bundle_origin(original, receipt, os.environ.get("VERIFIED_ZIP_DIGEST", ""))
        if recovering and names != _validate_rust_receipt(
                receipt, repo, head, args.target, receipt["run_id"], attempt, os.environ["VERIFIED_ARTIFACT"], args.digest):
            raise KitError("tag receipt differs from the checked-out Cargo manifests")
        if args.stage in {"prepare-tag", "artifacts", "image"}:
            artifact = os.environ.get("VERIFIED_ARTIFACT", "")
            _download_verified_bundle(api, artifact, os.environ.get("VERIFIED_ZIP_DIGEST", ""),
                                      args.artifacts, names, args.target)
        archives = _workflow_bundle(args, repo, attempt, approved=names)
        app = _verified_app(args.artifacts, cfg, repo, args.target)
        if cfg.app and not recovering and not tagging:
            binding = _receipt_binding()
            _tag_receipt(tag, _require_tag(api, tag, head), binding)
            receipt = _recovery_receipt(api, tag, head, args.target, binding)
            if names != _validate_rust_receipt(receipt, repo, head, args.target, os.environ["GITHUB_RUN_ID"],
                                               attempt, os.environ["VERIFIED_ARTIFACT"], args.digest):
                raise KitError("tag receipt differs from the checked-out Cargo manifests")
        if app and not tagging:
            _match_app_artifacts(receipt, app)
    elif recovering:
        if _go_receipt_tags(receipt, repo, args.target) != {tag: path for tag, (path, _) in tags.items()}:
            raise KitError("tag receipt differs from the checked-out Go manifests")
    elif args.stage == "prepare-tag":
        if args.digest != _module_digest(tags):
            raise KitError("verified modules differ from the checked-out Go manifests")
        modules = _module_paths(tags)
    if args.stage == "prepare-tag":
        app_artifacts = None
        if app:
            app_artifacts = {channel: {
                "artifact_id": os.environ.get(f"APP_{channel.upper()}_ARTIFACT", ""),
                "zip_digest": os.environ.get(f"APP_{channel.upper()}_ZIP_DIGEST", ""),
            } for channel in app_release.channels(app)}
            _validate_app_artifacts(app_artifacts)
        record = _receipt(repo, head, args.target, os.environ["GITHUB_RUN_ID"], attempt, artifact, args.digest,
                          crates=names, modules=modules, app_artifacts=app_artifacts)
        args.receipt.write_text(json.dumps(record, sort_keys=True) + "\n")
        return
    for candidate in tags:
        annotated = _require_tag(api, candidate, head)
        if recovering:
            _tag_receipt(candidate, annotated, binding)
    if args.stage in {"image", "image-attest"}:
        if not app or not (image := app["image"]):
            raise KitError("the verified release has no image channel")
        if recovering:
            _check_recovery_release(api, tag)

        def guard():
            _require_current_head(api, dispatch or head)
            _tag_receipt(tag, _require_tag(api, tag, head), binding)

        guard()
        if args.stage == "image-attest":
            app_release.push_attestation(api, image, args.target, args.attestation, guard)
            return
        _require_published_crates(archives, recover=recovering)
        _download_app(api, receipt, app, args.artifacts, channels={"image"})
        image_dir = app_release.artifact_dir(args.artifacts, "image")
        layout = image_dir / "layout"
        app_release.unpack_layout(image_dir / app_release.LAYOUT, layout)
        app_release.check_layout(layout, app["targets"], image["digest"])
        app_release.push_image(api, image, args.target, layout, guard)
        _output(image_name=image["name"], image_digest=image["digest"])
        if recovering:
            predicate = args.artifacts.with_name(args.artifacts.name + ".predicate.json")
            _write_recovery_predicate(predicate, tag, receipt, binding, dispatch)
            _output(predicate=predicate)
        return
    if args.stage in {"archive", "artifacts"}:
        if args.stage == "archive":
            if cfg.language != "go":
                raise KitError("only Go packages use a source archive")
            args.artifacts.mkdir(parents=True, exist_ok=True)
            artifacts = [_source_archive(root, args.artifacts, head, args.target)]
            _output(digest=_sha(artifacts[0]))
        else:
            artifacts = _rust_artifacts(args.artifacts, names, args.target)
        if cfg.language == "rust" and (recovering or app):
            _require_published_crates(archives, recover=recovering)
        if app:
            _download_app(api, receipt, app, args.artifacts, channels=None if recovering else {"binaries"})
            binaries, index = _app_assets(app, args.artifacts, extract=recovering, check_image=recovering)
            artifacts += binaries
            if recovering and not _app_recovery_needed(
                    api, root, tag, _check_recovery_release(api, tag), notes, artifacts, index, app, receipt, binding):
                _output(finalize="false")
                print(f"All enabled channels for {tag} are already published and attested.")
                return
            if app["image"]:
                app_release.require_public_image(app["image"], args.target)
            if binaries:
                checksums = args.artifacts.with_name(args.artifacts.name + ".binaries.sha256")
                checksums.write_text("".join(f"{app['archives'][path.name]}  {path.name}\n" for path in binaries))
                _output(binary_checksums=checksums)
        if recovering:
            if not app and (record := _check_recovery_release(api, tag)):
                _check_published_release(api, tag, record, notes, artifacts, receipt, binding)
                _output(finalize="false")
                return
            predicate = args.artifacts.with_name(args.artifacts.name + ".predicate.json")
            _write_recovery_predicate(predicate, tag, receipt, binding, dispatch)
            _output(finalize="true", predicate=predicate)
        return
    if args.stage == "consumer":
        if cfg.language != "go":
            raise KitError("only Go packages use a proxy consumer")
        _go_consumer(tags, args.target, local=False)
    else:
        if cfg.language == "rust":
            _require_published_crates(archives, recover=recovering)
            artifacts = _rust_artifacts(args.artifacts, names, args.target)
            if app:
                binaries, _ = _app_assets(app, args.artifacts, check_image=False)
                artifacts += binaries
                if app["image"] and not app_release.image_present(api, app["image"], args.target):
                    raise KitError("verified image is missing from GHCR")
        else:
            artifacts = [args.artifacts / f"source-{tag}.tar.gz"]
            if set(args.artifacts.iterdir()) != set(artifacts) or _sha(artifacts[0]) != args.digest:
                raise KitError("source archive differs from the attested archive")
        _require_current_head(api, dispatch or head)
        _github_release(api, tag, notes, artifacts, head, dispatch=dispatch, binding=binding, receipt=receipt,
                        **({"app": True, "recovering": recovering} if app else {}))


def _read_token(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as file:
        mode = os.fstat(file.fileno()).st_mode
        if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
            raise KitError("bootstrap requires a regular mode-0600 token file")
        token = file.read(4096).strip()
    if not re.fullmatch(rb"[A-Za-z0-9_-]{1,512}", token):
        raise KitError("invalid bootstrap token file")
    return token.decode("ascii")


def _release_run(api, repo, run_id, operation):
    branch = "main" if operation == "bootstrap" else _branch()
    run_record = api(f"actions/runs/{run_id}")
    if not run_record or (
            str(run_record["id"]), run_record["event"], run_record["head_branch"], run_record["path"],
            run_record["repository"]["full_name"].lower(), run_record["head_repository"]["full_name"].lower()
    ) != (run_id, "workflow_dispatch", branch, oss_check.RELEASE_WORKFLOW, repo, repo):
        raise KitError(f"{operation} requires a release.yml dispatch on {branch} of this repository")
    head = run_record["head_sha"]
    attempt = str(run_record["run_attempt"])
    if not re.fullmatch(r"[0-9a-f]{40}", head) or not ID.fullmatch(attempt):
        raise KitError("invalid release run commit or attempt")
    return head, attempt


def _bootstrap_run(api, repo, run_id, kit_pin):
    head, attempt = _release_run(api, repo, run_id, "bootstrap")
    document = api(f"contents/kit.toml?ref={head}")
    if not document or not isinstance(document.get("content"), str):
        raise KitError("bootstrap requires kit.toml at the release commit")
    cfg = config.parse(Path("kit.toml"), base64.b64decode(document["content"]).decode())
    if cfg.language != "rust" or cfg.kit_commit != kit_pin or cfg.kit_version != kit_version():
        raise KitError("use the pinned kit from the release run to bootstrap")
    workflow = api(f"contents/{oss_check.RELEASE_WORKFLOW}?ref={head}")
    expected = oss_check.rendered_release(cfg.language, kit_pin, cfg.kit_version, app_port=bool(cfg.app),
                                          app_image=bool(cfg.app and cfg.app.image))
    if not workflow or base64.b64decode(workflow["content"]) != expected.encode():
        raise KitError("use the pinned kit from the release run to bootstrap")
    return head, attempt


def _require_verified_attempt(api, run_id, attempt, head, operation="bootstrap"):
    jobs = list(api.pages(f"actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs"))
    for name in ("verify", "tag"):
        matches = [job for job in jobs if job["name"] == name]
        # A failed tag job may have created valid tags before its readback failed.
        # Recovery and bootstrap both independently verify the receipt and artifacts.
        conclusions = {"success"} if name == "verify" else {"success", "failure"}
        conclusion = matches[0].get("conclusion") if len(matches) == 1 else None
        if len(matches) != 1 or (
                str(matches[0]["run_id"]), matches[0]["head_sha"], matches[0]["status"]
        ) != (run_id, head, "completed") or not isinstance(conclusion, str) or conclusion not in conclusions:
            required = "successful" if name == "verify" else "completed (success or failure)"
            raise KitError(f"{operation} requires {required} {name} in the tagged release attempt {attempt}")

        if name == "tag" and conclusion == "failure":
            _require_tag_steps(matches[0].get("steps"), operation, attempt)


def _require_tag_steps(steps, operation, attempt):
    # These are the names in both managed release templates.
    required = {
        "Prepare the tag receipt": {"success"},
        "Upload the tag receipt": {"success"},
        "Claim and verify the release tags": {"success", "failure"},
    }
    if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        raise KitError(f"{operation} requires step metadata from the failed tag job in attempt {attempt}")
    for name, conclusions in required.items():
        matches = [step for step in steps if step.get("name") == name]
        conclusion = matches[0].get("conclusion") if len(matches) == 1 else None
        if (len(matches) != 1 or matches[0].get("status") != "completed"
                or not isinstance(conclusion, str) or conclusion not in conclusions):
            raise KitError(f'{operation} requires completed "{name}" with conclusion '
                           f'{" or ".join(sorted(conclusions))} in failed tag attempt {attempt}')


def _download_receipt(api, binding, directory):
    _artifact_files(api, *binding, {RECEIPT: MAX_RELEASE_JSON}, directory, 2 * MAX_RELEASE_JSON)
    receipt = json.loads(_read_release_json(directory / RECEIPT, "tag receipt"))
    if not isinstance(receipt, dict):
        raise KitError("invalid tag receipt")
    return receipt


def _run_artifact_digest(artifacts, name, artifact_id, run_id, head, *, expected=None):
    matches = [artifact for artifact in artifacts if artifact.get("name") == name]
    if len(matches) != 1:
        raise KitError(f"original release run {run_id} must have exactly one {name} artifact")
    artifact = matches[0]
    run = artifact.get("workflow_run") or {}
    if (str(artifact.get("id")), str(run.get("id")), run.get("head_sha")) != (artifact_id, run_id, head):
        raise KitError(f"{name} artifact differs from the original release run, commit or artifact ID")
    if artifact.get("expired") is not False:
        raise KitError(f"the original {name} artifact is expired")
    digest = artifact.get("digest")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:" + crate_upload.SHA256.pattern, digest):
        raise KitError(f"the original {name} artifact has no SHA-256 digest")
    digest = digest.removeprefix("sha256:")
    if expected is not None and digest != expected:
        raise KitError(f"the original {name} artifact digest differs from the tag receipt binding")
    return digest


def _original_artifacts(api, run_id, attempt, head, binding):
    artifacts = list(api.pages(f"actions/runs/{run_id}/artifacts", "artifacts"))
    _run_artifact_digest(artifacts, f"release-receipt-{attempt}", binding[0], run_id, head, expected=binding[1])
    return artifacts


def _download_verified_bundle(api, artifact_id, digest, directory, names, version):
    if any(not crate_upload.NAME.fullmatch(name) for name in names):
        raise KitError("invalid verified crate name")
    files = {f"{name}-{version}.crate": crate_upload.MAX_CRATE for name in names}
    _artifact_files(api, artifact_id, digest, {MANIFEST: MAX_RELEASE_JSON, **files}, directory, MAX_BUNDLE_ZIP)


def _artifact_files(api, artifact_id, digest, files, directory, limit, *, expanded_limit=None):
    if not ID.fullmatch(artifact_id) or not crate_upload.SHA256.fullmatch(digest):
        raise KitError("missing release artifact ID or SHA-256")
    with tempfile.TemporaryFile() as bundle:
        api.download_artifact(artifact_id, bundle, limit)
        bundle.seek(0)
        if hashlib.file_digest(bundle, "sha256").hexdigest() != digest:
            raise KitError("downloaded release artifact differs from its expected digest")
        with zipfile.ZipFile(bundle) as archive:
            entries = archive.infolist()
            if len(entries) != len(files) or {entry.filename for entry in entries} != files.keys():
                raise KitError("release artifact contains unexpected files")
            if any(entry.file_size > files[entry.filename] or
                   stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG) for entry in entries):
                raise KitError("release artifact contains an oversized or non-regular file")
            if any(entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for entry in entries):
                raise KitError("release artifact uses an unsupported ZIP compression method")
            if sum(entry.file_size for entry in entries if entry.filename.endswith(".crate")) > crate_upload.MAX_BUNDLE:
                raise KitError("release artifact exceeds the aggregate compressed crate limit")
            if expanded_limit is not None and sum(entry.file_size for entry in entries) > expanded_limit:
                raise KitError("release artifact exceeds its aggregate extracted size limit")
            directory.mkdir(parents=True, exist_ok=True)
            for entry in entries:
                with archive.open(entry) as file, (directory / entry.filename).open("wb") as target:
                    shutil.copyfileobj(file, target, 64 * 1024)
                    if target.tell() != entry.file_size:
                        raise KitError("release artifact entry differs from its declared size")


def _recovery_dispatch(root, *, commit=None):
    cfg = config.load(root)
    repo = f"bowerbird-si/{cfg.name}"
    env = _child_env()
    head = git(["rev-parse", "HEAD"], root, env=env)
    dispatch = os.environ.get("GITHUB_SHA", "") if commit is not None else head
    _dispatch(repo, dispatch)
    if commit is not None and head != commit:
        raise KitError("HEAD differs from the tagged release commit")
    pin = tomllib.loads(git(["show", f"{dispatch}:kit.toml"], root, env=env))["kit"]["commit"]
    if pin != kit_commit(env=env) or pin != os.environ.get("KIT_SHA"):
        raise KitError("the checked out kit differs from the dispatched commit's kit.toml pin")
    if git(["status", "--porcelain", "--untracked-files=all"], root, env=env):
        raise KitError("release checks require a clean, committed package checkout")
    return cfg, dispatch, repo


def _require_ancestor(root, commit, dispatch):
    if git(["rev-parse", "--is-shallow-repository"], root, env=_child_env()) != "false":
        raise KitError("release recovery requires a full history checkout")
    result = run(["git", "merge-base", "--is-ancestor", commit, dispatch], root,
                 env=_child_env(), inherit_env=False, check=False, capture=True)
    if result.returncode:
        raise KitError("the tagged release commit is not an ancestor of the dispatched commit")


def _recovery_receipt(api, tag, commit, version, binding):
    with tempfile.TemporaryDirectory() as temp:
        receipt = _download_receipt(api, binding, Path(temp))
    if (receipt.get("repo"), receipt.get("commit"), receipt.get("version")) != (api.repo, commit, version):
        raise KitError(f"tag receipt differs from the repository, commit or version of {tag}")
    for key in ("run_id", "run_attempt"):
        value = receipt.get(key)
        if not isinstance(value, str) or not ID.fullmatch(value):
            raise KitError(f"invalid {key} in tag receipt")
    if not isinstance(receipt.get("digest"), str) or not crate_upload.SHA256.fullmatch(receipt["digest"]):
        raise KitError("invalid verification digest in tag receipt")
    return receipt


def _recovery_proof(api, tag, head, version, binding, *, from_outputs=False):
    receipt = _recovery_receipt(api, tag, head, version, binding)
    run_id, attempt = receipt["run_id"], receipt["run_attempt"]
    if from_outputs and (run_id, attempt) != (os.environ.get("VERIFIED_RUN_ID"), os.environ.get("TAG_ATTEMPT")):
        raise KitError("tag receipt differs from the recovered run and attempt")
    run_head, latest_attempt = _release_run(api, api.repo, run_id, "recovery")
    if run_head != head or int(attempt) > int(latest_attempt):
        raise KitError("tag receipt differs from the original release run commit or attempt")
    _require_verified_attempt(api, run_id, attempt, head, "recovery")
    return receipt, _original_artifacts(api, run_id, attempt, head, binding)


def _require_bundle_origin(original, receipt, zip_digest):
    _run_artifact_digest(original, f"release-{receipt['run_attempt']}-{receipt['digest']}",
                         receipt["artifact_id"], receipt["run_id"], receipt["commit"], expected=zip_digest)



def _go_receipt_tags(receipt, repo, version):
    major, _, _ = release._version(version)
    base = f"github.com/{repo}"
    suffix = f"/v{major}" if major >= 2 else ""
    modules = receipt.get("modules")
    if not isinstance(modules, list) or not modules or not all(isinstance(path, str) for path in modules):
        raise KitError("invalid Go modules in tag receipt")
    digest = hashlib.sha256(json.dumps(modules).encode()).hexdigest()
    if modules != sorted(set(modules)) or receipt != _receipt(
            repo, receipt["commit"], version, receipt["run_id"], receipt["run_attempt"], None, digest, modules=modules):
        raise KitError("tag receipt differs from the verified Go modules")
    tags = {}
    for path in modules:
        if path == base + suffix:
            tags[f"v{version}"] = path
            continue
        if not path.startswith(base + "/") or not path.endswith(suffix):
            raise KitError(f"invalid Go module path in tag receipt: {path!r}")
        prefix = path.removeprefix(base + "/").removesuffix(suffix)
        if any(not re.fullmatch(r"[a-zA-Z0-9._~-]+", part) or part in {".", ".."}
               for part in prefix.split("/")):
            raise KitError(f"invalid Go module path in tag receipt: {path!r}")
        tags[f"{prefix}/v{version}"] = path
    if f"v{version}" not in tags:
        raise KitError("no root Go module in tag receipt")
    return tags


def _require_published_crates(archives, *, recover=False):
    registry = crate_upload.Registry()
    if missing := [archive.name for archive in archives if not registry.published(archive)]:
        message = "crates.io is missing verified releases: " + ", ".join(missing)
        if recover:
            message += ". Complete registry upload or bootstrap before finalizing recovery."
        raise KitError(message)


def _predicate_verification(receipt, binding):
    return {"run_id": receipt["run_id"], "run_attempt": receipt["run_attempt"],
            "receipt": {"artifact_id": binding[0], "sha256": binding[1]}}


def _write_recovery_predicate(path, tag, receipt, binding, dispatch):
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    if not ID.fullmatch(run_id) or not ID.fullmatch(attempt):
        raise KitError("recovery attestation requires the signing run ID and attempt")
    predicate = {
        "source": {"repository": receipt["repo"], "commit": receipt["commit"]},
        "tag": tag,
        "verification": _predicate_verification(receipt, binding),
        "signer": {"run_id": run_id, "run_attempt": attempt, "commit": dispatch},
    }
    path.write_text(json.dumps(predicate, sort_keys=True) + "\n")


def _check_published_release(api, tag, record, notes, artifacts, receipt, binding):
    _release_assets(api, tag, record, notes, artifacts)
    _require_attestations(api, api.root, tag, artifacts, receipt, binding)
    print(f"GitHub release {tag} is already published. Nothing to do.")


def recover(root, version, crate_name=None):
    cfg, dispatch, repo = _recovery_dispatch(root)
    public = release_setup.GitHub(repo, root, public=True)
    _require_current_head(public, dispatch)
    tag = release_target.tag(version, crate_name)
    annotated = _require_tag(public, tag)
    binding = _tag_receipt(tag, annotated)
    head = annotated["object"]["sha"]
    _require_ancestor(root, head, dispatch)
    changelog = release_target.historical_changelog(root, head, crate_name, env=_child_env())

    api = release_setup.GitHub(repo, root)
    receipt, original = _recovery_proof(api, tag, head, version, binding)
    run_id, attempt, artifact, digest = (receipt[key] for key in ("run_id", "run_attempt", "artifact_id", "digest"))
    needs_upload = needs_image = False

    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp) / "release-artifacts"
        directory.mkdir()
        zip_digest = ""
        app = None
        if cfg.language == "rust":
            if not isinstance(artifact, str):
                raise KitError("invalid verified bundle ID in tag receipt")
            names = _validate_rust_receipt(receipt, repo, head, version, run_id, attempt, artifact, digest)
            if crate_name and names != [crate_name]:
                raise KitError("tag receipt names a different crate than --crate")
            zip_digest = _run_artifact_digest(original, f"release-{attempt}-{digest}", artifact, run_id, head)
            _download_verified_bundle(api, artifact, zip_digest, directory, names, version)
            archives = _bundle(directory, repo, head, version, digest, run_id, attempt, approved=names)
            ready, _ = _registry_ready(crate_upload.Registry(), archives, crate_name)
            needs_upload = bool(ready)
            assets = _rust_artifacts(directory, names, version)
            manifest = json.loads(_read_release_json(directory / MANIFEST, "verified manifest"))
            if "app" in manifest:
                # The tagged release, not today's channel settings, decides what recovery must check.
                app = manifest["app"]
                if not cfg.app or (app["image"] and not cfg.app.image):
                    channel = "image-enabled " if app["image"] else ""
                    raise KitError(f"recover this app release with an {channel}app-port release workflow on {_branch()}")
                # The app Recover job uses contents: write so this lists drafts, unlike Push image.
                record = _check_recovery_release(api, tag)
                _download_app(api, receipt, app, directory, original=original)
                binaries, index = _app_assets(app, directory, extract=True)
                assets += binaries
            else:
                _match_app_artifacts(receipt, None)
        else:
            tags = _go_receipt_tags(receipt, repo, version)
            for candidate in tags:
                _tag_receipt(candidate, _require_tag(public, candidate, head), binding)
            retry = go_proxy.Retry()
            for candidate, path in tags.items():
                go_proxy.require_version(path, f"v{version}", retry, root=root, repo=repo,
                                         tag=candidate, commit=head, env=_child_env())
            assets = []

        if app:
            notes = _changelog_notes(git(["show", f"{head}:{changelog}"], root, env=_child_env()), version)
            app_pending = _app_recovery_needed(api, root, tag, record, notes, assets, index, app, receipt, binding)
            needs_image = app_pending and bool(app["image"])
            if not app_pending and not needs_upload:
                _output(finalize="false", upload="false")
                print(f"All enabled channels for {tag} are already published and attested.")
                return
        elif record := _check_recovery_release(api, tag):
            notes = _changelog_notes(git(["show", f"{head}:{changelog}"], root, env=_child_env()), version)
            if cfg.language == "go":
                assets = [_source_archive(root, directory, head, version)]
                _release_assets(api, tag, record, notes, assets)
            else:
                _check_published_release(api, tag, record, notes, assets, receipt, binding)
                if not needs_upload:
                    _output(finalize="false", upload="false")
                    return

    _output(finalize="true", commit=head, run_id=run_id, attempt=attempt, digest=digest,
            artifact=artifact or "", zip_digest=zip_digest, receipt=binding[0], receipt_digest=binding[1],
            **({"upload": str(needs_upload).lower()} if cfg.language == "rust" else {}),
            **({"image": str(needs_image).lower()} if app else {}))


def _bootstrap_context(root):
    root = root.resolve()
    if (not sys.flags.isolated or "BOWERBIRD_KIT_WRAPPER" in os.environ or "KIT_HOME" in os.environ
            or Path.cwd().resolve().is_relative_to(root) or KIT_ROOT.is_relative_to(root)):
        raise KitError("bootstrap requires a separately verified kit checkout and a working directory outside "
                       "the package, with KIT_HOME unset. Run:\n  " + release_setup.BOOTSTRAP_COMMAND)
    env = _child_env()
    # Discard relative and package-controlled executable paths.
    env["PATH"] = os.pathsep.join(path for path in env["PATH"].split(os.pathsep)
                                 if not Path(path).resolve().is_relative_to(root)) or os.defpath
    return env


def bootstrap(root, args):
    git_env = _bootstrap_context(root)
    cfg = config.load(root)
    if cfg.language != "rust":
        raise KitError("only Rust packages use registry bootstrap")
    crate_name = getattr(args, "crate_name", None) or None
    release_target.member(root, cfg, crate_name)
    tag = release_target.tag(args.target, crate_name)
    kit_pin = kit_commit(env=git_env)
    if not kit_pin or kit_pin != cfg.kit_commit:
        raise KitError("the separately obtained kit checkout must match the package's kit.toml pin")
    repo = f"bowerbird-si/{cfg.name}"
    gh_env = {**git_env, **{key: os.environ[key] for key in ("HOME", "XDG_CONFIG_HOME", "GH_CONFIG_DIR")
                          if key in os.environ}}
    api = release_setup.GitHub(repo, KIT_ROOT, child_env=gh_env)
    run_id = args.run_id
    if run_id is None and args.artifacts:
        manifest = json.loads(_read_release_json(args.artifacts / MANIFEST, "verified manifest"))
        run_id = manifest.get("run_id") if isinstance(manifest, dict) else None
    if run_id is None:
        main = api("git/ref/heads/main")["object"]["sha"]
        _require_tag(api, tag, main)
        runs = api(f"actions/workflows/release.yml/runs?branch=main&event=workflow_dispatch&head_sha={main}")
        if runs and runs["workflow_runs"]:
            run_id = str(runs["workflow_runs"][0]["id"])
    if not isinstance(run_id, str) or not ID.fullmatch(run_id):
        raise KitError("could not identify the release run; pass --run-id")
    head, latest_attempt = _bootstrap_run(api, repo, run_id, kit_pin)
    _require_current_head(api, head)
    public = release_setup.GitHub(repo, None, public=True)
    binding = _tag_receipt(tag, _require_tag(public, tag, head))
    with tempfile.TemporaryDirectory() as temp:
        scratch = Path(temp)
        receipt = _download_receipt(api, binding, scratch)
        artifact = receipt.get("artifact_id")
        digest = receipt.get("digest")
        if not isinstance(artifact, str) or not isinstance(digest, str):
            raise KitError("invalid verified bundle ID or digest in tag receipt")
        attempt = receipt.get("run_attempt")
        if not isinstance(attempt, str) or not ID.fullmatch(attempt) or int(attempt) > int(latest_attempt):
            raise KitError("invalid run attempt in tag receipt")
        names = _validate_rust_receipt(receipt, repo, head, args.target, run_id, attempt, artifact, digest)
        if crate_name and names != [crate_name]:
            raise KitError("tag receipt names a different crate than --crate")
        _require_verified_attempt(api, run_id, attempt, head)
        original = _original_artifacts(api, run_id, attempt, head, binding)
        zip_digest = _run_artifact_digest(original, f"release-{attempt}-{digest}", artifact, run_id, head)
        directory = args.artifacts
        if not directory:
            directory = scratch / "bundle"
            _download_verified_bundle(api, artifact, zip_digest, directory, names, args.target)
        archives = _bundle(directory, repo, head, args.target, digest, run_id, attempt, approved=names)
        _bootstrap_publish(api, repo, head, args, archives)


def _bootstrap_publish(api, repo, head, args, archives):
    registry = crate_upload.Registry()
    ready, blocked, new = registry.plan(archives, bootstrap=True)
    if not ready:
        if blocked:
            raise KitError("re-run the upload job to publish existing dependencies before bootstrap")
        print("All verified versions are already available on crates.io.")
        release_setup.after_bootstrap(repo, [])
        return
    _require_current_head(api, head)
    tag = release_target.tag(args.target, getattr(args, "crate_name", None) or None)
    _require_tag(api, tag, head)
    public = release_setup.GitHub(repo, None, public=True)
    token = _read_token(args.token_file)
    for archive in ready:
        _require_current_head(public, head)
        _require_tag(public, tag, head)
        registry.publish(archive, token)
    release_setup.after_bootstrap(repo, [archive.name for archive in ready])
    if set(new) & blocked:
        print("Some new crates need existing dependencies. Re-run upload, then bootstrap the remaining new crates.")


def main(root, args):
    try:
        crate_name = getattr(args, "crate_name", None) or None
        if getattr(args, "recover", False) and (
                args.setup or args.release_action != "publish"
                or args.stage not in {"registry-check", "registry", "artifacts", "consumer", "archive", "image", "image-attest", "release"}):
            raise KitError("--recover is only for consumer and publishing stages of release publish")
        if args.setup:
            if args.release_action or args.target or crate_name:
                raise KitError("--setup can only be combined with --apply")
            cfg = config.load(root)
            image = bool(cfg.app and cfg.app.image)
            if (root / oss_check.RELEASE_WORKFLOW).read_bytes() != oss_check.rendered_release(
                    cfg.language, cfg.kit_commit, cfg.kit_version, app_port=bool(cfg.app),
                    app_image=image).encode():
                raise KitError("release workflow differs from the pinned kit template; run kit upgrade")
            names = crates(root)[0] if cfg.language == "rust" else []
            return release_setup.setup(root, f"bowerbird-si/{cfg.name}", names, args.apply, image=image)
        if args.apply or not args.target:
            raise KitError(f"kit release {args.release_action} requires --version")
        release._version(args.target)
        if os.environ.get("GITHUB_ACTIONS") == "true" and _branch() != "main":
            if args.release_action == "bootstrap" or _branch() != "release/" + args.target.rsplit(".", 1)[0]:
                raise KitError("release version must match the support branch")
        if args.release_action == "verify":
            if args.artifacts:
                verify(root, args.target, args.artifacts.resolve(), crate_name)
            else:
                with tempfile.TemporaryDirectory() as temp:
                    verify(root, args.target, Path(temp) / "release-artifacts", crate_name)
                print("Temporary artifacts removed. Use --artifacts to keep a copy.")
        elif args.release_action == "recover":
            recover(root, args.target, crate_name)
        elif args.release_action == "bootstrap":
            if not args.token_file:
                raise KitError("bootstrap requires --token-file")
            bootstrap(root, args)
        elif not args.commit:
            raise KitError("publish requires the verified commit from the release run")
        elif args.stage in {"registry-check", "registry"}:
            if not args.artifacts or not args.digest:
                raise KitError("registry upload requires the verified artifact bundle and digest")
            upload(args, root=root)
        else:
            cfg = config.load(root)
            if args.stage == "prepare-tag" and not (args.receipt and args.digest):
                raise KitError("tag preparation requires a receipt path and the verified digest")
            if args.stage in {"image", "image-attest"} and not (cfg.app and cfg.app.image):
                raise KitError("only image-enabled application ports publish images")
            if args.stage == "image-attest" and not args.attestation:
                raise KitError("image attestation publish requires a Sigstore bundle")
            if args.stage == "artifacts" and cfg.language != "rust":
                raise KitError("only Rust packs verifier artifacts")
            needs_bundle = args.stage in {"prepare-tag", "artifacts", "image", "image-attest"} and cfg.language == "rust"
            if (needs_bundle or args.stage == "release") and not (args.artifacts and args.digest):
                raise KitError("publish requires the verified artifacts and digest from the release run")
            if args.stage == "archive" and not args.artifacts:
                raise KitError("archive requires an output directory")
            package_stage(root, args)
        return 0
    except (OSError, ValueError, KeyError, RecursionError, tarfile.TarError, zipfile.BadZipFile) as error:
        raise KitError(f"kit release: {error}") from error
