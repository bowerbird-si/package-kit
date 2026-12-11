"""Manifest requirements and stable registry releases for the Laravel frameworks."""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .go_proxy import PROXY
from .util import KitError

GO_MODULE = "go.laravel.com"
CRATE_VERSIONS = "https://crates.io/api/v1/crates/laravel-rust/versions"
RELEASE = re.compile(r"v?\d{1,9}\.\d{1,9}\.\d{1,9}\Z", re.ASCII)
MODULE_VERSION = re.compile(r"v\d{1,9}\.\d{1,9}\.\d{1,9}(?:-[a-zA-Z0-9.-]{1,120})?(?:\+incompatible)?\Z", re.ASCII)

# First-party Rust framework workspace crates. Other laravel-rust-* packages are not the framework.
RUST_CRATES = frozenset({"laravel-rust", *("laravel-rust-" + suffix for suffix in (
    "cache", "client", "console", "core", "database", "database-macros", "events", "feature",
    "http", "http-macros", "macro-support", "macros", "model-macros", "notifications", "queue",
    "queue-macros", "redis", "reverb", "schedule", "search", "validation-macros", "workflow",
))})


@dataclass(frozen=True)
class Requirement:
    manifest: str
    dependency: str
    version: str | None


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


def rust_dependencies(root: Path) -> list[Requirement]:
    from .oss_check import cargo_manifests

    top, members = cargo_manifests(root)
    workspace = top.get("workspace", {}).get("dependencies", {})
    requirements = set()
    for path, manifest in members:
        for scope in [manifest, *manifest.get("target", {}).values()]:
            for section in ("dependencies", "dev-dependencies", "build-dependencies"):
                for name, spec in scope.get(section, {}).items():
                    if isinstance(spec, dict) and spec.get("workspace"):
                        spec = workspace.get(name, {})
                    if isinstance(spec, str):
                        spec = {"version": spec}
                    dependency = spec.get("package", name)
                    if dependency in RUST_CRATES:
                        requirements.add(Requirement(path.relative_to(root).as_posix(), dependency, spec.get("version")))
    return sorted(requirements, key=lambda req: (req.manifest, req.dependency, req.version or ""))


def go_requirement(root: Path) -> str:
    contents = (root / "go.mod").read_text()
    contents = re.sub(r"(?m)//.*$", "", contents)
    blocks = re.findall(r"(?ms)^\s*require\s*\((.*?)\)", contents)
    single = re.findall(r"(?m)^\s*require[ \t]+([^\n(]+)$", contents)
    for block in [*blocks, *single]:
        match = re.search(rf"(?m)^\s*{re.escape(GO_MODULE)}[ \t]+(\S+)", block)
        if match and MODULE_VERSION.fullmatch(match[1]):
            return match[1]
    return ""


def go_dependencies(root: Path) -> list[Requirement]:
    from .ci import go_modules

    requirements = []
    for module in go_modules(root):
        if version := go_requirement(module):
            path = (module / "go.mod").relative_to(root).as_posix()
            requirements.append(Requirement(path, GO_MODULE, version))
    return requirements


def _registry_json(url: str):
    request = urllib.request.Request(url, headers={"Accept": "application/json",
                                                    "User-Agent": "bowerbird-si-package-kit"})
    with urllib.request.urlopen(request, timeout=10) as response:
        raw = response.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise KitError("framework registry response exceeds the size limit")
    return json.loads(raw)


def rust_releases() -> list[str]:
    return [entry["num"] for entry in _registry_json(CRATE_VERSIONS)["versions"]
            if not entry["yanked"] and RELEASE.fullmatch(entry["num"])]


def go_latest() -> str:
    version = _registry_json(f"{PROXY}/{GO_MODULE}/@latest")["Version"]
    if version.startswith("v") and RELEASE.fullmatch(version):
        return version
    raise KitError("no stable Laravel for Go release found")
