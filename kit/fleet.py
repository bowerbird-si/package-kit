"""Read-only package checks and issue reconciliation for the central daily run."""

from __future__ import annotations

import base64
import collections
import dataclasses
import datetime as dt
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config, go_proxy, oss_check
from .framework import (GO_MODULE, MODULE_VERSION, RELEASE, go_latest, go_requirement,
                        requirement_matches, rust_dependencies, rust_releases, version_tuple)
from .util import KIT_REPO, KIT_ROOT, KitError

ORG = "bowerbird-si"
RUST_FRAMEWORK = "https://github.com/laravel/rust-framework"
GO_FRAMEWORK = "https://github.com/laravel/go-framework"
ISSUES = f"/repos/{KIT_REPO}/issues"
REPO = re.compile(r"bowerbird-si/[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}\Z")
ADVISORY = re.compile(r"\b(?:RUSTSEC|GO)-\d{4}-\d{4,10}\b", re.ASCII)
KIT_LAG = "kit-lag"
MARKER = re.compile(r"^<!-- fleet-key: ([a-zA-Z0-9:/_.+-]{1,200}) -->$", re.M)
CASES = {"head", "latest", "lowest", "advisories"}
# behind-head: the framework head is a newer minor than the package requires, so the head case is not built.
STATUSES = {"pass", "fail", "unused-patch", "behind-head", "error", "skipped"}
MAX_RESULT = 256 * 1024
MAX_LOG = 4000
MATRIX_LIMIT = 256
MAX_RESULTS = 4 * MATRIX_LIMIT  # Four sequential check matrices in fleet.yml.


def request_json(url: str, *, method: str = "GET", data=None, token: str = ""):
    headers = {"Accept": "application/json", "User-Agent": "bowerbird-si-package-kit-fleet"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if url.startswith("https://api.github.com/"):
        headers["X-GitHub-Api-Version"] = "2022-11-28"
    payload = None
    if data is not None:
        payload = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=payload, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise KitError("fleet API response exceeds the size limit")
        return json.loads(raw) if raw else None


# GitHub asks clients to space out content-creating requests and to wait before retrying a secondary
# rate limit; a burst of issue writes otherwise stops the report halfway.
WRITE_PAUSE = 1.0
RATE_LIMIT_RETRIES = 5
RATE_LIMIT_WAIT = 60
MAX_RATE_LIMIT_WAIT = 300


def rate_limit_wait(error: urllib.error.HTTPError) -> int | None:
    """Seconds to wait before retrying a rate-limited request, or None when it was not rate limited."""
    headers = error.headers or {}
    if error.code not in (403, 429):
        return None
    try:
        message = error.read(4096).decode(errors="replace").lower()
    except (OSError, AttributeError):
        message = ""
    retry_after = headers.get("retry-after")
    if error.code == 403 and not (retry_after or headers.get("x-ratelimit-remaining") == "0"
                                  or "rate limit" in message):
        return None
    try:
        if retry_after:
            wait = int(retry_after)
        elif headers.get("x-ratelimit-remaining") == "0":
            wait = int(headers.get("x-ratelimit-reset")) - int(time.time())
        else:
            wait = RATE_LIMIT_WAIT
    except (TypeError, ValueError):
        wait = RATE_LIMIT_WAIT
    return min(max(wait, 1), MAX_RATE_LIMIT_WAIT)


class GitHub:
    def __init__(self, token: str = ""):
        self.token = token
        self.last_write = 0.0

    def request(self, path: str, *, method: str = "GET", data=None, missing_ok=False):
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            if method != "GET":
                time.sleep(max(0.0, self.last_write + WRITE_PAUSE - time.monotonic()))
                self.last_write = time.monotonic()
            try:
                return request_json(f"https://api.github.com{path}", method=method, data=data, token=self.token)
            except urllib.error.HTTPError as error:
                if error.code == 404 and missing_ok:
                    return None
                wait = rate_limit_wait(error)
                if wait is None or attempt == RATE_LIMIT_RETRIES:
                    raise KitError(f"GitHub {method} {path}: HTTP {error.code}") from error
                print(f"fleet: GitHub {method} {path} is rate limited; retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
        raise AssertionError("unreachable")

    def pages(self, path: str):
        separator = "&" if "?" in path else "?"
        for page in range(1, 101):
            items = self.request(f"{path}{separator}per_page=100&page={page}")
            yield from items
            if len(items) < 100:
                return
        raise KitError("GitHub pagination limit exceeded")


def package_pin(raw: bytes) -> dict:
    try:
        cfg = tomllib.loads(raw.decode())
        language = cfg["package"]["language"]
        version, commit = cfg["kit"]["version"], cfg["kit"]["commit"]
    except (ValueError, KeyError, TypeError) as error:
        raise KitError("invalid kit.toml") from error
    if not (isinstance(language, str) and language in config.LANGUAGES
            and isinstance(version, str) and len(version) <= 29 and config.VERSION_RE.fullmatch(version)
            and isinstance(commit, str) and config.SHA_RE.fullmatch(commit)):
        raise KitError("invalid language or kit pin in kit.toml")
    return {"language": language, "kit_version": version, "kit_commit": commit}


def discover(api: GitHub, packages: list[str] | None) -> list[dict]:
    selected = {name.casefold() if "/" in name else f"{ORG}/{name.casefold()}" for name in packages or []}
    matrix = []
    for repo in api.pages(f"/orgs/{ORG}/repos?type=public"):
        name = repo["full_name"]
        if (repo["private"] or repo["archived"] or not REPO.fullmatch(name)
                or (selected and name.casefold() not in selected)):
            continue
        # One Contents request per package would exhaust the workflow token at 1,000 repos.
        # Read public files without credentials. Confirm misses through the API before skipping.
        ref = urllib.parse.quote(repo["default_branch"], safe="/")
        try:
            with urllib.request.urlopen(f"https://raw.githubusercontent.com/{name}/refs/heads/{ref}/kit.toml",
                                        timeout=30) as response:
                raw = response.read(MAX_RESULT)
        except OSError:
            branch = urllib.parse.urlencode({"ref": repo["default_branch"]})
            file = api.request(f"/repos/{name}/contents/kit.toml?{branch}", missing_ok=True)
            if file is None:
                continue
            if file.get("encoding") != "base64" or file.get("size", MAX_RESULT) >= MAX_RESULT:
                raise KitError(f"{name}: unsupported kit.toml")
            raw = base64.b64decode(file["content"])
        if len(raw) >= MAX_RESULT:
            raise KitError(f"{name}: unsupported kit.toml")
        matrix.append({"repo": name, **package_pin(raw)})
    return sorted(matrix, key=lambda row: row["repo"])


def batches(rows: list[dict]) -> list[list[dict]]:
    """Pass only job inputs to Actions. The report uses the full discovery manifest."""
    if len(rows) > MAX_RESULTS:
        raise KitError(f"more than {MAX_RESULTS} packages: add another check matrix to fleet.yml")
    jobs = [{"repo": row["repo"], "language": row["language"]} for row in rows]
    return [jobs[start:start + MATRIX_LIMIT] for start in range(0, len(jobs), MATRIX_LIMIT)]


def rust_requirements(root: Path) -> set[str]:
    return {entry.version for entry in rust_dependencies(root)
            if entry.dependency == "laravel-rust" and entry.version}


def cargo_resolution(metadata: dict, expected: str, *, head: bool) -> tuple[bool, str]:
    packages = [item for item in metadata["packages"] if item["name"] == "laravel-rust"]
    resolved = []
    matches = bool(packages)
    for item in packages:
        source = item["source"] or ""
        sha = source.rpartition("#")[2]
        if source.startswith("git+") and config.SHA_RE.fullmatch(sha):
            resolved.append(sha)
        else:
            resolved.append(item["version"])
        origin = source.removeprefix("git+").partition("?")[0].partition("#")[0]
        if head:
            matches &= source.startswith("git+") and origin.rstrip("/") in {RUST_FRAMEWORK, RUST_FRAMEWORK + ".git"} and sha == expected
        else:
            matches &= source in {"registry+https://github.com/rust-lang/crates.io-index",
                                  "sparse+https://index.crates.io/"} and item["version"] == expected
    return matches, ", ".join(sorted(set(resolved)))


def go_resolution(module: dict, expected: str, *, head: bool) -> tuple[bool, str]:
    version = module.get("Version", "")
    match = (bool(re.search(r"(?:-|\.)\d{14}-" + re.escape(expected[:12]) + r"(?:\+incompatible)?\Z", version))
             if head else version == expected)
    return module.get("Path") == GO_MODULE and not module.get("Replace") and match, version


LAG_DAYS = 14


def next_release(pin: dict, tags: dict[str, str]) -> str | None:
    """The first kit release after the pinned one; the pin has been behind since it was tagged."""
    newer = [tag for tag in tags if version_tuple(tag) > version_tuple(pin["kit_version"])]
    return min(newer, key=version_tuple) if newer else None


def lag_info(pin: dict, tags: dict[str, str], behind_since: dt.date | None, today: dt.date) -> dict | None:
    """`behind_since` is the date of the first release after the pin."""
    if not tags:
        return None
    latest = max(tags, key=version_tuple)
    current = pin["kit_version"]
    behind = sum(version_tuple(tag) > version_tuple(current) for tag in tags)
    matches = pin["kit_commit"] == tags[latest]
    days = max(0, (today - behind_since).days) if behind_since else None
    if matches or behind == 0:
        behind, days = 0, 0
    return {"pinned": current, "latest": latest, "latest_commit": tags[latest], "releases_behind": behind,
            "minor_behind": behind > 0 and version_tuple(latest)[:2] > version_tuple(current)[:2],
            "days_behind": days, "matches_latest_commit": matches}


def lag_problem(lag: dict | None) -> bool:
    """Overdue when a newer minor exists, or when any newer release has waited more than LAG_DAYS days."""
    return lag is not None and lag["releases_behind"] > 0 and (
        lag["minor_behind"] or (lag["days_behind"] or 0) > LAG_DAYS)


def kit_lags(api: GitHub, pins: dict[str, dict]) -> tuple[dict, list[str]]:
    if not pins:
        return {}, []
    tags = {}
    base = f"/repos/{KIT_REPO}"
    try:
        for tag in api.pages(f"{base}/tags"):
            name = tag["name"].removeprefix("kit-v")
            if tag["name"].startswith("kit-v") and config.VERSION_RE.fullmatch(name):
                tags[name] = tag["commit"]["sha"]
    except (KitError, OSError, ValueError, KeyError, TypeError) as error:
        return {}, [f"kit lag lookup failed: {error}"]
    if not tags:
        return {}, []

    today = dt.datetime.now(dt.timezone.utc).date()
    dates, lags, errors = {}, {}, []
    for repo, pin in pins.items():
        try:
            following = next_release(pin, tags)
            sha = tags[following] if following else None
            if sha and sha not in dates:
                commit = api.request(f"{base}/commits/{sha}", missing_ok=True)
                dates[sha] = dt.date.fromisoformat(commit["commit"]["committer"]["date"][:10]) if commit else None
            lags[repo] = lag_info(pin, tags, dates.get(sha), today)
        except (KitError, OSError, ValueError, KeyError, TypeError) as error:
            errors.append(f"{repo}: kit lag lookup failed: {error}")
    return lags, errors


@dataclasses.dataclass
class Case:
    case: str
    status: str = "error"
    framework_ref: str = ""
    resolved: str = ""
    log_tail: str = ""
    duration: float = 0
    advisories: list[str] = dataclasses.field(default_factory=list)

    def log(self, output: str) -> None:
        self.log_tail = "\n".join((self.log_tail + "\n" + output).splitlines()[-60:])[-MAX_LOG:]


class CommandFailed(Exception):
    """A completed subprocess returned an unsuccessful status."""

    def __init__(self, code: int, output: str = ""):
        self.code = code
        self.output = output


def command(args: list[str], cwd: Path, env: dict, case: Case, *, capture=False, advisory=False) -> str:
    case.log("$ " + " ".join(args))
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        result = subprocess.run(args, cwd=cwd, env=env, stdout=stdout,
                                stderr=stderr if capture else subprocess.STDOUT)
        failure_output = []
        for stream in (stdout, stderr) if capture else (stdout,):
            size = stream.tell()
            if advisory:
                stream.seek(0)
                ids = set(case.advisories)
                while chunk := stream.readline(65536):
                    ids.update(ADVISORY.findall(chunk.decode(errors="replace")))
                    if len(ids) > 256:
                        raise KitError("scanner output contains too many advisory IDs")
                case.advisories = sorted(ids)
            if stream is stderr or not capture or result.returncode:
                stream.seek(max(0, size - 65536))
                tail = stream.read().decode(errors="replace")
                case.log(tail)
                if result.returncode:
                    failure_output.append(tail)
        if result.returncode:
            case.log(f"Command exited with status {result.returncode}.")
            raise CommandFailed(result.returncode, "\n".join(failure_output))
        if capture:
            stdout.seek(0)
            output = stdout.read(32 * 1024 * 1024 + 1)
            if len(output) > 32 * 1024 * 1024:
                raise KitError("command output exceeds the size limit")
            return output.decode()
    return ""


def package_env(root: Path) -> dict:
    home = root / "home"
    home.mkdir()
    new_env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR")
               if key in os.environ}
    return {**new_env, "HOME": str(home), "CARGO_HOME": str(home / ".cargo"),
            "RUSTUP_HOME": os.environ.get("RUSTUP_HOME", str(Path.home() / ".rustup")),
            "CARGO_TARGET_DIR": str(root / "target"), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
            "GOENV": "off", "GOWORK": "off", "GOBIN": str(root / "bin")}


def framework_head(url: str, root: Path, env: dict, case: Case) -> str:
    output = command(["git", "ls-remote", "--symref", url, "HEAD"], root, env, case, capture=True)
    sha = next((line.split()[0] for line in output.splitlines() if not line.startswith("ref:")), "")
    if not config.SHA_RE.fullmatch(sha):
        raise KitError("could not resolve framework HEAD")
    return sha


def framework_crates(url: str, sha: str, scratch: Path, env: dict, case: Case) -> dict[str, str]:
    """The publishable crates the framework workspace provides at this commit, with their versions."""
    scratch.mkdir(parents=True, exist_ok=True)
    command(["git", "init", "-q", str(scratch)], scratch, env, case)
    command(["git", "fetch", "-q", "--depth", "1", url, sha], scratch, env, case)
    packages, workspace_version = [], ""
    listing = command(["git", "ls-tree", "-r", "--name-only", "FETCH_HEAD"], scratch, env, case, capture=True)
    for path in listing.splitlines():
        if path != "Cargo.toml" and not path.endswith("/Cargo.toml"):
            continue
        text = command(["git", "show", f"FETCH_HEAD:{path}"], scratch, env, case, capture=True)
        try:
            manifest = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            continue
        if path == "Cargo.toml":
            workspace_version = str(manifest.get("workspace", {}).get("package", {}).get("version", ""))
        packages.append(manifest.get("package", {}))
    crates = {}
    for package in packages:
        name, version = package.get("name"), package.get("version", "")
        if isinstance(name, str) and package.get("publish", True) is not False:
            crates[name] = workspace_version if isinstance(version, dict) else str(version)
    if "laravel-rust" not in crates:
        raise KitError("the framework workspace at HEAD has no laravel-rust crate")
    return crates


def registry_crates(root: Path) -> set[str]:
    """Crates the package's lockfile takes from crates.io."""
    lock = root / "Cargo.lock"
    if not lock.is_file():
        return set()
    packages = tomllib.loads(lock.read_text()).get("package", [])
    return {p["name"] for p in packages if str(p.get("source", "")).startswith("registry+")}


def head_patch(names: set[str], sha: str) -> str:
    """Patch every framework crate together, so Cargo never mixes git and crates.io copies."""
    return "".join(f'[patch.crates-io.{json.dumps(name)}]\ngit = "{RUST_FRAMEWORK}"\nrev = "{sha}"\n\n'
                   for name in sorted(names))


def run_rust(root: Path, env: dict, case: Case, requirements: set[str], releases) -> None:
    if case.case == "head":
        case.framework_ref = framework_head(RUST_FRAMEWORK, root, env, case)
        provided = framework_crates(RUST_FRAMEWORK, case.framework_ref, Path(env["HOME"]).parent / "framework",
                                    env, case)
        head_version = provided["laravel-rust"]
        if RELEASE.fullmatch(head_version) and not all(requirement_matches(req, head_version)
                                                        for req in requirements):
            # Cargo ignores a patch outside the requirement. The package has not moved to this minor yet:
            # report that once per minor instead of building it against a release it cannot use.
            case.status, case.resolved = "behind-head", head_version
            case.log(f"The framework head is laravel-rust {head_version}; the package requires "
                     f"{', '.join(sorted(requirements))}. Not built at the head until it moves.")
            return
        patched = (provided.keys() & registry_crates(root)) | {"laravel-rust"}
        case.log("Patched to the framework head: " + ", ".join(sorted(patched)))
        cargo_home = Path(env["CARGO_HOME"])
        cargo_home.mkdir(exist_ok=True)
        cargo_config = cargo_home / "config.toml"
        # Nested Cargo invocations (e.g. trybuild) inherit CARGO_HOME, not CLI flags.
        cargo_config.write_text(head_patch(patched, case.framework_ref))
        try:
            check_rust_resolution(root, env, case, [], sorted(patched))
        finally:
            # Release cases share the Cargo cache, but must resolve from crates.io.
            cargo_config.unlink(missing_ok=True)
    else:
        matches = [release for release in releases()
                   if all(requirement_matches(req, release) for req in requirements)]
        if not matches:
            raise KitError("no published framework release matches the Cargo requirements")
        select = min if case.case == "lowest" else max
        case.framework_ref = select(matches, key=version_tuple)
        precise = ["--precise", case.framework_ref] if case.case == "lowest" else []
        check_rust_resolution(root, env, case, precise)


def check_rust_resolution(root: Path, env: dict, case: Case, precise: list[str],
                          updates: list[str] | None = None) -> None:
    cargo = ["cargo", "+stable"]
    # Resolve using stable before testing the minimum toolchain. The locked test then
    # catches minimum-toolchain incompatibilities without silently selecting other versions.
    # An update error is distinct from a successful resolution that ignored the patch.
    case.status = "fail"
    packages = [arg for name in (updates or ["laravel-rust"]) for arg in ("-p", name)]
    command([*cargo, "update", "--ignore-rust-version", *packages, *precise], root, env, case)
    metadata = command([*cargo, "metadata", "--locked", "--all-features", "--format-version", "1"],
                       root, env, case, capture=True)
    matches, case.resolved = cargo_resolution(json.loads(metadata), case.framework_ref, head=case.case == "head")
    if not matches:
        case.status = "unused-patch" if case.case == "head" else "fail"
        case.log(f"Expected {case.framework_ref}, resolved {case.resolved or 'nothing'}.")
        return
    if case.case == "lowest":
        minimum = oss_check.rust_version(root)
        if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", minimum):
            raise KitError("Cargo manifests have no valid rust-version")
        if minimum.count(".") == 1:
            minimum += ".0"
        cargo = ["cargo", f"+{minimum}"]
        case.status = "error"
        command(["rustup", "toolchain", "install", minimum, "--profile", "minimal", "--no-self-update"],
                root, env, case)
        case.status = "fail"
    command([*cargo, "test", "--workspace", "--all-features", "--locked"], root, env, case)
    case.status = "pass"


def go_minimum(root: Path, scratch: Path, env: dict, case: Case) -> tuple[str, dict]:
    minimum = oss_check.go_version(root)
    if not minimum:
        raise KitError("go.mod has no go directive")
    if minimum.count(".") == 1 and version_tuple(minimum) >= (1, 21):
        minimum += ".0"
    toolchain = command(["go", "env", "GOROOT"], scratch, {**env, "GOTOOLCHAIN": f"go{minimum}"},
                        case, capture=True).strip()
    if not Path(toolchain).is_absolute():
        raise KitError("Go did not return an absolute GOROOT")
    return str(Path(toolchain) / "bin/go"), {**env, "GOTOOLCHAIN": "local"}


def run_go(root: Path, scratch: Path, env: dict, case: Case, requirement: str, retry: go_proxy.Retry) -> None:
    def go_command(args, directory, environment, *, capture=False):
        while True:
            try:
                return command(args, directory, environment, case, capture=capture)
            except CommandFailed as error:
                if case.case == "head" or not retry.wait(error.output, log=case.log):
                    raise

    go = "go"
    if case.case != "head":
        env = {**env, "GOPROXY": go_proxy.PROXY}
    if case.case == "head":
        case.framework_ref = requested = framework_head(GO_FRAMEWORK, root, env, case)
    elif case.case == "latest":
        case.framework_ref = requested = go_latest()
    else:
        listed = go_command([go, "list", "-m", "-versions", "-json", GO_MODULE], scratch, env, capture=True)
        minimum = version_tuple(re.split(r"[-+]", requirement, maxsplit=1)[0])
        matches = [version for version in json.loads(listed).get("Versions", [])
                   if RELEASE.fullmatch(version) and version_tuple(version)[:2] == minimum[:2]
                   and version_tuple(version) >= minimum]
        if not matches:
            raise KitError("no published framework release matches the go.mod requirement")
        case.framework_ref = requested = min(matches, key=version_tuple)
        go, env = go_minimum(root, scratch, env, case)
    case.status = "fail"
    go_command([go, "get", f"{GO_MODULE}@{requested}"], root, env)
    result = go_command([go, "list", "-mod=readonly", "-m", "-json", GO_MODULE], root, env, capture=True)
    matches, case.resolved = go_resolution(json.loads(result), case.framework_ref, head=case.case == "head")
    if not matches:
        case.status = "unused-patch" if case.case == "head" else "fail"
        case.log(f"Expected {case.framework_ref}, resolved {case.resolved or 'nothing'}.")
        return
    go_command([go, "test", "./..."], root, {**env, "GOFLAGS": "-mod=readonly"})
    case.status = "pass"


def run_advisories(root: Path, scratch: Path, env: dict, case: Case, language: str) -> None:
    if language == "rust":
        if (KIT_ROOT / "kit/ci.py").is_file() and (root / "kit.toml").is_file():
            args = [sys.executable, str(KIT_ROOT / "bin/kit"), "--root", str(root), "ci", "deny"]
        else:
            # TODO: Once the pinned downloader also supports unadopted packages, use it here.
            if not shutil.which("cargo-deny"):
                raise KitError("cargo-deny is unavailable; install it or use the kit's pinned CI tools")
            args = ["cargo", "deny", "check", "advisories"]
    else:
        # govulncheck must be built with a toolchain at least as new as the
        # effective toolchain selected for the package's go.mod.
        info = command(["go", "env", "-json", "GOVERSION", "GOROOT"], root, env, case, capture=True)
        toolchain = json.loads(info)
        version, goroot = toolchain["GOVERSION"], Path(toolchain["GOROOT"])
        if not re.fullmatch(r"go\d+\.\d+(?:\.\d+)?", version) or not goroot.is_absolute():
            raise KitError("Go did not return a released toolchain and absolute GOROOT")
        install_env = {**env, "GOTOOLCHAIN": f"{version}+auto"}
        command(["go", "install", "golang.org/x/vuln/cmd/govulncheck@v1.10.0"],
                scratch, install_env, case)
        toolchain_path = os.pathsep.join((str(goroot / "bin"), env.get("PATH", os.defpath)))
        env = {**env, "GOTOOLCHAIN": "local", "PATH": toolchain_path}
        args = [str(Path(env["GOBIN"]) / "govulncheck"), "./..."]
    try:
        command(args, root, env, case, advisory=True)
    except CommandFailed:
        case.status = "fail" if case.advisories else "error"
    else:
        case.status = "fail" if case.advisories else "pass"


def run_package(source: str) -> tuple[dict, bool]:
    local = Path(source).is_dir()
    repo = f"{ORG}/{Path(source).resolve().name}" if local else source
    if not REPO.fullmatch(repo):
        raise KitError("expected bowerbird-si/<repo> or a local Git checkout with the repository's name")
    origin = str(Path(source).resolve()) if local else f"https://github.com/{repo}.git"
    with tempfile.TemporaryDirectory(prefix="kit-fleet-") as directory:
        scratch = Path(directory)
        env = package_env(scratch)
        base = scratch / "source"
        clone = Case("clone")
        try:
            command(["git", "clone", "--quiet", "--depth", "1", "--no-local", "--", origin, str(base)],
                    scratch, env, clone)
        except CommandFailed as error:
            raise KitError(f"could not clone {repo}:\n{clone.log_tail}") from error

        if (base / "kit.toml").is_file():
            with (base / "kit.toml").open("rb") as file:
                raw_pin = file.read(MAX_RESULT + 1)
            if len(raw_pin) > MAX_RESULT:
                raise KitError(f"{repo}: kit.toml exceeds the size limit")
            pin = package_pin(raw_pin)
            language = pin["language"]
        elif local and (base / "Cargo.toml").is_file():
            pin, language = None, "rust"
        elif local and (base / "go.mod").is_file():
            pin, language = None, "go"
        else:
            raise KitError(f"{repo}: could not determine the package language")

        releases = None

        def get_releases():
            nonlocal releases
            if releases is None:
                releases = rust_releases()
            return releases

        cases = []
        go_retry = go_proxy.Retry()
        for name in ("head", "latest", "lowest", "advisories"):
            case = Case(name)
            started = time.monotonic()
            root = scratch / name
            shutil.copytree(base, root, symlinks=True)
            try:
                if name == "advisories":
                    run_advisories(root, scratch, env, case, language)
                elif language == "rust":
                    requirements = rust_requirements(root)
                    if requirements:
                        run_rust(root, env, case, requirements, get_releases)
                    else:
                        case.status = "skipped"
                        case.log("No Laravel framework version requirement.")
                else:
                    requirement = go_requirement(root)
                    if requirement:
                        run_go(root, scratch, env, case, requirement, go_retry)
                    else:
                        case.status = "skipped"
                        case.log("No Laravel framework version requirement.")
            except CommandFailed:
                pass  # The current status identifies whether a check or its setup failed.
            except (KitError, OSError, ValueError, KeyError, TypeError) as error:
                case.status = "error"
                case.log(str(error))
            case.duration = round(time.monotonic() - started, 3)
            cases.append(dataclasses.asdict(case))
            # Rust cases build into the shared CARGO_TARGET_DIR, outside the checkout. Left in place, the build
            # output of a large package fills a hosted runner's disk before the last case.
            for path in (root, Path(env["CARGO_TARGET_DIR"])):
                shutil.rmtree(path, ignore_errors=True)
        result = {"schema": 2, "repo": repo, "language": language, "cases": cases,
                  "kit_pin": {key: pin[key] for key in ("kit_version", "kit_commit")} if pin else None}
        return validate_result(result), any(case["status"] == "error" for case in cases)


def strict_json(raw: bytes):
    def unique_keys(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"duplicate JSON key {key[:160]!r}")
            obj[key] = value
        return obj

    return json.loads(raw, object_pairs_hook=unique_keys)


def read_json(path: Path, limit: int = MAX_RESULT):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("expected a regular file")
    with path.open("rb") as file:
        raw = file.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("file exceeds the size limit")
    return strict_json(raw)


def exact_fields(value, fields: set[str]) -> bool:
    return type(value) is dict and value.keys() == fields


def valid_string(value, pattern: re.Pattern) -> bool:
    return type(value) is str and bool(pattern.fullmatch(value))


def validate_result(result) -> dict:
    if (not exact_fields(result, {"schema", "repo", "language", "cases", "kit_pin"})
            or type(result["schema"]) is not int or result["schema"] != 2
            or not valid_string(result["repo"], REPO)
            or result["language"] not in ("rust", "go")
            or type(result["cases"]) is not list or len(result["cases"]) != len(CASES)):
        raise ValueError("invalid result header or case count")
    seen = set()
    for case in result["cases"]:
        if (not exact_fields(case, {"case", "status", "framework_ref", "resolved", "log_tail", "duration",
                                    "advisories"})
                or type(case["case"]) is not str or case["case"] not in CASES or case["case"] in seen
                or type(case["status"]) is not str or case["status"] not in STATUSES
                or type(case["framework_ref"]) is not str or len(case["framework_ref"]) > 160
                or type(case["resolved"]) is not str or type(case["log_tail"]) is not str
                or type(case["duration"]) not in (int, float)
                or not 0 <= case["duration"] <= 86400 or not math.isfinite(case["duration"])
                or type(case["advisories"]) is not list or len(case["advisories"]) > 256
                or not all(valid_string(item, ADVISORY) for item in case["advisories"])):
            raise ValueError("invalid result case")
        name, status, ref = case["case"], case["status"], case["framework_ref"]
        seen.add(name)
        pattern = (config.SHA_RE if name == "head" else
                   MODULE_VERSION if result["language"] == "go" else RELEASE)
        if ((ref and (name == "advisories" or not pattern.fullmatch(ref)))
                or (not ref and name != "advisories" and status in {"pass", "fail", "unused-patch", "behind-head"})
                or (case["advisories"] and name != "advisories")
                or (status in {"unused-patch", "behind-head"} and name != "head")
                or (status == "behind-head" and not RELEASE.fullmatch(case["resolved"]))):
            raise ValueError("invalid framework ref or advisories for case")
        case["resolved"] = case["resolved"][:256]
        case["log_tail"] = case["log_tail"][-MAX_LOG:]
    pin = result["kit_pin"]
    if pin is not None and (not exact_fields(pin, {"kit_version", "kit_commit"})
                            or not valid_string(pin["kit_version"], RELEASE)
                            or not valid_string(pin["kit_commit"], config.SHA_RE)):
        raise ValueError("invalid result kit pin")
    return result


def read_matrix(path: Path) -> dict[str, dict]:
    matrix = read_json(path, 1024 * 1024)
    if type(matrix) is not list or len(matrix) > MAX_RESULTS:
        raise ValueError("invalid discovery matrix")
    rows = {}
    for row in matrix:
        if (not exact_fields(row, {"repo", "language", "kit_commit", "kit_version"})
                or not valid_string(row["repo"], REPO) or row["repo"] in rows
                or row["language"] not in ("rust", "go")
                or not valid_string(row["kit_commit"], config.SHA_RE)
                or not valid_string(row["kit_version"], RELEASE)):
            raise ValueError("invalid discovery matrix row")
        rows[row["repo"]] = row
    return rows


def load_results(root: Path, expected: dict[str, dict] | None = None) -> tuple[list[dict], list[str]]:
    if expected is not None:
        candidates = [root / f"fleet-{repo.split('/')[1]}" / "result.json" for repo in expected]
    else:
        candidates = []
        for directory, children, files in os.walk(root, followlinks=False):
            children[:] = sorted(child for child in children if not (Path(directory) / child).is_symlink())
            if "result.json" in files:
                candidates.append(Path(directory) / "result.json")
            if len(candidates) > MAX_RESULTS:
                raise KitError("too many fleet results")
    results, errors, seen = [], [], set()
    for path in candidates:
        try:
            if path.parent.is_symlink() or root.is_symlink():
                raise ValueError("result directory is a symbolic link")
            result = validate_result(read_json(path))
            repo = result["repo"]
            if repo.casefold() in seen:
                raise ValueError("duplicate repository result")
            if expected is not None and (repo not in expected
                    or path.parent.name != f"fleet-{repo.split('/')[1]}"
                    or expected[repo]["language"] != result["language"]):
                raise ValueError("result does not match the discovered package")
        except (OSError, ValueError, RecursionError) as error:
            errors.append(f"{path.parent.name!r}: {error}")
            continue
        seen.add(repo.casefold())
        results.append(result)
        checks = [case["case"] for case in result["cases"] if case["status"] == "error"]
        if checks:
            errors.append(f"{repo}: incomplete checks ({', '.join(checks)})")
    return results, errors


def group_problems(results: list[dict], lags: dict | None = None) -> dict[str, dict]:
    problems = {}

    def add(key: str, title: str, repo: str, detail: str = "") -> None:
        problem = problems.setdefault(key, {"title": title, "packages": {}})
        problem["packages"][repo] = detail

    for result in results:
        repo, language = result["repo"], result["language"]
        for case in result["cases"]:
            name, status, ref = case["case"], case["status"], case["framework_ref"]
            if status == "behind-head":
                minor = ".".join(case["resolved"].split(".")[:2])
                add(f"framework-minor:{language}:{minor}",
                    f"{language.title()} framework head is {minor}; packages still require an older minor", repo)
            elif status == "unused-patch":
                add(f"unused-patch:{repo}", f"Framework head was not selected in {repo}", repo,
                    f"Expected head `{ref}`.")
            elif status == "fail":
                if name in {"head", "latest"}:
                    add(f"framework-{name}:{language}:{ref}",
                        f"{language.title()} framework {name} {ref} fails package checks", repo)
                elif name == "lowest":
                    add(f"framework-lowest:{repo}", f"Lowest framework release fails in {repo}", repo,
                        f"Framework release `{ref}`.")
                elif name == "advisories":
                    for identifier in case["advisories"]:
                        add(f"advisory:{identifier}", f"Dependency advisory {identifier}", repo)

    for repo, lag in (lags or {}).items():
        if lag_problem(lag):
            days = lag["days_behind"]
            detail = f"pinned `{lag['pinned']}`, latest `{lag['latest']}`"
            detail += ", a newer minor" if lag["minor_behind"] else ""
            detail += f", {days} days behind" if days is not None else ""
            add(KIT_LAG, "Kit upgrades overdue", repo, detail)
    return problems


def issue_body(key: str, problem: dict) -> str:
    body = detailed_issue_body(key, problem)
    if len(body) <= 65536:
        return body
    # Keep one issue and its original marker even when the linked checklist no longer fits.
    packages = sorted(problem["packages"])
    lines = [body.splitlines()[0], "", f"Affected packages ({len(packages)})", ""]
    lines.extend(f"- {repo.split('/')[1]}" for repo in packages)
    compact = "\n".join(lines) + "\n"
    if len(compact) <= 65536:
        return compact
    return (f"{lines[0]}\n\n{len(packages)} packages affected. "
            "See the central daily run for the full list.\n")


def detailed_issue_body(key: str, problem: dict) -> str:
    if key.startswith("framework-minor:"):
        _, language, minor = key.split(":")
        lines = [f"<!-- fleet-key: {key} -->", "",
                 f"The {language.title()} framework head is {minor}. These packages still require an older minor, "
                 "so the daily run does not build them at the head. Move each one with `scripts/kit outdated` and a "
                 "minor release. The daily run drops a package from this list once it has moved, and closes the "
                 "issue when the list is empty.", ""]
        lines += [f"- [ ] [{repo}](https://github.com/{repo})" for repo in sorted(problem["packages"])]
        return "\n".join(lines) + "\n"
    if key == KIT_LAG:
        lines = [f"<!-- fleet-key: {key} -->", "",
                 f"These packages pin a kit behind a newer minor, or behind any release for more than {LAG_DAYS} days. "
                 "Run `scripts/kit upgrade` in each. The daily fleet run updates this list and closes the issue "
                 "when it is empty.", ""]
        for repo, detail in sorted(problem["packages"].items()):
            lines.append(f"- [ ] [{repo}](https://github.com/{repo}): {detail}")
        return "\n".join(lines) + "\n"
    lines = [f"<!-- fleet-key: {key} -->", "", "Affected packages", ""]
    for repo, detail in sorted(problem["packages"].items()):
        lines.append(f"- [{repo}](https://github.com/{repo})" + (f" — {detail}" if detail else ""))
    return "\n".join(lines) + "\n"


def is_lag_key(key: str) -> bool:
    return key == KIT_LAG or key.startswith(KIT_LAG + ":")


def issue_plan(problems: dict, existing: list[dict], *, complete: bool, lags_complete: bool = False) -> list[dict]:
    """Package results settle package issues only when complete; kit lag needs only the pins and tags."""
    by_key = {}
    for issue in existing:
        if "pull_request" not in issue and (marker := MARKER.search(issue["body"] or "")):
            by_key.setdefault(marker[1], issue)

    def settled(key: str) -> bool:
        return lags_complete if is_lag_key(key) else complete

    plan = []
    for key, problem in sorted(problems.items()):
        body = issue_body(key, problem)
        issue = by_key.get(key)
        if issue is None:
            plan.append({"action": "create", "key": key, "title": problem["title"], "body": body})
        elif settled(key) and issue["body"] != body:
            plan.append({"action": "update", "key": key, "number": issue["number"], "body": body})
    for key in sorted(by_key.keys() - problems.keys()):
        if settled(key):
            plan.append({"action": "close", "key": key, "number": by_key[key]["number"]})
    return plan


def sync_issues(api: GitHub, problems: dict, *, complete: bool, lags_complete: bool = False) -> list[dict]:
    existing = list(api.pages(f"{ISSUES}?labels=fleet&state=open"))
    plan = issue_plan(problems, existing, complete=complete, lags_complete=lags_complete)
    if any(item["action"] == "create" for item in plan):
        label = f"/repos/{KIT_REPO}/labels"
        if api.request(f"{label}/fleet", missing_ok=True) is None:
            api.request(label, method="POST", data={"name": "fleet", "color": "5754a8",
                                                   "description": "Central daily package checks"})
    for item in plan:
        action = item["action"]
        if action == "create":
            api.request(ISSUES, method="POST", data={"title": item["title"], "body": item["body"],
                                                   "labels": ["fleet"]})
        elif action == "update":
            api.request(f"{ISSUES}/{item['number']}", method="PATCH", data={"body": item["body"]})
        else:
            issue = f"{ISSUES}/{item['number']}"
            api.request(f"{issue}/comments", method="POST",
                        data={"body": "The latest complete fleet run did not reproduce this problem."})
            api.request(issue, method="PATCH", data={"state": "closed"})
    return plan


def report(args) -> int:
    expected = read_matrix(args.matrix) if args.matrix else None
    results, errors = load_results(args.results_dir, expected)
    token = os.environ.get("GITHUB_TOKEN", "")
    api = GitHub(token)
    # The central run uses the discovery job's pins, never pins from package artifacts.
    pins = expected if expected is not None else {
        result["repo"]: result["kit_pin"] for result in results if result["kit_pin"] is not None
    }
    lags, lag_errors = kit_lags(api, pins)
    errors.extend(lag_errors)
    for error in errors:
        print(f"fleet: {error}", file=sys.stderr)
    problems = group_problems(results, lags)
    if args.apply:
        for key, problem in sorted(problems.items()):
            for repo in sorted(problem["packages"]):
                print(f"{key}: {repo}")
        if results or problems:
            if not token:
                raise KitError("fleet report --apply needs GITHUB_TOKEN")
            for item in sync_issues(api, problems, complete=not errors, lags_complete=not lag_errors):
                print(f"{item['action']} {item['key']}")
    else:
        for key, problem in sorted(problems.items()):
            print(f"Create or update {key}: {', '.join(sorted(problem['packages']))}")
        if results:
            print(f"Checked {len(results)} package(s), found {len(problems)} problem(s).")
            if errors:
                print("Incomplete results would leave existing issues open and unchanged.")
            else:
                print("A complete run would close previously reported issues absent from these results.")
    return int(bool(errors))


def main(args) -> int:
    try:
        if args.action == "discover":
            rows = discover(GitHub(os.environ.get("GITHUB_TOKEN", "")), args.packages)
            if args.manifest:
                args.manifest.write_text(json.dumps(rows, separators=(",", ":")))
                rows = batches(rows)
            print(json.dumps(rows, separators=(",", ":")))
            return 0
        if args.action == "run":
            result, failed = run_package(args.repo)
            args.out.write_text(json.dumps(result, indent=2) + "\n")
            return int(failed)
        return report(args)
    except (OSError, ValueError, RecursionError) as error:
        raise KitError(str(error)) from error
