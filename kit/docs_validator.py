"""Runs the docs site's own validator (bowerbird-si/docs, scripts/sync.py) over a package's docs/.

The kit doesn't keep a second validator: it fetches the docs site at a pinned commit and builds the
package's pages with it in a scratch directory, exactly as a publish would, then reports its errors.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

from .config import KitToml
from .util import KitError, git

CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "bowerbird-kit"


def fetch_docs(repo: str, sha: str, network: bool) -> Path:
    target = CACHE / f"docs-{sha}"
    if (target / "scripts" / "sync.py").is_file():
        return target
    if not network:
        raise KitError(f"the docs site's validator ({repo}@{sha[:12]}) is not cached")
    tmp = Path(tempfile.mkdtemp(prefix="docs-", dir=_mkcache()))
    try:
        git(["init", "-q"], tmp)
        git(["fetch", "-q", "--depth", "1", f"https://github.com/{repo}", sha], tmp)
        git(["checkout", "-q", "FETCH_HEAD"], tmp)
        tmp.rename(target)
    except (KitError, OSError) as error:
        raise KitError(f"could not fetch the docs site's validator: {error}") from error
    return target


def _mkcache() -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE


def _load_sync(docs_root: Path, scratch: Path):
    scripts = docs_root / "scripts"
    sys.path.insert(0, str(scripts))
    old_dont_write_bytecode = sys.dont_write_bytecode
    try:
        # Importing the validator or its sibling modules must not modify the cached checkout.
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location("bowerbird_docs_sync", scripts / "sync.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # dataclasses look their module up while the class is built
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old_dont_write_bytecode
        sys.path.remove(str(scripts))
    # Write into a scratch directory, never into the cached docs checkout.
    module.CONTENT = scratch / "content"
    module.BUILD = scratch / "build"
    (module.BUILD / "twins").mkdir(parents=True)
    return module


def validate(root: Path, cfg: KitToml, repo: str, sha: str, network: bool) -> list[str]:
    docs_root = fetch_docs(repo, sha, network)
    with tempfile.TemporaryDirectory() as tmp:
        sync = _load_sync(docs_root, Path(tmp))
        ecosystem = cfg.language
        if cfg.laravel:
            ecosystem = f"laravel-{cfg.language}" if f"laravel-{cfg.language}" in sync.ECOSYSTEMS else cfg.language
        based_on = [{"name": cfg.name, "url": f"https://github.com/bowerbird-si/{cfg.name}",
                     "role": "Validation of the package's own docs."}]
        if cfg.is_port and (root / "parity.toml").is_file():
            from . import parity
            try:
                p = parity.load(root)
                based_on = [{"name": p.package, "url": p.url, "role": "The PHP package this port follows."}]
            except KitError:
                pass
        entry = {
            "slug": cfg.slug, "name": cfg.name, "title": cfg.name, "summary": cfg.description or cfg.name,
            "repo": f"bowerbird-si/{cfg.name}", "ref": "0" * 40, "docs_dir": "docs", "ecosystem": ecosystem,
            "artifacts": [cfg.name], "status": "unreleased", "license": "MIT", "based_on": based_on,
            "used_in_bowerbird": cfg.used_in_bowerbird, "trust_line": cfg.trust_line,
        }
        if (root / "CHANGELOG.md").is_file():
            entry["changelog"] = "CHANGELOG.md"
        if (root / "NOTICE").is_file():
            entry["notice"] = "NOTICE"
        try:
            package = sync.parse_package(entry, "kit.toml", "public", False)
            sync.build_package(package, root, "https://oss.bowerbird.si")
        except sync.SyncError as error:
            return [line.strip() for line in str(error).splitlines() if line.strip()]
    return []
