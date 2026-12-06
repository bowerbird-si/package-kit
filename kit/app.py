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


def _instructions(text):
    pending = ""
    for line in text.splitlines():
        if directive := re.fullmatch(r"\s*#\s*(syntax|escape)\s*=\s*(.*?)\s*", line, re.I):
            key, value = directive.groups()
            if key.lower() == "syntax" and not RECIPE_BASE.fullmatch(value):
                raise KitError("Dockerfile: pin the syntax frontend by SHA-256 digest")
            if key.lower() == "escape" and value != chr(92):
                raise KitError("Dockerfile: use the default backslash line continuation")
        if re.match(r"\s*//\s*syntax\s*=", line, re.I):
            raise KitError("Dockerfile: use a digest-pinned # syntax directive")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if continuation := re.search(r"(?<!\\)\\[ \t]*$", line):
            pending += line[:continuation.start()]
            continue
        yield (pending + line).strip()
        pending = ""
    if pending:
        raise KitError("Dockerfile: incomplete line continuation")


def _image_flags(instruction):
    # BuildKit reads flags at the beginning of the instruction, before shell
    # or JSON arguments. Require literal, unquoted flag values for inspection.
    while instruction.startswith("--"):
        flag = instruction.split(maxsplit=1)[0]
        if flag == "--":
            break
        if any(c in flag for c in ("'", '"', chr(92))):
            raise KitError("Dockerfile: use literal, unquoted instruction flags")
        key, _, value = flag.partition("=")
        yield key, value
        instruction = instruction[len(flag):].lstrip()



def dockerfile(root):
    path = root / "Dockerfile"
    if not path.is_file() or path.is_symlink():
        raise KitError("image releases require a Dockerfile")
    bases, stages, sources = [], set(), []
    stage_count = 0
    for line in _instructions(path.read_text(encoding="utf-8-sig")):
        words = line.split(maxsplit=1)
        if len(words) != 2:
            continue
        operation, args = words[0].upper(), words[1]
        if operation == "ONBUILD":
            words = args.split(maxsplit=1)
            if len(words) != 2:
                continue
            operation, args = words[0].upper(), words[1]
        # Do not let a heredoc body supply a fake instruction or stage name.
        if operation in {"ADD", "COPY", "RUN"} and "<<" in args:
            raise KitError("Dockerfile: use a script file instead of a heredoc")
        if operation == "FROM":
            match = re.fullmatch(r"(?:--platform=[^\s]+\s+)?(\S+)(?:\s+AS\s+([\w-]+))?", args, re.I)
            if not match:
                raise KitError("Dockerfile: use a literal digest-pinned FROM")
            base, stage = match.groups()
            stage_count += 1
            if base.lower() not in stages and base != "scratch":
                if not RECIPE_BASE.fullmatch(base):
                    raise KitError("Dockerfile: pin every external FROM by SHA-256 digest")
                bases.append(base)
            if stage:
                stages.add(stage.lower())
        elif operation in {"COPY", "RUN"}:
            for flag, value in _image_flags(args):
                if operation == "COPY" and flag.lower() == "--from":
                    if value.isascii() and value.isdigit():
                        # Numeric COPY sources must name an earlier stage, not the current
                        # stage or a future one. Bound the conversion even for huge inputs.
                        index = value.lstrip("0") or "0"
                        if len(index) > len(str(stage_count)) or int(index) >= stage_count - 1:
                            raise KitError("Dockerfile: numeric COPY --from must name an earlier stage")
                    else:
                        sources.append(("COPY --from", value))
                if operation == "RUN" and flag.lower() == "--mount":
                    for field in value.split(","):
                        key, _, source = field.partition("=")
                        if key.lower() == "from":
                            sources.append(("RUN --mount from", source))
    for label, source in sources:
        if source.lower() not in stages and not RECIPE_BASE.fullmatch(source):
            raise KitError(f"Dockerfile: pin every external {label} by SHA-256 digest")
    if not bases:
        raise KitError("Dockerfile: use at least one base pinned by digest")
    return path
