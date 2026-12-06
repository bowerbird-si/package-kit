"""Application scaffold and release input contract."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .util import KitError

REL = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
RECIPE_BASE = re.compile(r"[A-Za-z0-9_.:/-]+@sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class Settings:
    binary: str
    crate_dir: Path
    msrv: str
    assets: tuple[str, ...]
    licences: tuple[str, ...]
    smoke: tuple[str, ...]


def _paths(value, label):
    if (not isinstance(value, list) or not all(isinstance(s, str) and REL.fullmatch(s)
            and not {".", ".."} & set(s.split("/")) for s in value) or len(value) != len(set(value))):
        raise KitError(f"{label} must list distinct relative file paths")
    return tuple(value)


def settings(root, cfg):
    from .oss_check import _field, cargo_manifests, publishable, rust_bins
    top, members = cargo_manifests(root)
    matching = [(path, m) for path, m in members if m["package"]["name"] == cfg.app.bin]
    if len(matching) != 1 or not publishable(matching[0][1]):
        raise KitError("[app] bin must name a publishable workspace crate")
    path, manifest = matching[0]
    source = rust_bins(path, manifest).get(cfg.app.bin)
    if not source or not source.is_file():
        raise KitError("[app] bin crate must have a binary target of the same name")
    msrv = _field(manifest, top, "rust-version")
    if not isinstance(msrv, str) or not re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", msrv):
        raise KitError("the application needs a declared Rust MSRV")
    # Rustup resolves a bare minor to its latest patch, not the declared minimum.
    if msrv.count(".") == 1:
        msrv += ".0"
    metadata = manifest["package"].get("metadata", {}).get("kit", {})
    if not isinstance(metadata, dict):
        raise KitError("[package.metadata.kit] must be a table")
    assets = _paths(metadata.get("runtime-assets", []), "runtime-assets")
    licences = _paths(metadata.get("asset-licences", []), "asset-licences")
    if assets and not licences:
        raise KitError("name the licences of bundled runtime assets in asset-licences")
    smoke = metadata.get("smoke-args", ["--version"])
    if not isinstance(smoke, list) or not all(isinstance(s, str) and "\x00" not in s for s in smoke):
        raise KitError("smoke-args must be a list of strings")
    reserved = {cfg.app.bin, "LICENSE", "NOTICE", "Cargo.lock", "Cargo.toml", "README.md"}
    if set(assets) & set(licences) or any(p.split("/")[0] in reserved for p in (*assets, *licences)):
        raise KitError("runtime-assets and asset-licences overlap or use a reserved name")
    for rel in (*assets, *licences):
        file = path.parent / rel
        if not file.is_file() or file.resolve() != file or not file.stat().st_size:
            raise KitError(f"{rel}: expected a non-empty regular file in the binary crate")
    if cfg.app.image:
        dockerfile(root)
    return Settings(cfg.app.bin, path.parent, msrv, assets, licences, tuple(smoke))


def dockerfile(root):
    path = root / "Dockerfile"
    if not path.is_file() or path.is_symlink():
        raise KitError("image releases require a Dockerfile")
    bases, stages = [], set()
    for line in path.read_text().splitlines():
        if not re.match(r"^\s*FROM\s", line, re.I):
            continue
        match = re.fullmatch(r"\s*FROM\s+(?:--platform=[^\s]+\s+)?(\S+)(?:\s+AS\s+(\w[\w-]*))?\s*", line, re.I)
        if not match:
            raise KitError("Dockerfile: use a literal digest-pinned FROM on one line")
        base, stage = match.groups()
        if base not in stages and base != "scratch":
            if not RECIPE_BASE.fullmatch(base):
                raise KitError("Dockerfile: pin every external FROM by SHA-256 digest")
            bases.append(base)
        if stage:
            stages.add(stage)
    if not bases:
        raise KitError("Dockerfile: use at least one base pinned by digest")
    return path

