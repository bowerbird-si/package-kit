"""Resolve and render the README's cross-references to other packages."""

from __future__ import annotations

import tempfile
from html import escape
from http.client import HTTPException
from pathlib import Path

from . import docs_validator, release_setup
from .config import KitToml
from .util import KitError


class Unavailable(KitError):
    """The related section cannot be refreshed without network data."""


def _repository(root: Path, package: str) -> dict | None:
    repo = f"bowerbird-si/{package}"
    try:
        record = release_setup.GitHub(repo, root, public=True)("")
    except (OSError, HTTPException, ValueError, release_setup.HTTPStatusError) as error:
        raise Unavailable(f"could not check {repo}: {error}") from None
    if record is None:
        return None
    if not isinstance(record, dict) or type(record.get("private")) is not bool:
        raise Unavailable(f"the GitHub API did not return repository metadata for {repo}")
    # GitHub can redirect renamed and transferred repositories. Only link the named public repository.
    if (record["private"] or record.get("visibility", "public") != "public"
            or str(record.get("full_name", "")).lower() != repo):
        return None
    return record


def _twin_cache(cfg: KitToml) -> Path:
    check = cfg.twin_language if cfg.readme_twin else "auto"
    return docs_validator.CACHE / "readme-twins" / f"{cfg.twin}.{check}"


def _remember_twin(cfg: KitToml, public: bool) -> None:
    path = _twin_cache(cfg)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            state = Path(tmp) / "state"
            state.write_text("public" if public else "absent")
            state.replace(path)
    except OSError:
        # A read-only cache must not prevent online use.
        pass


def _cached_twin(cfg: KitToml) -> bool:
    try:
        state = _twin_cache(cfg).read_text()
    except (OSError, ValueError):
        state = ""
    if state not in ("public", "absent") or (cfg.readme_twin and state == "absent"):
        raise Unavailable(f"no cached GitHub result for {cfg.twin}")
    return state == "public"


def body(root: Path, cfg: KitToml, *, network: bool) -> str:
    """Render from live data, or use the last observed twin and the cached pinned catalogue."""
    from .oss_check import DOCS_PIN, DOCS_REPO

    twin = cfg.twin
    rows = []
    errors = []
    if twin:
        if network:
            record = _repository(root, twin)
            public = record is not None
            if cfg.readme_twin:
                if record is None:
                    raise KitError(f"[readme] twin {twin} is not a public bowerbird-si repository")
                if str(record.get("language", "")).lower() != cfg.twin_language:
                    raise KitError(f"[readme] twin {twin} must be a {cfg.twin_language.title()} repository")
            _remember_twin(cfg, public)
        else:
            public = _cached_twin(cfg)
        if public:
            rows.append((twin, f"the {cfg.twin_language.title()} version of this package"))
    for entry in cfg.related:
        if network and _repository(root, entry.package) is None:
            errors.append(f"[[readme.related]] package {entry.package} is not a public bowerbird-si repository")
        why = entry.why
        if len(why) > 1 and why[1].islower():
            why = why[0].lower() + why[1:]
        rows.append((entry.package, why))
    if errors:
        raise KitError("\n".join(errors))
    if not rows:
        return ""
    try:
        slugs = docs_validator.catalogue_slugs(DOCS_REPO, DOCS_PIN, network)
    except KitError as error:
        raise Unavailable(str(error)) from error
    lines = ["## Related packages", ""]
    for name, why in rows:
        repo = f"bowerbird-si/{name}"
        docs = f" ([docs](https://oss.bowerbird.si/{slugs[repo]}/))" if repo in slugs else ""
        # The allowlist rules out Markdown markup. Escape ampersands so entities also stay literal.
        lines.append(f"- [`{name}`](https://github.com/{repo}){docs}: {escape(why, quote=False)}.")
    return "\n".join(lines)
