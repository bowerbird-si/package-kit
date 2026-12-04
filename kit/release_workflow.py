"""Verify and publish a reviewed package commit."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import stat
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

from . import ci, config, crate_upload, oss_check, release, release_setup
from .util import KitError, git, kit_commit, kit_version, run


def _output(**values):
    if path := os.environ.get("GITHUB_OUTPUT"):
        with Path(path).open("a") as out:
            for name, value in values.items():
                print(f"{name}={value}", file=out)


def changelog_notes(root, version):
    release._version(version)
    pattern = rf"(?m)^## \[{re.escape(version)}\](?=[ \t]|$).*$"
    changelog = (root / "CHANGELOG.md").read_text()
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


def crates(root, version=None):
    top, members = oss_check.cargo_manifests(root)
    if version is not None and release._rust_files(root, version):
        raise KitError(f"Cargo manifest versions and workspace dependency requirements must match {version}")
    names, excluded = [], []
    for _, manifest in members:
        name = manifest["package"]["name"]
        if not oss_check.publishable(manifest):
            excluded.append(name)
        elif isinstance(publish := manifest["package"].get("publish"), list) and "crates-io" not in publish:
            raise KitError(f"{name} cannot be published to crates.io")
        else:
            if version is not None and oss_check._field(manifest, top, "version") != version:
                raise KitError(f"Cargo manifest for {name} must declare version {version}")
            names.append(name)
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


def _dispatch(repo, head):
    if (os.environ.get("GITHUB_ACTIONS"), os.environ.get("GITHUB_EVENT_NAME"), os.environ.get("GITHUB_REF")) != (
            "true", "workflow_dispatch", "refs/heads/main"):
        raise KitError("publishing requires a workflow_dispatch run on main")
    if os.environ.get("GITHUB_SHA") != head or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise KitError("HEAD differs from the dispatched or verified commit")
    if os.environ.get("GITHUB_REPOSITORY", "").lower() != repo or (
            os.environ.get("GITHUB_WORKFLOW_REF") != f"{repo}/.github/workflows/release.yml@refs/heads/main"):
        raise KitError("release workflow must run in the package repository")


def _candidate(root, expected=None, *, publish=False):
    cfg = config.load(root)
    head = git(["rev-parse", "HEAD"], root)
    actions = os.environ.get("GITHUB_ACTIONS") == "true"
    repo = f"bowerbird-si/{cfg.name}"
    if actions or publish:
        _dispatch(repo, expected if publish and expected else head)
        if publish and expected != head:
            raise KitError("HEAD differs from the dispatched or verified commit")
        if cfg.kit_commit != kit_commit():
            raise KitError("the checked out kit differs from the kit.toml pin")
        public_api = release_setup.GitHub(repo, root, public=True)
        release_setup.require_environment(public_api)
        if publish:
            _require_current_main(public_api, head)
    if git(["status", "--porcelain", "--untracked-files=all"], root):
        raise KitError("release checks require a clean, committed package checkout")
    return cfg, head, repo


def _require_current_main(api, head):
    ref = api("git/ref/heads/main")
    if not ref or ref["object"]["sha"] != head:
        raise KitError("main no longer points to the verified commit")


def _check_bump(root, language, version, prefixes, notes):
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
    api_bump = ci.required_bump(root, exclude_version=version)
    if not base and language == "rust" and api_bump:
        base = max(ci.rust_registry_baselines(root, exclude_version=version).values(), key=release._version, default=None)
    if not base:
        if release._version(version) < (0, 1, 0):
            raise KitError("a first release must be at least 0.1.0")
        return
    _, breaking, feature = release._draft(root, tag)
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


def _rust_verify(root, directory, version, names, excluded, port):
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
        for source in sources:
            archive = directory / source.name
            archive.write_bytes(source.read_bytes())
            with tarfile.open(archive, "r:gz") as tar:
                required = {"LICENSE", "README.md"}
                if port or (root / "NOTICE").is_file():
                    required.add("NOTICE")
                files = {m.name for m in tar if m.isfile()}
                if missing := {name for name in required if f"{archive.stem}/{name}" not in files}:
                    raise KitError(f"{archive.name} lacks {', '.join(sorted(missing))}")
            print(f"Verified crate archive: {archive.name} ({_sha(archive)})")


def _go_consumer(tags, version, *, local):
    env = {"GOWORK": "off", "GOFLAGS": "", "GOENV": "off"}
    if not local:
        env.update(GITHUB_TOKEN="", GH_TOKEN="", ACTIONS_ID_TOKEN_REQUEST_TOKEN="",
                   ACTIONS_ID_TOKEN_REQUEST_URL="", GOPROXY="https://proxy.golang.org", GOPRIVATE="", GONOPROXY="none",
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
        run(["go", "mod", "init", "example.test/release-consumer"], consumer, env=env)
        for path, directory in tags.values():
            if local:
                run(["go", "mod", "edit", f"-replace={path}={directory}"], consumer, env=env)
            else:
                for attempt in range(6):
                    result = run(["go", "list", "-m", f"{path}@v{version}"], consumer, env=env, check=False)
                    if result.returncode == 0:
                        break
                    if attempt == 5:
                        raise KitError(f"the Go proxy could not resolve {path}@v{version}; retry this run")
                    time.sleep(5)
            run(["go", "mod", "edit", f"-require={path}@v{version}"], consumer, env=env)
        patterns = [f"{path}/..." for path, _ in tags.values()]
        for pattern in patterns:
            packages = run(["go", "list", "-mod=mod", pattern], consumer, env=env, capture=True).stdout
            if not packages.strip():
                raise KitError(f"no buildable Go packages matched {pattern}")
        run(["go", "build", "-mod=mod", *patterns], consumer, env=env)
        if not local:
            for path, _ in tags.values():
                resolved = run(["go", "list", "-m", "-f", "{{.Version}}", path], consumer, env=env, capture=True)
                if resolved.stdout.strip() != f"v{version}":
                    raise KitError(f"consumer did not resolve {path} at v{version}")
        print(f"Built a clean Go consumer for {', '.join(patterns)}.")


def _source_archive(root, directory, head, version):
    archive = directory / f"source-v{version}.tar.gz"
    run(["git", "archive", "--format=tar.gz", f"--prefix=source-v{version}/", f"--output={archive}", head], root)
    return archive


def verify(root, version, directory):
    cfg, head, repo = _candidate(root)
    notes = changelog_notes(root, version)
    tags = go_tags(root, version, repo) if cfg.language == "go" else {}
    names, excluded = crates(root, version) if cfg.language == "rust" else ([], [])
    prefixes = [tag.removesuffix(f"v{version}") for tag in tags] or [""]

    def enforce_bump():
        _check_bump(root, cfg.language, version, prefixes, notes)

    if ci.main(root, [], list_only=False, release_semver=enforce_bump):
        raise KitError("kit ci failed")
    if git(["status", "--porcelain", "--untracked-files=all"], root):
        raise KitError("kit ci changed the package checkout")
    directory.mkdir(parents=True, exist_ok=True)
    if cfg.language == "rust":
        _rust_verify(root, directory, version, names, excluded, cfg.is_port)
        artifacts = _rust_artifacts(directory, names, version)
    else:
        _go_consumer(tags, version, local=True)
        artifacts = []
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
            "crates": checksums,
        }, sort_keys=True) + "\n")
        digest = _sha(manifest)
        bundle = _bundle(directory, repo, head, version, digest, os.environ.get("GITHUB_RUN_ID", ""))
        list(crate_upload.ordered(bundle))
    _output(commit=head, digest=digest)
    print(f"Verified v{version} at {head}.")
    if artifacts:
        print(f"Release artifacts: {directory}")


MANIFEST = "verified.json"


def _bundle(directory, repo, head, version, digest, run_id):
    path = directory / MANIFEST
    if path.is_symlink() or not path.is_file():
        raise KitError("missing regular verified manifest")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise KitError("release manifest differs from verification")
    manifest = json.loads(data)
    if (manifest["repo"], manifest["commit"], manifest["version"], manifest["run_id"]) != (
            repo, head, version, run_id):
        raise KitError("verified manifest belongs to a different release run")
    checksums = manifest["crates"]
    archives = [crate_upload.Archive.load(directory, name, version, checksum)
                for name, checksum in checksums.items()]
    if not archives or {path.name for path in directory.iterdir()} != {
            MANIFEST, *(f"{archive.name}-{version}.crate" for archive in archives)}:
        raise KitError("release artifacts directory contains an unexpected set of verified files")
    return archives


def _tag_object(api, tag, head):
    ref = api(f"git/ref/tags/{quote(tag, safe='/')}")
    if ref is None:
        return None
    obj = ref["object"]
    if obj["type"] != "tag":
        raise KitError(f"existing tag {tag} is not annotated")
    annotated = api(f"git/tags/{obj['sha']}")["object"]
    if (annotated["sha"], annotated["type"]) != (head, "commit"):
        raise KitError(f"existing tag {tag} does not name the verified commit")
    return obj["sha"]


def _tag(api, tag, head):
    if _tag_object(api, tag, head):
        return
    obj = api("git/tags", method="POST", body={"tag": tag, "message": tag, "object": head, "type": "commit"})
    api("git/refs", method="POST", body={"ref": f"refs/tags/{tag}", "sha": obj["sha"]})


def _github_release(api, tag, notes, artifacts, head):
    # Drafts are listed for the write token even before the tag has a public release.
    def find():
        return next((row for row in api.pages("releases") if row["tag_name"] == tag), None)

    record = find() or api("releases", method="POST", body={
        "tag_name": tag, "name": tag, "body": notes, "draft": True})
    if record["body"].strip() != notes:
        raise KitError(f"GitHub release {tag} has different notes; review it before resuming")
    expected = {path.name: f"sha256:{_sha(path)}" for path in artifacts}
    endpoint = f"releases/{record['id']}/assets"

    def check_assets():
        assets = {}
        for asset in api.pages(endpoint):
            name = asset["name"]
            if name in assets or name not in expected:
                raise KitError(f"GitHub release {tag} has an unexpected asset {name}")
            if asset.get("digest") != expected[name] or asset["state"] != "uploaded":
                raise KitError(f"GitHub release {tag} has an incomplete or different asset {name}")
            assets[name] = asset
        return assets

    existing = check_assets()
    if record["draft"]:
        for path in artifacts:
            if path.name not in existing:
                run(["gh", "release", "upload", tag, str(path), "--repo", api.repo], api.root)
        _require_current_main(api, head)
        _require_tag(api, tag, head)
        existing = check_assets()
        if existing.keys() != expected.keys():
            raise KitError(f"GitHub release {tag} is missing expected assets")
        api(f"releases/{record['id']}", method="PATCH", body={"draft": False})
    elif existing.keys() != expected.keys():
        raise KitError(f"published GitHub release {tag} is missing expected assets")
    print(f"GitHub release: https://github.com/{api.repo}/releases/tag/{tag}")


def _require_tag(api, tag, head):
    if not _tag_object(api, tag, head):
        raise KitError(f"missing verified annotated tag {tag}")


def _workflow_bundle(args, repo):
    return _bundle(args.artifacts, repo, args.commit, args.target, args.digest, os.environ["GITHUB_RUN_ID"])


def _registry_ready(registry, archives):
    ready, blocked, new = registry.plan(archives)
    if new:
        release_setup.first_publish(new)
    if blocked and not ready:
        raise KitError("new crates require bootstrap before remaining registry uploads")
    return ready, blocked


def upload(args):
    repo = os.environ.get("GITHUB_REPOSITORY", "").lower()
    _dispatch(repo, args.commit)
    if not re.fullmatch(r"bowerbird-si/[a-z0-9_-]+", repo) or kit_commit() != os.environ.get("KIT_SHA"):
        raise KitError("the uploader requires the pinned kit and the package repository")
    api = release_setup.GitHub(repo, None, public=True)
    tag = f"v{args.target}"
    release_setup.require_environment(api)
    _require_current_main(api, args.commit)
    _require_tag(api, tag, args.commit)
    archives = _workflow_bundle(args, repo)
    registry = crate_upload.Registry()
    ready, blocked = _registry_ready(registry, archives)
    if args.stage == "registry-check":
        _output(upload=str(bool(ready)).lower())
        return
    token = os.environ.get("CARGO_REGISTRY_TOKEN")
    if ready and not token:
        raise KitError("the crates.io OIDC action did not provide a token")
    for archive in ready:
        _require_current_main(api, args.commit)
        _require_tag(api, tag, args.commit)
        registry.publish(archive, token)
    if blocked:
        raise KitError("bootstrap the new crates and re-run the upload job")


def package_stage(root, args):
    cfg, head, repo = _candidate(root, args.commit, publish=True)
    tag = f"v{args.target}"
    api = release_setup.GitHub(repo, root)
    notes = changelog_notes(root, args.target)
    if cfg.language == "rust":
        names, _ = crates(root, args.target)
        archives = _workflow_bundle(args, repo)
        if sorted(archive.name for archive in archives) != names:
            raise KitError("verified crates differ from the checked-out Cargo manifests")
        tags = {tag: None}
    else:
        tags = go_tags(root, args.target, repo)
    if args.stage == "tag":
        for candidate in tags:
            _tag_object(api, candidate, head)
        for candidate in tags:
            _require_current_main(api, head)
            _tag(api, candidate, head)
            _require_tag(api, candidate, head)
        return
    for candidate in tags:
        _require_tag(api, candidate, head)
    if args.stage == "consumer":
        if cfg.language != "go":
            raise KitError("only Go packages use a proxy consumer")
        _go_consumer(tags, args.target, local=False)
    elif args.stage == "archive":
        if cfg.language != "go":
            raise KitError("only Go packages use a source archive")
        args.artifacts.mkdir(parents=True, exist_ok=True)
        _output(digest=_sha(_source_archive(root, args.artifacts, head, args.target)))
    else:
        if cfg.language == "rust":
            registry = crate_upload.Registry()
            if missing := [archive.name for archive in archives if not registry.published(archive)]:
                raise KitError("crates.io is missing verified releases: " + ", ".join(missing))
            artifacts = _rust_artifacts(args.artifacts, names, args.target)
        else:
            artifacts = [args.artifacts / f"source-{tag}.tar.gz"]
            if set(args.artifacts.iterdir()) != set(artifacts) or _sha(artifacts[0]) != args.digest:
                raise KitError("source archive differs from the attested archive")
        _require_current_main(api, head)
        _github_release(api, tag, notes, artifacts, head)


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


def _bootstrap_run(api, repo, run_id):
    run_record = api(f"actions/runs/{run_id}")
    if not run_record or (
            str(run_record["id"]), run_record["event"], run_record["head_branch"], run_record["path"],
            run_record["repository"]["full_name"].lower(), run_record["head_repository"]["full_name"].lower()
    ) != (run_id, "workflow_dispatch", "main", oss_check.RELEASE_WORKFLOW, repo, repo):
        raise KitError("bootstrap requires a release.yml dispatch on main of this repository")
    head = run_record["head_sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise KitError("invalid release run commit")
    workflow = api(f"contents/{oss_check.RELEASE_WORKFLOW}?ref={head}")
    expected = oss_check.rendered_release("rust", kit_commit(), kit_version())
    if not workflow or base64.b64decode(workflow["content"]) != expected.encode():
        raise KitError("use the pinned kit from the release run to bootstrap")
    # The canonical workflow names the immutable artifact with verify's manifest
    # digest. The GitHub run's listing authenticates that digest even for a local copy.
    candidates = []
    for row in api.pages(f"actions/runs/{run_id}/artifacts", "artifacts"):
        match = re.fullmatch(r"release-([1-9][0-9]*)-([0-9a-f]{64})", row["name"])
        if match and not row["expired"]:
            candidates.append((int(match[1]), row["name"], match[2]))
    if not candidates or len({candidate[2] for candidate in candidates}) != 1:
        raise KitError("release run needs an available, unambiguous verified artifact")
    _, name, digest = max(candidates)
    return head, name, digest


def bootstrap(root, args):
    cfg = config.load(root)
    if cfg.language != "rust":
        raise KitError("only Rust packages use registry bootstrap")
    repo = f"bowerbird-si/{cfg.name}"
    api = release_setup.GitHub(repo, root)
    run_id = args.run_id
    if run_id is None and args.artifacts:
        run_id = json.loads((args.artifacts / MANIFEST).read_text())["run_id"]
    if run_id is None:
        main = api("git/ref/heads/main")["object"]["sha"]
        _require_tag(api, f"v{args.target}", main)
        runs = api(f"actions/workflows/release.yml/runs?branch=main&event=workflow_dispatch&head_sha={main}")
        if runs and runs["workflow_runs"]:
            run_id = str(runs["workflow_runs"][0]["id"])
    if not isinstance(run_id, str) or not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise KitError("could not identify the release run; pass --run-id")
    head, name, digest = _bootstrap_run(api, repo, run_id)
    _require_current_main(api, head)
    _require_tag(api, f"v{args.target}", head)
    with tempfile.TemporaryDirectory() as temp:
        directory = args.artifacts or Path(temp)
        if not args.artifacts:
            run(["gh", "run", "download", run_id, "--repo", repo, "--name", name,
                 "--dir", str(directory)], root)
        archives = _bundle(directory, repo, head, args.target, digest, run_id)
    registry = crate_upload.Registry()
    ready, blocked, new = registry.plan(archives, bootstrap=True)
    if not ready:
        if blocked:
            raise KitError("re-run the upload job to publish existing dependencies before bootstrap")
        print("All verified versions are already available on crates.io.")
        release_setup.after_bootstrap(repo, [])
        return
    _require_current_main(api, head)
    _require_tag(api, f"v{args.target}", head)
    public = release_setup.GitHub(repo, None, public=True)
    token = _read_token(args.token_file)
    for archive in ready:
        _require_current_main(public, head)
        _require_tag(public, f"v{args.target}", head)
        registry.publish(archive, token)
    release_setup.after_bootstrap(repo, [archive.name for archive in ready])
    if set(new) & blocked:
        print("Some new crates need existing dependencies. Re-run upload, then bootstrap the remaining new crates.")


def main(root, args):
    try:
        if args.setup:
            if args.release_action or args.target:
                raise KitError("--setup can only be combined with --apply")
            cfg = config.load(root)
            if (root / oss_check.RELEASE_WORKFLOW).read_bytes() != oss_check.rendered_release(
                    cfg.language, cfg.kit_commit, cfg.kit_version).encode():
                raise KitError("release workflow differs from the pinned kit template; run kit upgrade")
            names = crates(root)[0] if cfg.language == "rust" else []
            return release_setup.setup(root, f"bowerbird-si/{cfg.name}", names, args.apply)
        if args.apply or not args.target:
            raise KitError(f"kit release {args.release_action} requires --version")
        release._version(args.target)
        if args.release_action == "verify":
            if args.artifacts:
                verify(root, args.target, args.artifacts.resolve())
            else:
                with tempfile.TemporaryDirectory() as temp:
                    verify(root, args.target, Path(temp))
                print("Temporary artifacts removed. Use --artifacts to keep a copy.")
        elif args.release_action == "bootstrap":
            if not args.token_file:
                raise KitError("bootstrap requires --token-file")
            bootstrap(root, args)
        elif not args.commit:
            raise KitError("publish requires the verified commit from the release run")
        elif args.stage in {"registry-check", "registry"}:
            if not args.artifacts or not args.digest:
                raise KitError("registry upload requires the verified artifact bundle and digest")
            upload(args)
        else:
            cfg = config.load(root)
            if (cfg.language == "rust" or args.stage == "release") and not (args.artifacts and args.digest):
                raise KitError("publish requires the verified artifacts and digest from the release run")
            if args.stage == "archive" and not args.artifacts:
                raise KitError("archive requires an output directory")
            package_stage(root, args)
        return 0
    except (OSError, ValueError, KeyError, tarfile.TarError) as error:
        raise KitError(f"kit release: {error}") from error
