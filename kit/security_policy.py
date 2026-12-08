"""Read and update the supported-versions table in a package security policy."""

from __future__ import annotations

import re
from collections.abc import Iterator


def minor_line(version: str) -> str:
    major, minor, _ = version.split(".", 2)
    return f"{major}.{minor}.x"


def support_row(line: str) -> str:
    return f"| {line} | until the next minor release |"


def _cells(text: str) -> list[str]:
    text = text.strip()
    if not (text.startswith("|") and text.endswith("|")):
        return []
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", text[1:-1])]


def _table(lines: list[str]) -> tuple[int, int] | None:
    for index, (header, delimiter) in enumerate(zip(lines, lines[1:])):
        columns = [cell.lower() for cell in _cells(header)]
        if columns not in (["version", "supported until"], ["version", "support", "supported until"]):
            continue
        cells = _cells(delimiter)
        if len(cells) == len(columns) and all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            return index + 2, len(columns)
    return None


def _rows(lines: list[str], start: int, columns: int) -> Iterator[tuple[int, str]]:
    for index in range(start, len(lines)):
        cells = _cells(lines[index])
        if len(cells) != columns:
            break
        if cells[0]:
            yield index, cells[0]


def versions(text: str) -> list[str]:
    lines = text.splitlines()
    table = _table(lines)
    return [version for _, version in _rows(lines, *table)] if table else []


def prepare(text: str, target: str) -> str:
    """Replace the scaffold row or prepend a new line to an existing support table."""
    lines = text.splitlines(keepends=True)
    table = _table(lines)
    if table is None:
        return text
    start, columns = table
    rows = list(_rows(lines, start, columns))
    if not rows:
        return text
    line = minor_line(target)
    row = support_row(line)
    if columns == 3:
        row = row.replace(f"| {line} |", f"| {line} | Active |", 1)
    listed = any(version.strip("`") in {line, line.removesuffix(".x")} for _, version in rows)
    placeholders = [index for index, version in rows if version.lower() == "unreleased"]
    if placeholders:
        for index in reversed(placeholders):
            original = lines.pop(index)
            if not listed:
                lines.insert(index, row + original[len(original.rstrip("\r\n")):])
                listed = True
    elif not listed:
        newline = "\r\n" if lines[start - 1].endswith("\r\n") else "\n"
        lines.insert(start, row + newline)
    return "".join(lines)
