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
from .util import KIT_REPO, KIT_ROOT, KitError

ORG = "bowerbird-si"
RUST_FRAMEWORK = "https://github.com/laravel/rust-framework"
GO_FRAMEWORK = "https://github.com/laravel/go-framework"
GO_MODULE = "go.laravel.com"
CRATE_VERSIONS = "https://crates.io/api/v1/crates/laravel-rust/versions"
ISSUES = f"/repos/{KIT_REPO}/issues"
REPO = re.compile(r"bowerbird-si/[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}\Z")
RELEASE = re.compile(r"v?\d{1,9}\.\d{1,9}\.\d{1,9}\Z", re.ASCII)
MODULE_VERSION = re.compile(r"v\d{1,9}\.\d{1,9}\.\d{1,9}(?:-[a-zA-Z0-9.-]{1,120})?(?:\+incompatible)?\Z", re.ASCII)
ADVISORY = re.compile(r"\b(?:RUSTSEC|GO)-\d{4}-\d{4,10}\b", re.ASCII)
MARKER = re.compile(r"^<!-- fleet-key: ([a-zA-Z0-9:/_.+-]{1,200}) -->$", re.M)
CASES = {"head", "latest", "lowest", "advisories"}
STATUSES = {"pass", "fail", "unused-patch", "error", "skipped"}
MAX_RESULT = 256 * 1024
MAX_LOG = 4000
MAX_RESULTS = 256  # GitHub's matrix job limit.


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


class GitHub:
    def __init__(self, token: str = ""):
        self.token = token

    def request(self, path: str, *, method: str = "GET", data=None, missing_ok=False):
        try:
            return request_json(f"https://api.github.com{path}", method=method, data=data, token=self.token)
        except urllib.error.HTTPError as error:
            if error.code == 404 and missing_ok:
                return None
            raise KitError(f"GitHub {method} {path}: HTTP {error.code}") from error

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
        branch = urllib.parse.urlencode({"ref": repo["default_branch"]})
        file = api.request(f"/repos/{name}/contents/kit.toml?{branch}", missing_ok=True)
        if file is not None:
            if file.get("encoding") != "base64" or file.get("size", MAX_RESULT) >= MAX_RESULT:
                raise KitError(f"{name}: unsupported kit.toml")
            matrix.append({"repo": name, **package_pin(base64.b64decode(file["content"]))})
    if len(matrix) > MAX_RESULTS:
        raise KitError("package count exceeds the GitHub Actions matrix limit")
    return sorted(matrix, key=lambda row: row["repo"])


def version_tuple(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.removeprefix("v").split(".")))


def requirement_matches(requirement: str, release: str) -> bool:
    """Match a stable release against Cargo's comma-separated version comparators."""
    actual = version_tuple(release)
    for part in requirement.split(","):
        match = re.fullmatch(r"\s*(\^|~|>=|<=|>|<|=)?\s*(\d+(?:\.\d+){0,2})?(?:\.?([*xX]))?\s*", part)
        if not match or not (match[2] or match[3]):
            raise KitError(f"unsupported Cargo requirement: {requirement}")
        operator = match[1] or "^"
        prefix = version_tuple(match[2]) if match[2] else ()
        if match[3] or operator == "=":
            if actual[:len(prefix)] != prefix:
                return False
            continue
        lower = prefix + (0,) * (3 - len(prefix))
        if operator in {">", ">=", "<", "<="}:
            compared = actual[:len(prefix)]
            if not {">": compared > prefix, ">=": compared >= prefix,
                    "<": compared < prefix, "<=": compared <= prefix}[operator]:
                return False
            continue
        if operator == "~":
            index = min(len(prefix) - 1, 1)
        else:
            index = next((i for i, number in enumerate(prefix) if number), len(prefix) - 1)
        upper = lower[:index] + (lower[index] + 1,)
        if actual < lower or actual[:len(upper)] >= upper:
            return False
    return True


def rust_requirements(root: Path) -> set[str]:
    top, members = oss_check.cargo_manifests(root)
    workspace = top.get("workspace", {}).get("dependencies", {})
    requirements = set()
    for _, manifest in members:
        for scope in [manifest, *manifest.get("target", {}).values()]:
            for section in ("dependencies", "dev-dependencies", "build-dependencies"):
                for name, spec in scope.get(section, {}).items():
                    if isinstance(spec, dict) and spec.get("workspace"):
                        spec = workspace[name]
                    if isinstance(spec, str):
                        spec = {"version": spec}
                    if spec.get("package", name) == "laravel-rust" and "version" in spec:
                        requirements.add(spec["version"])
    return requirements


def rust_releases() -> list[str]:
    return [entry["num"] for entry in request_json(CRATE_VERSIONS)["versions"]
            if not entry["yanked"] and RELEASE.fullmatch(entry["num"])]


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


def lag_info(pin: dict, tags: dict[str, str], pinned_at: dt.date | None, today: dt.date) -> dict | None:
    if not tags:
        return None
    latest = max(tags, key=version_tuple)
    current = pin["kit_version"]
    behind = sum(version_tuple(tag) > version_tuple(current) for tag in tags)
    matches = pin["kit_commit"] == tags[latest]
    days = max(0, (today - pinned_at).days) if pinned_at else None
    if matches or version_tuple(current) > version_tuple(latest):
        behind, days = 0, 0
    return {"latest": latest, "latest_commit": tags[latest], "releases_behind": behind,
            "days_behind": days, "matches_latest_commit": matches}


def lag_problem(lag: dict | None) -> bool:
    return lag is not None and (lag["releases_behind"] > 3 or (lag["days_behind"] or 0) > 90)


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
        sha = pin["kit_commit"]
        try:
            if sha not in dates:
                commit = api.request(f"{base}/commits/{sha}", missing_ok=True)
                dates[sha] = dt.date.fromisoformat(commit["commit"]["committer"]["date"][:10]) if commit else None
            lags[repo] = lag_info(pin, tags, dates[sha], today)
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


def run_rust(root: Path, env: dict, case: Case, requirements: set[str], releases) -> None:
    if case.case == "head":
        case.framework_ref = framework_head(RUST_FRAMEWORK, root, env, case)
        cargo_home = Path(env["CARGO_HOME"])
        cargo_home.mkdir(exist_ok=True)
        cargo_config = cargo_home / "config.toml"
        # Nested Cargo invocations (e.g. trybuild) inherit CARGO_HOME, not CLI flags.
        cargo_config.write_text(f'[patch.crates-io.laravel-rust]\ngit = "{RUST_FRAMEWORK}"\n'
                                f'rev = "{case.framework_ref}"\n')
        try:
            check_rust_resolution(root, env, case, [])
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


def check_rust_resolution(root: Path, env: dict, case: Case, precise: list[str]) -> None:
    cargo = ["cargo", "+stable"]
    # Resolve using stable before testing the minimum toolchain. The locked test then
    # catches minimum-toolchain incompatibilities without silently selecting other versions.
    # An update error is distinct from a successful resolution that ignored the patch.
    case.status = "fail"
    command([*cargo, "update", "--ignore-rust-version", "-p", "laravel-rust", *precise], root, env, case)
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


def go_requirement(root: Path) -> str:
    contents = (root / "go.mod").read_text()
    contents = re.sub(r"(?m)//.*$", "", contents)
    blocks = re.findall(r"(?ms)^\s*require\s*\((.*?)\)", contents)
    single = re.findall(r"(?m)^\s*require[ \t]+([^\n(]+)$", contents)
    for block in [*blocks, *single]:
        match = re.search(r"(?m)^\s*go\.laravel\.com[ \t]+(\S+)", block)
        if match and MODULE_VERSION.fullmatch(match[1]):
            return match[1]
    return ""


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
        version = go_command([go, "list", "-m", "-json", f"{GO_MODULE}@latest"], scratch, env, capture=True)
        case.framework_ref = requested = json.loads(version)["Version"]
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


def read_json(path: Path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("expected a regular file")
    with path.open("rb") as file:
        raw = file.read(MAX_RESULT + 1)
    if len(raw) > MAX_RESULT:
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
                or (not ref and name != "advisories" and status in {"pass", "fail", "unused-patch"})
                or (case["advisories"] and name != "advisories")
                or (status == "unused-patch" and name != "head")):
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
    matrix = read_json(path)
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
            if status == "unused-patch":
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
            detail = f"{lag['releases_behind']} releases behind kit `{lag['latest']}`."
            if days is not None:
                detail += f" The pinned commit is {days} days old."
            add(f"kit-lag:{repo}", f"Kit upgrade overdue in {repo}", repo, detail)
    return problems


def issue_body(key: str, problem: dict) -> str:
    lines = [f"<!-- fleet-key: {key} -->", "", "Affected packages", ""]
    for repo, detail in sorted(problem["packages"].items()):
        lines.append(f"- [{repo}](https://github.com/{repo})" + (f" — {detail}" if detail else ""))
    return "\n".join(lines) + "\n"


def issue_plan(problems: dict, existing: list[dict], *, complete: bool) -> list[dict]:
    by_key = {}
    for issue in existing:
        if "pull_request" not in issue and (marker := MARKER.search(issue["body"] or "")):
            by_key.setdefault(marker[1], issue)
    plan = []
    for key, problem in sorted(problems.items()):
        body = issue_body(key, problem)
        issue = by_key.get(key)
        if issue is None:
            plan.append({"action": "create", "key": key, "title": problem["title"], "body": body})
        elif complete and issue["body"] != body:
            plan.append({"action": "update", "key": key, "number": issue["number"], "body": body})
    if complete:
        for key in sorted(by_key.keys() - problems.keys()):
            plan.append({"action": "close", "key": key, "number": by_key[key]["number"]})
    return plan


def sync_issues(api: GitHub, problems: dict, *, complete: bool) -> list[dict]:
    existing = list(api.pages(f"{ISSUES}?labels=fleet&state=open"))
    plan = issue_plan(problems, existing, complete=complete)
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
        if results or problems:
            if not token:
                raise KitError("fleet report --apply needs GITHUB_TOKEN")
            for item in sync_issues(api, problems, complete=not errors):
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
            print(json.dumps(discover(GitHub(os.environ.get("GITHUB_TOKEN", "")), args.packages),
                             separators=(",", ":")))
            return 0
        if args.action == "run":
            result, failed = run_package(args.repo)
            args.out.write_text(json.dumps(result, indent=2) + "\n")
            return int(failed)
        return report(args)
    except (OSError, ValueError, RecursionError) as error:
        raise KitError(str(error)) from error
