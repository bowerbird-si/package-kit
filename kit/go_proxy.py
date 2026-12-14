"""Check public Go module versions and retry exact-version misses."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from .util import KitError, run

PROXY = "https://proxy.golang.org"
SUMDB = "https://sum.golang.org"
MODULE = r"(?P<module>[a-zA-Z0-9.!_~/-]+)"
VERSION = r"(?P<version>v[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?(?:\+incompatible)?)"
MISSING = r": (?:404|410)\b"
PROXY_MISS = re.compile(rf"{re.escape(PROXY)}/{MODULE}/@v/{VERSION}\.(?:info|mod|zip){MISSING}")
SUM_MISS = re.compile(
    rf"(?:{re.escape(SUMDB)}|{re.escape(PROXY)}/sumdb/sum\.golang\.org)/lookup/{MODULE}@{VERSION}{MISSING}"
)


class Retry:
    """Share one propagation wait budget across the commands in a check."""

    def __init__(self):
        self.deadline = None
        self.delay = 15
        self.indexed = set()

    def wait(self, output, log=print):
        miss = PROXY_MISS.search(output) or SUM_MISS.search(output)
        if not miss:
            return False
        if self.deadline is None:
            self.deadline = time.monotonic() + 30 * 60
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            return False

        coordinate = f"{miss['module']}@{miss['version']}"
        status = "checksum entry available"
        if coordinate not in self.indexed:
            try:
                with urllib.request.urlopen(f"{SUMDB}/lookup/{coordinate}", timeout=min(10, remaining)) as reply:
                    if reply.status == 200:
                        self.indexed.add(coordinate)
                    else:
                        status = f"checksum lookup returned HTTP {reply.status}"
            except urllib.error.HTTPError as error:
                status = ("waiting for checksum entry" if error.code in (404, 410)
                          else f"checksum lookup returned HTTP {error.code}")
                error.close()
            except OSError:
                status = "checksum lookup unavailable"
        delay = min(self.delay, self.deadline - time.monotonic())
        if delay <= 0:
            return False
        log(f"Go could not fetch {coordinate} ({status}). Retrying in {delay:.0f}s.")
        time.sleep(delay)
        self.delay = min(self.delay * 2, 120)
        return True

    def run(self, command):
        while True:
            result = command()
            if result.returncode == 0 or not self.wait(result.stdout + "\n" + result.stderr):
                return result


BASE_LOOKUP_SECONDS = 110
BASE_HTTP_ERROR = re.compile(r"https://(?:proxy|sum)\.golang\.org/\S+: (404|410)\b")
BASE_INVALID = re.compile(r"\b(?:malformed|invalid|zip)\b|not found:.*unknown revision", re.IGNORECASE | re.DOTALL)


def _base_refused(detail: str) -> bool:
    if "checksum mismatch" in detail.lower():
        return True
    status = BASE_HTTP_ERROR.search(detail)
    return bool(status and (status[1] == "410" or BASE_INVALID.search(detail[status.end():])))


def base_refusal(module: str, version: str, deadline: float) -> str | None:
    """Download a historical base. Return the Go error only for a permanent refusal."""
    coordinate = f"{module}@{version}"
    env = {"GOENV": "off", "GOFLAGS": "", "GOWORK": "off", "GOPROXY": PROXY,
           "GONOPROXY": "none", "GONOSUMDB": "none", "GOSUMDB": "sum.golang.org"}
    detail = "base lookup deadline expired"
    with tempfile.TemporaryDirectory() as temp:
        for attempt in range(3):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                result = run(["go", "mod", "download", "-json", "--", coordinate], Path(temp),
                             env=env, capture=True, check=False, timeout=min(30, remaining))
            except subprocess.TimeoutExpired as error:
                detail = str(error)
            else:
                if result.returncode == 0:
                    return None
                try:
                    record = json.loads(result.stdout)
                except ValueError:
                    record = {}
                detail = (record.get("Error") if isinstance(record, dict) else None) or (
                    result.stderr.strip() or result.stdout.strip() or f"Go exited with status {result.returncode}")
                if _base_refused(detail):
                    return detail
            if attempt < 2:
                time.sleep(max(0, min(2 ** (attempt + 1), deadline - time.monotonic())))
    raise KitError(f"Go proxy could not fetch base {coordinate}: {detail}")


def _fetch_version(url, retry, error_message):
    while True:
        try:
            with urllib.request.urlopen(url, timeout=30) as reply:
                data = reply.read(65537)
            if len(data) > 65536:
                raise KitError(f"{error_message}: response exceeds the size limit")
            return data
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            if status in (404, 410) and retry.wait(f"{url}: {status}"):
                continue
            raise KitError(f"{error_message}: HTTP {status}") from error


GO_DIRECTIVE = re.compile(r"(?m)^(?:go|toolchain)[ \t]+(?:go)?(\d+)\.(\d+)(?:\.(\d+))?[ \t]*(?://.*)?$")


def _tagged_go(root, commit, directory, go_env):
    """A Go binary at least as new as every go.mod at the tagged commit asks for.

    The dispatch commit's toolchain can be older than a tagged module needs. Go resolves the newer
    toolchain from the public proxy, as `kit ci minimum` does; the binary then runs with GOTOOLCHAIN=local.
    """
    active = run(["go", "env", "GOVERSION"], directory, env=go_env, inherit_env=False, capture=True).stdout.strip()
    match = re.fullmatch(r"go(\d+)\.(\d+)(?:\.(\d+))?", active)
    if not match:
        raise KitError(f"expected a stable Go toolchain, got {active!r}")
    best = current = tuple(int(part or 0) for part in match.groups())
    files = run(["git", "ls-tree", "-r", "--name-only", commit], root, capture=True).stdout.split("\n")
    for name in files:
        if name == "go.mod" or name.endswith("/go.mod"):
            text = run(["git", "show", f"{commit}:{name}"], root, capture=True).stdout
            for found in GO_DIRECTIVE.finditer(text):
                best = max(best, tuple(int(part or 0) for part in found.groups()))
    if best == current:
        return "go"
    version = "go{}.{}.{}".format(*best)
    resolve = dict(go_env, GOTOOLCHAIN=version, GOPROXY="https://proxy.golang.org", GOSUMDB="sum.golang.org")
    goroot = run(["go", "env", "GOROOT"], directory, env=resolve, inherit_env=False, capture=True).stdout.strip()
    binary = Path(goroot) / "bin" / "go"
    if not binary.is_file():
        raise KitError(f"could not install Go {version} to hash the tagged module")
    print(f"Hashing the tagged module with {version} (the dispatch commit has {active})", flush=True)
    return str(binary)


@contextmanager
def _local_source(root, ref, commit, env):
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        local_repo = directory / "source.git"
        git_env = dict(env, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file")
        run(["git", "init", "--bare", str(local_repo)], directory, env=git_env, inherit_env=False, capture=True)
        run(["git", "fetch", "--no-tags", "--update-shallow", root.resolve().as_uri(), f"{commit}:{ref}"], local_repo,
            env=git_env, inherit_env=False, capture=True)
        go_env = dict(git_env, HOME=temp, GOMODCACHE=str(directory / "modules"), GOENV="off",
                      GOFLAGS="", GOWORK="off", GOTOOLCHAIN="local", GOPROXY="direct", GOSUMDB="off",
                      GOTELEMETRY="off", GIT_CONFIG_COUNT="1",
                      GIT_CONFIG_KEY_0=f"url.{local_repo.as_uri()}.insteadOf")
        yield directory, go_env


def _module_sum(go, directory, go_env, repo_url, commit, coordinate):
    # Let Go build and hash the module ZIP. It handles submodule boundaries,
    # major-version directories and the inherited root LICENSE as the proxy does.
    result = run([go, "mod", "download", "-json", coordinate], directory,
                 env=dict(go_env, GIT_CONFIG_VALUE_0=repo_url), inherit_env=False, capture=True, check=False)
    if result.returncode:
        try:
            detail = json.loads(result.stdout).get("Error")
        except ValueError:
            detail = None
        raise KitError(f"could not build the Go module ZIP for {coordinate} from {commit}: "
                       f"{detail or result.stderr.strip() or result.stdout.strip()}")
    checksum = json.loads(result.stdout).get("Sum", "")
    if not re.fullmatch(r"h1:[A-Za-z0-9+/]{43}=", checksum):
        raise KitError(f"Go did not return a module ZIP checksum for {coordinate} from {commit}")
    return checksum


def _tagged_module_sum(root, repo_url, ref, commit, coordinate, env):
    with _local_source(root, ref, commit, env) as (directory, go_env):
        go = _tagged_go(root, commit, directory, go_env)
        return _module_sum(go, directory, go_env, repo_url, commit, coordinate)


def check_module_zips(root: Path, commit: str, modules: list[tuple[str, str]]) -> None:
    errors = []
    env = {"PATH": os.environ.get("PATH", os.defpath)}
    with _local_source(root, "refs/heads/kit-modzip", commit, env) as (directory, go_env):
        for repo_url, module in modules:
            try:
                _module_sum("go", directory, go_env, repo_url, commit, f"{module}@{commit}")
            except KitError as error:
                errors.append(str(error))
    if errors:
        raise KitError("\n".join(errors))


def require_version(module, version, retry, *, root, repo, tag, commit, env):
    # Go's proxy protocol escapes uppercase letters in module paths with a leading '!'.
    escaped = re.sub(r"[A-Z]", lambda match: "!" + match[0].lower(), module)
    coordinate = f"{module}@{version}"
    url = f"{PROXY}/{escaped}/@v/{version}.info"
    error = f"Go proxy did not resolve {coordinate}"
    info = json.loads(_fetch_version(url, retry, error))
    if not isinstance(info, dict) or info.get("Version") != version:
        raise KitError(error)

    repo_url, ref = f"https://github.com/{repo}", f"refs/tags/{tag}"
    expected = {"VCS": "git", "URL": repo_url, "Ref": ref, "Hash": commit}
    origin = info.get("Origin")
    if origin is not None:
        if not isinstance(origin, dict) or any(
                key in origin and origin[key] != value for key, value in expected.items()):
            raise KitError(f"Go proxy origin for {coordinate} does not match {ref} at {commit}")
        if expected.keys() <= origin.keys():
            return

    # Older proxy entries may omit origin fields. Require the module ZIP sum
    # (the version line without /go.mod) recorded by the public checksum database.
    record = _fetch_version(f"{SUMDB}/lookup/{escaped}@{version}", retry,
                            f"could not read Go checksum database record for {coordinate}")
    prefix = f"{module} {version} ".encode()
    sums = [line.removeprefix(prefix) for line in record.splitlines() if line.startswith(prefix)]
    checksum = _tagged_module_sum(root, repo_url, ref, commit, coordinate, env)
    if sums != [checksum.encode()]:
        raise KitError(f"Go checksum database ZIP sum for {coordinate} does not match {commit}")
