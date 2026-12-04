"""`kit stats`: the facts the docs site and the README show about a package, from one implementation.

`collect(root)` returns a dict with `schema: 1`. The docs site imports this module from the kit at the
commit the package pins (with the kit's root on sys.path: `from kit import stats`), so the site and the
README can't disagree. It reads files only; it runs no package code and no network calls.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import config, parity, readme
from .util import KitError

RELEASE_RE = re.compile(r"(?m)^## \[(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\] - (\d{4}-\d{2}-\d{2})\s*$")


def latest_release(root: Path) -> dict | None:
    """The newest `## [x.y.z] - YYYY-MM-DD` heading in CHANGELOG.md."""
    path = root / "CHANGELOG.md"
    if not path.is_file():
        return None
    m = RELEASE_RE.search(path.read_text())
    return {"version": m.group(1), "date": m.group(2)} if m else None


def collect(root: Path) -> dict:
    cfg = config.load(root)
    tests, fixtures, fuzz = readme.count_values(root, cfg)
    out = {
        "schema": 1,
        "name": cfg.name,
        "slug": cfg.slug,
        "language": cfg.language,
        "kind": cfg.kind,
        "maintenance": cfg.maintenance,
        "lifecycle": cfg.lifecycle,
        "security_sensitive": cfg.security_sensitive,
        "trust_line": cfg.trust_line,
        "used_in_bowerbird": cfg.used_in_bowerbird,
        "latest_release": latest_release(root),
        "counts": {"tests": tests, "php_fixtures": fixtures, "fuzz_targets": fuzz},
        "compatibility": readme.compatibility_values(root, cfg),
        "parity": None,
    }
    if cfg.is_port:
        try:
            p = parity.load(root)
        except KitError:
            return out
        out["parity"] = {
            "upstream": {"package": p.package, "version": p.version, "url": p.url},
            "level": p.level,
            "computed_level": p.computed_level(),
            "counts": p.counts(),
            "fixtures": p.fixture_count,
            "verified": p.verified.isoformat(),
        }
    return out
