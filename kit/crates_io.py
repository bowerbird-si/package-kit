"""Static crates.io metadata rules shared by scaffolding, checks and release."""

import re
from pathlib import Path

# rust-lang/crates.io@432936acd26c6c85dfe72a4cced454bec76e320f
# src/controllers/krate/publish.rs (bounds, unknown categories, upload JSON)
# crates/crates_io_database/src/models/keyword.rs (Keyword::valid_name)
# crates/crates_io_validation/src/lib.rs (name and version)
MAX_KEYWORDS = 5
MAX_KEYWORD_LENGTH = 20
MAX_CATEGORIES = 5
MAX_DESCRIPTION_BYTES = 1000
MAX_NAME_LENGTH = 64
MAX_VERSION_LENGTH = 150
# src/config/publish_limits.rs (registry-wide dependency limit)
MAX_DEPENDENCIES = 500
MAX_METADATA_BYTES = 1024**2
KEYWORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_+\-]*")
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_\-]*")


def keyword(word: str) -> str:
    """Make a search word from a package name; empty when none is usable."""
    word = re.sub(r"[^a-z0-9_+\-]+", "-", word.lower())
    return word.lstrip("-_+")[:MAX_KEYWORD_LENGTH].rstrip("-_+")


def upstream_keywords(upstream: str) -> list[str]:
    """Take a normalized vendor/package name and suggest usable keywords."""
    vendor, _, package = upstream.partition("/")
    return list(dict.fromkeys(filter(None, (keyword(package), keyword(vendor)))))


def category_slugs() -> frozenset[str]:
    snapshot = Path(__file__).with_name("crates_io_categories.txt").read_text(encoding="utf-8")
    return frozenset(line for line in snapshot.splitlines() if line and not line.startswith("#"))
