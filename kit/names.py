#!/usr/bin/env python3
"""Blocked personal names, checked by hash so that the names never appear in this repository.

    bin/kit names hash <name> [<name> ...]   # print the lines to add to kit/blocked-names.sha256

The list and the matching rules are shared with the docs site (bowerbird-si/docs, scripts/names.py), so there
is one list.

A text contains a blocked name when the SHA-256 of one of its lowercased words, or of two adjacent words joined by
a single space, is listed in kit/blocked-names.sha256. A word is a run of letters, so "first-name" is two
words and "firstname" is one. A list entry is one word, or two words for a two-word surname (block the pair, not
a short word such as "de" on its own).

Standard library only (Python 3.11+).
"""

from __future__ import annotations

import functools
import hashlib
import re
import sys
from pathlib import Path

LIST = Path(__file__).resolve().parent / "blocked-names.sha256"
WORD_RE = re.compile(r"[^\W\d_]+")
DIGEST_RE = re.compile(r"[0-9a-f]{64}")


@functools.lru_cache(maxsize=65536)
def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def load(path: Path = LIST) -> frozenset[str]:
    """Read a hash list: one lowercase hex SHA-256 per line; `#` starts a comment."""
    hashes = set()
    for number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if not DIGEST_RE.fullmatch(line):
            raise ValueError(f"{path.name}:{number}: not a lowercase hex SHA-256 digest")
        hashes.add(line)
    if not hashes:
        raise ValueError(f"{path.name}: the list is empty")
    return frozenset(hashes)


@functools.cache
def blocked() -> frozenset[str]:
    """The repository's list, read once."""
    return load()


def contains(text: str, hashes: frozenset[str] | None = None) -> bool:
    """True when a word, or a pair of adjacent words, of `text` hashes to a blocked name."""
    hashes = blocked() if hashes is None else hashes
    previous = None
    for word in WORD_RE.findall(text.lower()):
        if digest(word) in hashes or (previous is not None and digest(f"{previous} {word}") in hashes):
            return True
        previous = word
    return False


def normalise(name: str) -> str:
    words = WORD_RE.findall(name.lower())
    if not 1 <= len(words) <= 2:
        raise ValueError(f"{name!r}: a list entry is one word or two")
    return " ".join(words)


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] != "hash":
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    for name in argv[1:]:
        print(digest(normalise(name)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
