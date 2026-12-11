"""Read-only comparison of local Laravel requirements with the latest stable minor."""

from __future__ import annotations

import http.client
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from . import config, framework
from .util import KitError

FRAMEWORK_NAMES = {"rust": "Laravel for Rust", "go": "Laravel for Go"}


@dataclass
class Freshness:
    requirements: list[framework.Requirement]
    latest: str | None = None
    behind: bool | None = None
    stale: tuple[framework.Requirement, ...] = ()
    note: str = ""


def _admits_minor(language: str, requirement: str | None, releases: list[str], minor: tuple[int, ...]) -> bool | None:
    if not isinstance(requirement, str):
        return None
    if language == "go":
        minimum = framework.version_tuple(re.split(r"[-+]", requirement, maxsplit=1)[0])
        return minimum[:2] >= minor
    try:
        return any(framework.requirement_matches(requirement, release) for release in releases)
    except KitError:
        return None


def inspect(root: Path, language: str) -> Freshness:
    try:
        requirements = (framework.rust_dependencies(root) if language == "rust"
                        else framework.go_dependencies(root))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return Freshness([], note="framework requirements unavailable")
    if not requirements:
        return Freshness([], note="no framework dependency")

    try:
        releases = framework.rust_releases() if language == "rust" else [framework.go_latest()]
        latest = max(releases, key=framework.version_tuple)
        minor = framework.version_tuple(latest)[:2]
        same_minor = [release for release in releases if framework.version_tuple(release)[:2] == minor]
    except (KitError, OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        return Freshness(requirements, note="latest framework release unavailable")

    outcomes = [_admits_minor(language, req.version, same_minor, minor) for req in requirements]
    stale = tuple(req for req, outcome in zip(requirements, outcomes) if outcome is False)
    unknown = None in outcomes
    behind = True if stale else (None if unknown else False)
    return Freshness(requirements, latest.removeprefix("v"), behind, stale,
                     "some framework requirements cannot be compared" if unknown else "")


def main(root: Path, *, as_json: bool, strict: bool) -> int:
    cfg = config.load(root)
    result = inspect(root, cfg.language)
    if as_json:
        print(json.dumps({"package": cfg.name, "language": cfg.language,
                          "requirements": [asdict(req) for req in result.requirements],
                          "latest": result.latest, "behind": result.behind}))
    else:
        print(f"{cfg.name} ({cfg.language})")
        for req in result.requirements:
            print(f"  {req.manifest}: {req.dependency} {req.version or '(no version requirement)'}")
        if result.latest:
            state = {True: "behind", False: "current", None: "unknown"}[result.behind]
            print(f"  Latest {FRAMEWORK_NAMES[cfg.language]}: {result.latest} ({state})")
        if result.note:
            print(f"  {result.note}")
    return int(strict and result.behind is True)
