"""Selection for independently versioned Rust workspace crates."""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
import tomllib

from . import config, crate_upload, oss_check
from .util import KitError, git


def tag(version: str, crate_name: str | None) -> str:
    if crate_name and not crate_upload.NAME.fullmatch(crate_name):
        raise KitError("the release crate must be a valid Cargo package name")
    return f"{crate_name}/v{version}" if crate_name else f"v{version}"


def member(root: Path, cfg: config.KitToml, crate_name: str | None) -> tuple[Path, dict] | None:
    if not cfg.independent_crates:
        if crate_name:
            raise KitError("--crate requires [package] independent_crates = true")
        return None
    if not crate_name:
        raise KitError("an independent workspace release requires --crate")
    tag("0.0.0", crate_name)
    _, members = oss_check.cargo_manifests(root)
    matches = [(path, manifest) for path, manifest in members
               if manifest["package"]["name"] == crate_name and oss_check.publishable(manifest)]
    if len(matches) != 1:
        raise KitError(f"{crate_name} is not a unique publishable workspace member")
    path, manifest = matches[0]
    if not path.parent.resolve().is_relative_to(root.resolve()):
        raise KitError(f"{crate_name}: the crate directory must be inside the repository")
    if not isinstance(manifest["package"].get("version"), str):
        raise KitError(f"{crate_name}: declare an explicit independent version in Cargo.toml")
    return path, manifest


def changelog(root: Path, crate_name: str | None) -> Path:
    if not crate_name and not (root / "kit.toml").is_file():
        return root / "CHANGELOG.md"
    selected = member(root, config.load(root), crate_name)
    return (selected[0].parent if selected else root) / "CHANGELOG.md"


def _workspace_match(directory: Path, pattern: str) -> bool:
    # cargo_manifests expands non-recursive globs from the workspace root.
    target, parts = directory.parts, Path(pattern).parts
    return len(target) == len(parts) and all(
        (not name.startswith(".") or spec.startswith(".")) and fnmatchcase(name, spec)
        for name, spec in zip(target, parts, strict=True))


def historical_changelog(root: Path, commit: str, crate_name: str | None, *, env: dict[str, str] | None = None) -> str:
    """Resolve the selected changelog in the validated tag's tree, not current main."""
    meta = tomllib.loads(git(["show", f"{commit}:kit.toml"], root, env=env))["package"]
    independent = meta.get("independent_crates", False)
    if not independent:
        if crate_name:
            raise KitError("the tagged release is not an independent crate release")
        return "CHANGELOG.md"
    if not crate_name:
        raise KitError("the tagged independent release requires --crate")
    tag("0.0.0", crate_name)
    manifests = git(["ls-tree", "-r", "--name-only", commit], root, env=env).splitlines()
    top = tomllib.loads(git(["show", f"{commit}:Cargo.toml"], root, env=env))
    patterns = top.get("workspace", {}).get("members", [])
    matches = []
    for manifest in manifests:
        path = Path(manifest)
        if path.name != "Cargo.toml":
            continue
        if path.parent != Path(".") and not any(_workspace_match(path.parent, pattern) for pattern in patterns):
            continue
        data = top if manifest == "Cargo.toml" else tomllib.loads(git(["show", f"{commit}:{manifest}"], root, env=env))
        if data.get("package", {}).get("name") == crate_name and oss_check.publishable(data):
            matches.append(path.with_name("CHANGELOG.md").as_posix())
    if len(matches) != 1:
        raise KitError(f"{crate_name} is not a unique publishable workspace member in the tagged commit")
    return matches[0]
