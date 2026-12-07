"""Shared helpers: paths, running commands, output."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

KIT_ROOT = Path(__file__).resolve().parent.parent
KIT_REPO = "bowerbird-si/package-kit"
KIT_URL = f"https://github.com/{KIT_REPO}"
SHA_LEN = 40


def github_main_url(repo: str, path: str, *, directory: bool = False) -> str:
    view = "tree" if directory else "blob"
    return f"https://github.com/{repo}/{view}/main/{quote(path, safe='/')}"


class KitError(Exception):
    """A problem the user must fix; printed without a traceback."""


def kit_version() -> str:
    return (KIT_ROOT / "VERSION").read_text().strip()


def git(args: list[str], cwd: Path, check: bool = True, *, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
    if check and result.returncode != 0:
        raise KitError(f"git {' '.join(args)} failed in {cwd}:\n{result.stderr.strip()}")
    return result.stdout.strip()


def kit_commit(*, env: dict[str, str] | None = None) -> str:
    """The commit of the running kit, or "" when it isn't a clean git checkout."""
    try:
        sha = git(["rev-parse", "HEAD"], KIT_ROOT, env=env)
    except (KitError, FileNotFoundError):
        return ""
    return sha


def kit_dirty() -> bool:
    try:
        return bool(git(["status", "--porcelain", "--untracked-files=no"], KIT_ROOT))
    except (KitError, FileNotFoundError):
        return True


READ_TOKEN_ENV = "KIT_GITHUB_READ_TOKEN"
_read_token = ""


def claim_read_token() -> str:
    """Move the read-only GitHub token out of the environment, so no child process inherits it."""
    global _read_token
    _read_token = os.environ.pop(READ_TOKEN_ENV, "") or _read_token
    return _read_token


def in_ci() -> bool:
    return os.environ.get("CI", "").lower() in {"1", "true", "yes"}


def heading(text: str) -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::group::{text}", flush=True)
    else:
        print(f"\n── {text}", flush=True)


def end_heading() -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print("::endgroup::", flush=True)


def run(cmd: list[str] | str, cwd: Path, env: dict[str, str] | None = None, check: bool = True,
        capture: bool = False, *, inherit_env: bool = True, timeout: float | None = None,
        pass_fds: tuple[int, ...] = ()) -> subprocess.CompletedProcess:
    shown = cmd if isinstance(cmd, str) else shlex.join(cmd)
    print(f"$ {shown}", flush=True)
    full_env = {**(os.environ if inherit_env else {}), **(env or {})}
    result = subprocess.run(cmd, cwd=cwd, env=full_env, shell=isinstance(cmd, str), text=True,
                            capture_output=capture, timeout=timeout, pass_fds=pass_fds)
    if check and result.returncode != 0:
        if capture:
            sys.stdout.write(result.stdout)
            sys.stderr.write(result.stderr)
        raise KitError(f"command failed ({result.returncode}): {shown}")
    return result


def which(tool: str) -> bool:
    from shutil import which as _which
    return _which(tool) is not None


def tracked_files(root: Path) -> list[str]:
    """Files git tracks plus untracked files that aren't ignored, as POSIX paths."""
    out = git(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], root)
    files = sorted({p for p in out.split("\0") if p})
    return [p for p in files if (root / p).is_file() and not (root / p).is_symlink()]
