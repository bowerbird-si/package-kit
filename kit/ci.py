"""Run package checks. On a shared box, use `nice -n 10 scripts/kit ci`."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import config, crate_upload, go_proxy, oss_check, parity, readme, release_setup
from .util import KitError, end_heading, git, heading, in_ci, run

STATICCHECK = "honnef.co/go/tools/cmd/staticcheck@v0.8.2"
GOVULNCHECK = "golang.org/x/vuln/cmd/govulncheck@v1.10.0"
GORELEASE = "golang.org/x/exp/cmd/gorelease@v0.0.0-20261201173642-769317750722"
STABLE_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
BUMP_ORDER = {None: 0, "patch": 1, "minor": 2, "major": 3}
DEPENDENCY_FLAGS = ["--workspace", "--all-features", "--locked"]
SERVICE_REF = re.compile(r"\{((?:postgres|redis|mysql)_url)\}")


class SkipStep(KitError):
    """The check has no work to do in this environment."""


def latest_tag(root: Path, prefix: str = "", *, exclude_version: str | None = None) -> str | None:
    """Highest stable version reachable from HEAD, ignoring tags on other branches."""
    return next(_stable_tags(root, prefix, exclude_version), None)


def _stable_tags(root: Path, prefix: str, exclude_version: str | None, *, merged: bool = True) -> Iterator[str]:
    if not git(["rev-parse", "--verify", "HEAD"], root, check=False):
        return
    scope = ["--merged", "HEAD"] if merged else []
    tags = git(["tag", *scope, "--list", f"{prefix}v*", "--sort=-version:refname"], root)
    for tag in tags.splitlines():
        version = tag[len(prefix) + 1:]
        if STABLE_VERSION.fullmatch(version) and version != exclude_version:
            yield tag


def _go_module_dir(name: str) -> bool:
    return not name.startswith((".", "_")) and name not in {"vendor", "testdata"}


def go_modules(root: Path) -> list[Path]:
    modules = []
    for directory, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if _go_module_dir(d))
        if "go.mod" in files:
            modules.append(Path(directory))
    return modules


def go_tag_prefix(root: Path, module: Path) -> str:
    return _go_tag_prefix(module.relative_to(root), oss_check.go_module(module).strip('"'))


def _go_tag_prefix(relative: Path, module_path: str) -> str:
    # Go permits a physical vN directory for a major-version module. Its tag
    # prefix omits that component when the module path ends in the same suffix.
    major = re.search(r"/(v[2-9]|v[1-9][0-9]+)$", module_path)
    if relative.parts and major and relative.name == major[1]:
        relative = relative.parent
    return relative.as_posix() + "/" if relative.parts else ""


def _go_modzip(root: Path) -> None:
    if git(["status", "--porcelain", "--untracked-files=normal", "--", "."], root):
        print("Working tree has changes. The module ZIP check covers committed files only.")
    commit = git(["rev-parse", "--verify", "HEAD"], root)
    repo_root = Path(git(["rev-parse", "--show-toplevel"], root))
    repo_prefix = root.resolve().relative_to(repo_root)
    modules = []
    files = run(["git", "ls-tree", "-r", "--name-only", "-z", commit], root, capture=True).stdout
    for file in files.split("\0"):
        manifest = Path(file)
        if manifest.name != "go.mod" or not all(map(_go_module_dir, manifest.parent.parts)):
            continue
        contents = git(["show", f"{commit}:./{file}"], root)
        module = oss_check.go_module_path(contents).strip('"')
        # GitHub paths use Go's built-in VCS mapping and need no HTTP discovery.
        match = re.fullmatch(r"(github\.com/[\w.-]+/[\w.-]+)(/.*)?", module, re.ASCII)
        if not match:
            raise KitError(f"{manifest}: the module path must be a GitHub path to check the ZIP offline")
        base = match[1]
        subdir = _go_tag_prefix(repo_prefix / manifest.parent, module).rstrip("/")
        major = re.search(r"/v(?:[2-9]|[1-9][0-9]+)$", module[len(base):])
        expected = "/".join(part for part in (base, subdir) if part) + (major[0] if major else "")
        if module != expected:
            raise KitError(f"{manifest}: module path must be {expected} for its repository directory")
        modules.append((f"https://{base}", module))
    if not modules:
        raise KitError("no committed Go modules found")
    go_proxy.check_module_zips(repo_root, commit, modules)


def event_range() -> str | None:
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if not event_path:
        return None
    try:
        event = json.loads(Path(event_path).read_text())
        if os.environ.get("GITHUB_EVENT_NAME") == "push":
            start, end = event["before"], event["after"]
        elif os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
            pr = event["pull_request"]
            start, end = pr["base"]["sha"], pr["head"]["sha"]
        else:
            return None
        if all(isinstance(s, str) and config.SHA_RE.fullmatch(s) and s != "0" * 40 for s in (start, end)):
            return f"{start}..{end}"
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def pinned_tool(name: str) -> str:
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        if installed := shutil.which(name):
            return installed
        raise SkipStep(f"{name} has no kit binary for this platform and is unavailable on PATH")

    spec = tomllib.loads(Path(__file__).with_name("tools.toml").read_text())[name]
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "bowerbird-kit" / "tools"
    dest = cache / f"{name}-{spec['version']}"
    binary = dest / name
    if binary.is_file() and os.access(binary, os.X_OK):
        return str(binary)

    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        archive = Path(tmp) / "download.tar.gz"
        print(f"Downloading {name} {spec['version']}")
        with urllib.request.urlopen(spec["url"], timeout=60) as response, archive.open("wb") as file:
            shutil.copyfileobj(response, file)
        with archive.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        if digest != spec["sha256"]:
            raise KitError(f"{name}: downloaded archive failed SHA-256 verification")
        with tarfile.open(archive, "r:gz") as tar:
            members = [member for member in tar if member.isfile() and Path(member.name).name == name]
            if len(members) != 1:
                raise KitError(f"{name}: expected one executable in the release archive")
            # Write just the executable at a known path, without extracting archive paths.
            extracted = Path(tmp) / name
            with tar.extractfile(members[0]) as source, extracted.open("wb") as target:
                shutil.copyfileobj(source, target)
            extracted.chmod(0o755)
            extracted.replace(binary)
    return str(binary)


def registry_version(crate: str, *, exclude_version: str | None = None) -> str | None:
    request = urllib.request.Request(f"https://crates.io/api/v1/crates/{crate}",
                                     headers={"User-Agent": "bowerbird-kit (https://github.com/bowerbird-si/package-kit)"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.load(response)
            version = data["crate"]["max_stable_version"]
            if version == exclude_version and exclude_version is not None:
                stable = [row["num"] for row in data["versions"]
                          if row["num"] != exclude_version and not row["yanked"]
                          and STABLE_VERSION.fullmatch(row["num"])]
                version = max(stable, key=lambda v: tuple(map(int, v.split("."))), default=None)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    if version is not None and (not isinstance(version, str) or not STABLE_VERSION.fullmatch(version)):
        raise KitError(f"crates.io returned an invalid stable version for {crate}: {version!r}")
    return version


def _rust_compare(root: Path, version: str, baseline: list[str]) -> str:
    # Force the patch-level checks even after the manifest has been bumped.
    command = [pinned_tool("cargo-semver-checks"), "semver-checks", "check-release",
               "--color", "never", "--release-type", "patch", *baseline]
    result = run(command, root, capture=True, check=False)
    print(result.stdout, end="")
    print(result.stderr, end="", file=sys.stderr)
    if result.returncode == 0:
        return "patch"
    if result.returncode != 100:
        raise KitError("cargo-semver-checks could not complete the comparison")
    bumps = re.findall(r"semver requires new (major|minor) version", result.stderr)
    if not bumps:
        raise KitError("cargo-semver-checks reported violations without a required bump")
    if version.startswith("0."):
        return "minor" if "major" in bumps else "patch"
    return max(bumps, key=BUMP_ORDER.__getitem__)


def rust_registry_baselines(root: Path, *, exclude_version: str | None = None, crate_name: str | None = None) -> dict[str, str]:
    _, members = oss_check.cargo_manifests(root)
    baselines = {}
    for _, manifest in members:
        if oss_check.publishable(manifest):
            name = manifest["package"]["name"]
            if crate_name and name != crate_name:
                continue
            if version := registry_version(name, exclude_version=exclude_version):
                baselines[name] = version
    return baselines


def _rust_bump(root: Path, tag: str | None, exclude_version: str | None) -> str | None:
    if tag:
        return _rust_compare(root, tag[1:], ["--workspace", "--baseline-rev", tag])
    baselines = rust_registry_baselines(root, exclude_version=exclude_version)
    if not baselines:
        print("first release: no baseline")
        return None
    return max((_rust_compare(root, version, ["-p", name, "--baseline-version", version])
                for name, version in baselines.items()), key=BUMP_ORDER.__getitem__)


def _library_targets(root, source_exists):
    _, members = oss_check.cargo_manifests(root)
    libraries = set()
    for path, manifest in members:
        source = oss_check.rust_lib_source(path, manifest)
        if oss_check.publishable(manifest) and source and source_exists(source):
            name = manifest["package"]["name"]
            libraries.add((name, manifest.get("lib", {}).get("name", name.replace("-", "_"))))
    return libraries


def _tagged_library_targets(root, tag):
    # Reuse workspace member discovery with baseline Cargo.toml files, then
    # resolve library sources against the same immutable Git tree.
    files = set(git(["ls-tree", "-r", "--name-only", "-z", tag], root).split("\0"))
    with tempfile.TemporaryDirectory() as temp:
        tree = Path(temp)
        for file in sorted(files):
            if file.rsplit("/", 1)[-1] != "Cargo.toml":
                continue
            path = tree / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(git(["show", f"{tag}:{file}"], root))
        return _library_targets(tree, lambda path: os.path.relpath(path, tree) in files)


def _registry_library_target(name, version):
    # Cargo's normalized manifest and the shipped source are the baseline, not
    # the current checkout. Inspect the archive without unpacking it to disk.
    if not crate_upload.NAME.fullmatch(name) or not STABLE_VERSION.fullmatch(version):
        raise KitError("invalid registry baseline crate name or version")
    stem = f"{name}-{version}"
    path = Path(stem) / "Cargo.toml"
    request = urllib.request.Request(f"https://static.crates.io/crates/{name}/{stem}.crate",
                                     headers={"User-Agent": release_setup.USER_AGENT})
    with urllib.request.urlopen(request, timeout=20) as response:
        data = crate_upload._response_bytes(response, crate_upload.MAX_CRATE)
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
        raw = compressed.read(crate_upload.MAX_TAR + 1)
    if len(raw) > crate_upload.MAX_TAR:
        raise KitError(f"{stem}: decompressed registry baseline exceeds the size limit")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:", tarinfo=crate_upload._BoundedTarInfo) as archive:
        members = {member.name: member for member in archive}
        member = members.get(path.as_posix())
        if not member or not member.isfile() or not 0 < member.size <= crate_upload.MAX_MANIFEST:
            raise KitError(f"{stem}: invalid Cargo.toml in registry baseline")
        with archive.extractfile(member) as file:
            manifest = tomllib.loads(file.read().decode("utf-8"))
        package = manifest["package"]
        if (package["name"], package["version"]) != (name, version):
            raise KitError(f"{stem}: registry baseline has a different name or version")
        source = oss_check.rust_lib_source(path, manifest)
        if source and (entry := members.get(source.as_posix())) and entry.isfile():
            return manifest.get("lib", {}).get("name", name.replace("-", "_"))
        return None


def _app_bump(root, tag, exclude_version):
    current = _library_targets(root, Path.is_file)
    if not tag:
        targets = dict(current)
        bumps = []
        baselines = rust_registry_baselines(root, exclude_version=exclude_version)
        for name, version in baselines.items():
            baseline, target = _registry_library_target(name, version), targets.get(name)
            if baseline and baseline != target:
                print(f"{name}: removed library target {baseline} since {version} (breaking change)")
                bumps.append("minor" if version.startswith("0.") else "major")
            elif baseline:
                bumps.append(_rust_compare(root, version, ["-p", name, "--baseline-version", version]))
            elif target:
                bumps.append("patch" if version.startswith("0.") else "minor")
        if baselines and targets.keys() - baselines.keys():
            # A new crate uses the workspace's latest published version for its addition policy.
            stable_api = any(not version.startswith("0.") for version in baselines.values())
            bumps.append("minor" if stable_api else "patch")
        return max(bumps, key=BUMP_ORDER.__getitem__, default=None)

    baseline = _tagged_library_targets(root, tag)
    bumps = []
    for name, target in sorted(baseline - current):
        print(f"{name}: removed library target {target} since {tag} (breaking change)")
        bumps.append("minor" if tag.startswith("v0.") else "major")
    for name, _ in sorted(current & baseline):
        bumps.append(_rust_compare(root, tag[1:], ["-p", name, "--baseline-rev", tag]))
    if current - baseline:
        bumps.append("patch" if tag.startswith("v0.") else "minor")
    return max(bumps, key=BUMP_ORDER.__getitem__, default=None)


def _go_tool(tool: str, root: Path, *args: str, capture: bool = False):
    """Run a pinned Go tool, built with a toolchain at least as new as the package's `go` directive.

    A tool built with an older Go can't read newer code ("requires newer Go version", generic methods), so
    the build toolchain is the newest of: the module's go directive, its `toolchain` directive (a patch
    release whose standard library has no known vulnerabilities), the active toolchain and Go 1.26 (the
    oldest these tool releases build with).
    """
    def parse(text: str) -> tuple[int, int, int] | None:
        m = re.fullmatch(r"(?:go)?(\d+)\.(\d+)(?:\.(\d+))?[0-9A-Za-z.-]*", text.strip())
        return (int(m[1]), int(m[2]), int(m[3] or 0)) if m else None

    active = parse(run(["go", "env", "GOVERSION"], root, capture=True).stdout)
    wanted = parse(oss_check.go_version(root) or "") if (root / "go.mod").is_file() else None
    pinned = None
    if (root / "go.mod").is_file():
        m = re.search(r"(?m)^toolchain\s+(go\S+)\s*$", (root / "go.mod").read_text())
        pinned = parse(m.group(1)) if m else None
    best = max(v for v in (active, wanted, pinned, (1, 26, 0)) if v)
    toolchain = "go{}.{}.{}".format(*best)
    print(f"Building {tool} with {toolchain}", flush=True)
    return run(["go", "run", tool, *args], root, env={"GOTOOLCHAIN": toolchain},
               check=not capture, capture=capture)


@dataclass(frozen=True)
class GoBaseline:
    tag: str
    prefix: str
    argument: str

    @property
    def version(self) -> str:
        return self.tag[len(self.prefix):]


_GoVersionKey = tuple[int, int, int, bool]


def _go_version_key(version: str) -> _GoVersionKey:
    # Only stable tags are compared to these endpoints, so we only need to
    # distinguish a prerelease from the stable version of the same X.Y.Z.
    match = re.fullmatch(r"v(\d+)(?:\.(\d+)(?:\.(\d+))?)?(-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?",
                         version.strip('"'))
    if not match:
        raise KitError(f"invalid Go retract version {version!r}")
    return (int(match[1]), int(match[2] or 0), int(match[3] or 0), match[4] is None)


def _go_retractions(manifest: str) -> list[tuple[_GoVersionKey, _GoVersionKey]]:
    intervals = []
    in_block = False
    for line in manifest.splitlines():
        line = line.partition("//")[0].strip()
        if not line:
            continue
        if not in_block:
            if not re.match(r"^retract(?:\s|\()", line):
                continue
            line = line.removeprefix("retract").strip()
            if line == "(":
                in_block = True
                continue
        elif line == ")":
            in_block = False
            continue
        if interval := re.fullmatch(r"\[\s*([^,]+),([^\]]+)\]", line):
            low, high = map(_go_version_key, (part.strip() for part in interval.groups()))
        else:
            low = high = _go_version_key(line)
        intervals.append((low, high))
    return intervals


def go_baselines(root: Path, *, exclude_version: str | None = None) -> dict[Path, GoBaseline]:
    """Select the newest fetchable, non-retracted stable tag for each committed module."""
    if not git(["rev-parse", "--verify", "HEAD"], root, check=False):
        return {}
    files = git(["ls-tree", "-r", "--name-only", "-z", "HEAD"], root).split("\0")
    baselines = {}
    deadline = time.monotonic() + go_proxy.BASE_LOOKUP_SECONDS
    for file in files:
        manifest = Path(file)
        if manifest.name != "go.mod" or not all(map(_go_module_dir, manifest.parent.parts)):
            continue
        contents = git(["show", f"HEAD:./{file}"], root)
        module_path = oss_check.go_module_path(contents).strip('"')
        prefix = _go_tag_prefix(manifest.parent, module_path)
        retractions = _go_retractions(contents)
        for tag in _stable_tags(root, prefix, exclude_version):
            version = tag[len(prefix):]
            key = _go_version_key(version)
            if any(low <= key <= high for low, high in retractions):
                continue
            original = git(["show", f"{tag}:./{file}"], root, check=False)
            if not original and re.fullmatch(r"v[0-9]+", manifest.parent.name):
                old_manifest = manifest.parent.parent / "go.mod"
                original = git(["show", f"{tag}:./{old_manifest.as_posix()}"], root, check=False)
            old_path = oss_check.go_module_path(original).strip('"')
            if old_path and old_path != module_path:
                argument = f"{old_path}@{version}"
            else:
                argument = version
                # gorelease adjusts the current path to the tag's major
                # when the comparison has no explicit module path.
                major = key[0]
                if module_path.startswith("gopkg.in/"):
                    old_path = re.sub(r"\.v[0-9]+(-unstable)?$", f".v{major}", module_path)
                else:
                    stem = re.sub(r"/v(?:[2-9]|[1-9][0-9]+)$", "", module_path)
                    old_path = f"{stem}/v{major}" if major >= 2 else stem
            if refusal := go_proxy.base_refusal(old_path, version, deadline):
                print(f"{manifest.parent}: skipping Go base {tag}: {refusal}", flush=True)
                continue
            baselines[root / manifest.parent] = GoBaseline(tag, prefix, argument)
            break
        else:
            print(f"{manifest.parent}: first release: no baseline")
    return baselines


def _go_bump(root: Path, baselines: dict[Path, GoBaseline], *, backport: bool = False) -> str | None:
    bumps = []
    for module, baseline in baselines.items():
        result = _go_tool(GORELEASE, module, f"-base={baseline.argument}", capture=True)
        print(result.stdout, end="")
        print(result.stderr, end="", file=sys.stderr)
        changed_path = "@" in baseline.argument
        breaking = changed_path or bool(re.search(r"(?m)^## incompatible changes$", result.stdout))
        feature = bool(re.search(r"(?m)^## compatible changes$", result.stdout))
        errors = re.search(r"(?m)^(?:# diagnostics|## errors in (?:base|release) version:)", result.stdout)
        reported_break = ("Incompatible changes were detected." in result.stdout
                          or (changed_path and "Base module path is different from release." in result.stdout))
        # Our release tags the commit while the push run on main is still checking it. gorelease then names
        # the new tag as the most recent version; the comparison itself is complete.
        # On a support line a newer minor is already published by design.
        no_suggestion = ((backport or os.environ.get("GITHUB_EVENT_NAME") == "push")
                         and "Can only suggest a release version when compared against the most recent version"
                         in result.stdout)
        if errors or (result.returncode and not (breaking and reported_break) and not no_suggestion):
            raise KitError(f"gorelease could not complete the comparison for {module.relative_to(root)}")
        if baseline.version.startswith("v0."):
            bumps.append("minor" if breaking else "patch")
        else:
            bumps.append("major" if breaking else "minor" if feature else "patch")
    return max(bumps, key=BUMP_ORDER.__getitem__, default=None)


def required_bump(root: Path, *, exclude_version: str | None = None, crate_name: str | None = None,
                  go_bases: dict[Path, GoBaseline] | None = None, backport: bool = False) -> str | None:
    """Return the largest API bump required under the kit's 0.x policy."""
    cfg = config.load(root)
    try:
        if cfg.independent_crates:
            _, members = oss_check.cargo_manifests(root)
            names = [m["package"]["name"] for _, m in members if oss_check.publishable(m)]
            bumps = []
            for name in ([crate_name] if crate_name else names):
                if tag := latest_tag(root, f"{name}/", exclude_version=exclude_version):
                    bumps.append(_rust_compare(root, tag.rsplit("/v", 1)[1], ["-p", name, "--baseline-rev", tag]))
                elif version := registry_version(name, exclude_version=exclude_version):
                    bumps.append(_rust_compare(root, version, ["-p", name, "--baseline-version", version]))
            bump = max(bumps, key=BUMP_ORDER.__getitem__, default=None)
        elif cfg.app:
            bump = _app_bump(root, latest_tag(root, exclude_version=exclude_version), exclude_version)
        elif cfg.language == "rust":
            bump = _rust_bump(root, latest_tag(root, exclude_version=exclude_version), exclude_version)
        else:
            if go_bases is None:
                go_bases = go_baselines(root, exclude_version=exclude_version)
            bump = _go_bump(root, go_bases, backport=backport)
    except (OSError, ValueError, KeyError, tarfile.TarError) as error:
        raise KitError(f"semver comparison failed: {error}") from error
    if bump:
        print(f"Required version bump: {bump}")
    return bump


def _go_support_line(root: Path) -> bool:
    from .stats import latest_release

    if config.load(root).language != "go" or not (release := latest_release(root)):
        return False
    line = tuple(map(int, release["version"].split(".")[:2]))
    # A newer minor lives outside the support branch's ancestry.
    modules = go_modules(root)
    for module in modules:
        prefix = go_tag_prefix(root, module)
        latest = next(_stable_tags(root, prefix, None, merged=False), None)
        if not latest or line >= _go_version_key(latest[len(prefix):])[:2]:
            return False
    return bool(modules)


def _semver(root: Path) -> None:
    try:
        backport = _go_support_line(root)
        bump = required_bump(root, backport=backport)
    except SkipStep:
        raise
    except KitError as error:
        if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
            raise
        raise SkipStep(f"semver report unavailable: {error}") from error
    if backport and bump in ("minor", "major"):
        raise KitError(f"Go support lines allow only patches, but the API requires a {bump} bump")


def _rust_msrv(root: Path) -> None:
    version = oss_check.rust_version(root)
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version):
        raise KitError("Cargo manifests need a rust-version for the MSRV check")
    if version.count(".") == 1:
        version += ".0"
    installed = run(["rustup", "run", version, "rustc", "--version"], root, check=False, capture=True)
    if installed.returncode != 0:
        run(["rustup", "toolchain", "install", version, "--profile", "minimal"], root)
    run(["cargo", f"+{version}", "check", *DEPENDENCY_FLAGS], root)


def _rust_features(root: Path) -> None:
    """Every published crate builds with --no-default-features, so optional features stay optional."""
    _, members = oss_check.cargo_manifests(root)
    crates = [m["package"]["name"] for _, m in members if oss_check.publishable(m) and m.get("features", {}).get("default")]
    if not crates:
        raise SkipStep("no published crate has default features")
    for crate in crates:
        run(["cargo", "check", "-p", crate, "--no-default-features", "--locked"], root)


def _rust_examples(root: Path, cfg: config.KitToml) -> None:
    run(["cargo", "build", "--workspace", "--examples", "--locked"], root)
    for example in cfg.run_examples:
        if not isinstance(example, str) or not example:
            raise KitError("[ci] run_examples entries must be example names")
        run(["cargo", "run", "--locked", "--example", example], root)


def _gofmt(root: Path) -> None:
    files = []
    for directory, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in {"vendor", ".git"})
        files.extend(str((Path(directory) / name).relative_to(root)) for name in sorted(names)
                     if name.endswith(".go") and not (Path(directory) / name).is_symlink())
    if not files:
        return
    # Pass explicit paths because gofmt's directory walk includes vendor.
    unformatted = []
    for start in range(0, len(files), 100):
        result = run(["gofmt", "-l", "--", *files[start:start + 100]], root, capture=True)
        unformatted.extend(result.stdout.splitlines())
    if unformatted:
        raise KitError("gofmt found unformatted files:\n" + "\n".join(unformatted))


def _go_test_386(root: Path, exclude: list[str]) -> None:
    host = run(["go", "env", "GOHOSTARCH"], root, capture=True).stdout.strip()
    # Without exclusions, keep discovery on 386 so 386-only packages are tested too.
    packages = ["./..."]
    if exclude:
        host_env = {"GOARCH": host}
        discovered = run(["go", "list", "./..."], root, env=host_env, capture=True).stdout.splitlines()
        module_packages = set(discovered)
        excluded = set()
        for pattern in exclude:
            # With -e, a missing literal path yields a placeholder instead of an
            # error. Only import paths from the successful module listing count.
            matches = run(["go", "list", "-e", pattern], root, env=host_env, capture=True).stdout.splitlines()
            matched = module_packages.intersection(matches)
            if not matched:
                raise KitError(f"test_386_exclude {pattern} matches no package; remove it")
            excluded.update(matched)
        packages = [package for package in discovered if package not in excluded]
        print("Excluded from test-386: " + ", ".join(sorted(excluded)), flush=True)
        if not packages:
            raise KitError("test_386_exclude excludes every package; use [ci.skip] test-386 instead")
    env = {"GOARCH": "386", "CGO_ENABLED": "0"}
    if host in {"amd64", "386"}:
        run(["go", "test", *packages], root, env=env)
        return
    # Vet checks the 386 build, including test sources, without executing a 386 binary.
    run(["go", "vet", *packages], root, env=env)
    raise SkipStep("386 build checked with go vet. The 386 tests run on x86 hosts and in CI.")


def _go_minimum(root: Path) -> None:
    # Ask modern Go to resolve/download the exact toolchain. Call its own binary
    # with GOTOOLCHAIN=local so a later go.mod or go.work cannot switch compilers.
    version = oss_check.go_version(root)
    if not version:
        raise KitError("go.mod needs a go directive for the minimum version check")
    parts = version.split(".")
    if len(parts) == 2 and (int(parts[0]), int(parts[1])) >= (1, 21):
        version += ".0"
    env = {"GOTOOLCHAIN": f"go{version}", "GOWORK": "off"}
    goroot = run(["go", "env", "GOROOT"], root, env=env, capture=True).stdout.strip()
    binary = str(Path(goroot) / "bin" / ("go.exe" if os.name == "nt" else "go"))
    env["GOTOOLCHAIN"] = "local"
    actual = run([binary, "version"], root, env=env, capture=True).stdout.split()
    if len(actual) < 3 or actual[2] != f"go{version}":
        raise KitError(f"expected exactly Go {version}, got {' '.join(actual)}")
    print(f"Minimum Go toolchain: {' '.join(actual[2:])} ({binary})", flush=True)
    run([binary, "vet", "./..."], root, env=env)
    run([binary, "test", "./..."], root, env=env)


def _go_examples(root: Path) -> None:
    if not (root / "examples").is_dir():
        raise SkipStep("no examples/ directory; Example functions run with go test")
    run(["go", "build", "./examples/..."], root)


def _oss(root: Path) -> None:
    if oss_check.main(root, network=in_ci(), rev_range=event_range()):
        raise KitError("oss-check reported errors")


def _readme(root: Path, cfg: config.KitToml) -> None:
    if stale := readme.stale_sections(root, cfg):
        raise KitError(f"README sections stale or missing: {', '.join(stale)}; run scripts/kit readme")


def _fixture_files(root: Path) -> dict[Path, Path | None]:
    if not root.is_dir():
        raise KitError(f"fixtures directory is missing: {root}")
    return {path.relative_to(root): path if path.is_file() else None
            for path in root.rglob("*")}


def _parity(root: Path) -> None:
    contract = parity.load(root)
    if contract.fixture_source == "self" and not in_ci() and os.environ.get("KIT_PARITY_DOCKER") != "1":
        raise SkipStep("the fixtures are regenerated in the pinned image in CI. Locally, run "
                       "`scripts/kit parity check` with Docker, or `scripts/kit parity regenerate --local` "
                       "with the PHP on PATH (not normative); KIT_PARITY_DOCKER=1 makes this step use Docker")
    parity.check(contract)


# Image index digests allow Docker to select the runner's architecture.
SERVICE_IMAGES = {
    "postgres": ("postgres:17-alpine@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73", 5432),
    "redis": ("redis:8-alpine@sha256:5af80107c1eeecb484a2269b80a26d12bfa6521787da4663bd9f19f60a163483", 6379),
    "mysql": ("mysql:8.4@sha256:dda33f32f0a2dce4cdbf3ffc3ea4db2a99d8f3fa4f22ad41986995f5b9fa46e5", 3306),
}
# Fixed test credentials for the disposable, loopback-only containers.
SERVICE_OPTIONS = {
    "postgres": ["-e", "POSTGRES_USER=kit", "-e", "POSTGRES_PASSWORD=kit", "-e", "POSTGRES_DB=kit"],
    "redis": [],
    "mysql": ["-e", "MYSQL_ROOT_PASSWORD=kit", "-e", "MYSQL_USER=kit", "-e", "MYSQL_PASSWORD=kit",
              "-e", "MYSQL_DATABASE=kit"],
}
READY_COMMANDS = {
    "postgres": ["env", "PGPASSWORD=kit", "psql", "-h", "127.0.0.1", "-U", "kit", "-d", "kit", "-c", "SELECT 1"],
    "redis": ["redis-cli", "ping"],
    "mysql": ["mysql", "-h", "127.0.0.1", "-ukit", "-pkit", "kit", "-e", "SELECT 1"],
}


def _start_service(root: Path, service: str, stack: ExitStack) -> str:
    image, port = SERVICE_IMAGES[service]
    container = run(["docker", "run", "-d", "-p", f"127.0.0.1::{port}/tcp",
                     *SERVICE_OPTIONS[service], image], root, capture=True).stdout.strip()
    stack.callback(run, ["docker", "rm", "-f", container], root)
    address = run(["docker", "port", container, f"{port}/tcp"], root, capture=True).stdout.strip()
    if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", address):
        raise KitError(f"could not resolve the {service} service port: {address!r}")
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        status = run(["docker", "exec", container, *READY_COMMANDS[service]], root, check=False, capture=True)
        if status.returncode == 0:
            auth = "" if service == "redis" else "kit:kit@"
            database = "" if service == "redis" else "/kit"
            return f"{service}://{auth}{address}{database}"
        time.sleep(2)
    raise KitError(f"{service} service did not become ready in 90 seconds")


@contextmanager
def _environment(root: Path, cfg: config.KitToml):
    with ExitStack() as stack:
        urls = {}
        if in_ci():
            for service in dict.fromkeys(cfg.services):
                urls[f"{service}_url"] = _start_service(root, service, stack)
        elif cfg.services:
            print(f"Local run: leaving {', '.join(cfg.services)} stopped; tests needing services will skip "
                  "unless configured in your environment.")

        env = dict(urls)
        for key, value in cfg.env.items():
            missing = set(SERVICE_REF.findall(value)) - urls.keys()
            if missing:
                if in_ci():
                    raise KitError(f"[ci.env] {key} references unconfigured services: {', '.join(sorted(missing))}")
                continue
            env[key] = SERVICE_REF.sub(lambda match: urls[match[1]], value)
        previous = {key: os.environ.get(key) for key in env}
        try:
            os.environ.update(env)
            yield
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def _steps(root: Path, cfg: config.KitToml) -> dict:
    if cfg.language == "rust":
        steps = {
            "fmt": ("Check Rust formatting", lambda: run(["cargo", "fmt", "--all", "--check"], root)),
            "clippy": ("Lint all Rust targets with Clippy", lambda: run(
                ["cargo", "clippy", *DEPENDENCY_FLAGS, "--all-targets", "--", "-D", "warnings"], root)),
            "test": ("Run Rust tests with every feature", lambda: run(
                ["cargo", "test", *DEPENDENCY_FLAGS], root)),
            "doc": ("Build Rust API docs with warnings denied", lambda: run(
                ["cargo", "doc", *DEPENDENCY_FLAGS, "--no-deps"], root, env={"RUSTDOCFLAGS": "-D warnings"})),
            "features": ("Build each crate without its default features", lambda: _rust_features(root)),
            "msrv": ("Build with the manifest's minimum Rust version", lambda: _rust_msrv(root)),
            "deny": ("Check Rust advisories, licenses, bans and sources", lambda: run(
                [pinned_tool("cargo-deny"), "check", "advisories", "licenses", "bans", "sources"], root)),
            "semver": ("Report the required version bump", lambda: _semver(root)),
            "examples": ("Build Rust examples and run the configured ones", lambda: _rust_examples(root, cfg)),
            "machete": ("Check for unused Rust dependencies (opt-in)", lambda: run(
                [pinned_tool("cargo-machete")], root)),
        }
    else:
        steps = {
            "gofmt": ("Check Go formatting outside vendor", lambda: _gofmt(root)),
            "vet": ("Check Go code with go vet", lambda: run(["go", "vet", "./..."], root)),
            "tidy": ("Check that go.mod and go.sum are tidy", lambda: run(["go", "mod", "tidy", "-diff"], root)),
            "modzip": ("Check that the Go proxy can build the module zip", lambda: _go_modzip(root)),
            "test": ("Run Go tests with the race detector", lambda: run(["go", "test", "-race", "./..."], root)),
            "test-386": ("Run Go tests on 32-bit GOARCH=386", lambda: _go_test_386(root, cfg.test_386_exclude)),
            "minimum": ("Vet and test with the exact minimum Go version", lambda: _go_minimum(root)),
            "staticcheck": ("Lint Go code with Staticcheck", lambda: _go_tool(STATICCHECK, root, "./...")),
            "govulncheck": ("Check Go dependencies for reachable vulnerabilities", lambda: _go_tool(
                GOVULNCHECK, root, "./...")),
            "semver": ("Report the required version bump", lambda: _semver(root)),
            "examples": ("Build Go examples under examples/", lambda: _go_examples(root)),
        }
    steps["oss-check"] = ("Check package standards", lambda: _oss(root))
    steps["readme"] = ("Check the generated README sections", lambda: _readme(root, cfg))
    if cfg.is_port:
        steps["parity"] = ("Check PHP parity fixtures", lambda: _parity(root))
    return steps


def main(root: Path, steps: list[str], list_only: bool, *,
         release_semver: Callable[[], None] | None = None) -> int:
    cfg = config.load(root)
    available = _steps(root, cfg)
    if release_semver:
        available["semver"] = ("Enforce the required release bump", release_semver)
    if unknown := (set(steps) | cfg.skip.keys()) - available.keys():
        raise KitError(f"unknown CI steps for this package: {', '.join(sorted(unknown))}; see kit ci --list")
    if list_only:
        for name, (description, _) in available.items():
            print(f"{name:<12} {description}")
        return 0
    selected = list(dict.fromkeys(steps)) if steps else [name for name in available if name != "machete"]
    results = []
    with _environment(root, cfg):
        for name in selected:
            start = time.monotonic()
            heading(name)
            state, reason = "PASS", ""
            try:
                if name in cfg.skip and not (name == "semver" and release_semver):
                    raise SkipStep(cfg.skip[name])
                available[name][1]()
            except SkipStep as error:
                state, reason = "SKIP", str(error)
            except (KitError, OSError, ValueError, tarfile.TarError) as error:
                state, reason = "FAIL", str(error)
            finally:
                end_heading()
            if reason:
                print(f"{state}: {reason}")
            results.append((name, state, time.monotonic() - start, reason))
    print("\nCI summary")
    for name, state, elapsed, reason in results:
        detail = f" — {reason.splitlines()[0]}" if reason else ""
        print(f"  {state:<4}  {name:<12} {elapsed:7.2f}s{detail}")
    return int(any(state == "FAIL" for _, state, _, _ in results))
