"""Classify a ported package's licence (an SPDX expression, from Packagist) for the porting rules.

- "translate": MIT-style licences whose only condition is keeping the notice. The port may translate the
  upstream's code and keeps its licence notice in NOTICE; the package stays MIT.
- "independent": every other known licence (Apache-2.0, GPL, LGPL, AGPL, MPL and similar). The port is an
  independent implementation that contains no code from the upstream.
- "unknown": an expression the kit can't read. A maintainer decides; they may record
  `porting = "independent"` in parity.toml, never "translate".
"""
from __future__ import annotations

import re
from functools import cache
from pathlib import Path

# Zlib isn't here: it requires altered versions to be marked as such.
NOTICE_ONLY = {
    "0bsd", "bsd-2-clause", "bsd-3-clause", "bsl-1.0", "cc0-1.0", "isc", "mit", "mit-0", "postgresql",
    "unlicense",
}
KNOWN = (
    "afl-", "agpl-", "apache-", "artistic-", "cddl-", "cecill", "cpal-", "epl-", "eupl-", "gpl-", "lgpl-",
    "mpl-", "ms-pl", "ms-rl", "osl-", "php-",
)
KNOWN_EXACT = {"zlib"}
TOKEN_RE = re.compile(r"\(|\)|[A-Za-z0-9.+-]+")
RANK = {"translate": 0, "independent": 1, "unknown": 2}


class _Parser:
    """SPDX: expr = and ("OR" and)*; and = atom ("AND" atom)*; atom = "(" expr ")" | id ["WITH" id]."""

    def __init__(self, text):
        self.tokens = TOKEN_RE.findall(text)
        if "".join(self.tokens) != re.sub(r"\s+", "", text):
            raise ValueError(text)
        self.at = 0

    def peek(self):
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def take(self):
        token = self.peek()
        if token is None:
            raise ValueError("unexpected end")
        self.at += 1
        return token

    def parse(self):
        tree = self.expr()
        if self.peek() is not None:
            raise ValueError(self.peek())
        return tree

    def expr(self):
        options = [self.conj()]
        while (self.peek() or "").upper() == "OR":
            self.take()
            options.append(self.conj())
        return options[0] if len(options) == 1 else ("OR", options)

    def conj(self):
        terms = [self.atom()]
        while (self.peek() or "").upper() == "AND":
            self.take()
            terms.append(self.atom())
        return terms[0] if len(terms) == 1 else ("AND", terms)

    def atom(self):
        token = self.take()
        if token == "(":
            tree = self.expr()
            if self.take() != ")":
                raise ValueError("missing )")
            return tree
        if token == ")" or token.upper() in {"AND", "OR", "WITH"}:
            raise ValueError(token)
        if (self.peek() or "").upper() == "WITH":
            self.take()
            exception = self.take()
            if exception.upper() in {"AND", "OR", "WITH", "(", ")"}:
                raise ValueError(exception)
            return ("ID", f"{token} WITH {exception}", "independent")
        return ("ID", token, _one(token))


def _one(spdx):
    lower = spdx.lower()
    if lower in NOTICE_ONLY:  # exact ids only: "MIT-only" isn't MIT
        return "translate"
    if lower.startswith(KNOWN) or lower in KNOWN_EXACT | {"gpl", "lgpl", "agpl", "mpl"}:
        return "independent"
    return "unknown"


def _kind(tree):
    if tree[0] == "ID":
        return tree[2]
    kinds = [_kind(child) for child in tree[1]]
    if tree[0] == "AND":  # every term binds: the most restrictive counts
        return max(kinds, key=RANK.get)
    best = min(kinds, key=RANK.get)  # a choice: the easiest option counts, but never "unknown" over a known one
    return best


def _text(tree, top=True):
    if tree[0] == "ID":
        return tree[1]
    joined = f" {tree[0]} ".join(_text(child, False) for child in tree[1])
    return joined if top else f"({joined})"


def _parse(expression):
    if not expression or not expression.strip():
        return None
    try:
        return _Parser(expression).parse()
    except ValueError:
        return None


def classify(expression: str) -> str:
    """"translate", "independent" or "unknown"."""
    tree = _parse(expression)
    return "unknown" if tree is None else _kind(tree)


def porting_kind(expression: str, porting: str = "") -> str:
    """Apply a maintainer's decision for a licence the kit can't classify."""
    kind = classify(expression)
    return "independent" if kind == "unknown" and porting == "independent" else kind


def chosen(expression: str) -> tuple[str, list[str]]:
    """The licence the port follows, as text, and every licence id whose notice NOTICE must keep.

    For a choice (`A OR B`), the easiest option; for `A AND B`, all of them.
    """
    tree = _parse(expression)
    if tree is None:
        return expression.strip(), []

    def select(node):
        if node[0] == "ID":
            return node
        if node[0] == "AND":
            return ("AND", [select(child) for child in node[1]])
        target = _kind(node)
        return select(next(child for child in node[1] if _kind(child) == target))

    tree = select(tree)

    def ids(node):
        return [node[1]] if node[0] == "ID" else [i for child in node[1] for i in ids(child)]

    return _text(tree), ids(tree)


def go_licence(expression: str, *, known_ids: bool = False) -> tuple[str, tuple[str, ...]]:
    """Return the SPDX expression and all non-MIT licence IDs for a Go module."""
    tree = _parse(expression)
    if tree is None:
        raise ValueError("must be an SPDX licence expression")
    ids = set()

    def requires_mit(node):
        if node[0] == "ID":
            term = node[1]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*\+?(?: WITH [A-Za-z0-9][A-Za-z0-9.-]*)?", term):
                raise ValueError("must be an SPDX licence expression")
            identifier = term.partition(" WITH ")[0].removesuffix("+")
            if identifier.upper() in {"NONE", "NOASSERTION"}:
                raise ValueError("must name the SPDX licences that apply")
            if known_ids and identifier not in _spdx_ids():
                raise ValueError(f"unknown or unsupported SPDX licence ID: {identifier!r}")
            if identifier != "MIT":
                ids.add(identifier)
            return term == "MIT"
        required = [requires_mit(child) for child in node[1]]
        return any(required) if node[0] == "AND" else all(required)

    if not requires_mit(tree):
        raise ValueError("must require MIT for the code (for example, MIT AND ODbL-1.0)")
    return _text(tree), tuple(sorted(ids))


@cache
def _spdx_ids() -> frozenset[str]:
    path = Path(__file__).with_name("spdx-ids.txt")
    return frozenset(item for line in path.read_text().splitlines() if not line.startswith("#")
                     for item in line.split())


def rust_licence_ids(expression: object) -> tuple[str, ...]:
    """Return the Cargo expression's additional bundled-data IDs in declaration order."""
    if expression == "MIT":
        return ()
    terms = re.split(r"\s+AND\s+", expression.strip()) if isinstance(expression, str) else []
    if len(terms) < 2 or terms[0] != "MIT":
        raise ValueError('license = "MIT" is required for the code (add bundled-data IDs with AND)')
    ids = terms[1:]
    for identifier in ids:
        if identifier not in _spdx_ids():
            raise ValueError(f"unknown or unsupported SPDX licence ID: {identifier!r}")
    if len(set(terms)) != len(terms):
        raise ValueError("the licence expression must list each SPDX ID once")
    return tuple(ids)


# A phrase every copy of each notice-only licence contains, to check NOTICE holds each required text.
NOTICE_PHRASES = {
    "mit": "permission is hereby granted", "mit-0": "permission is hereby granted",
    "bsd-2-clause": "redistribution and use in source and binary forms",
    "bsd-3-clause": "redistribution and use in source and binary forms",
    "isc": "permission to use, copy, modify, and",
    "0bsd": "permission to use, copy, modify, and",
    "postgresql": "permission to use, copy, modify, and distribute",
    "bsl-1.0": "boost software license",
    "unlicense": "this is free and unencumbered software",
    "cc0-1.0": "cc0",
}
