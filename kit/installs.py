"""Recognize package install snippets without changing unrelated commands or dependencies."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .util import KitError

# Commands may be fenced, inline Markdown, or the value of a TOML string.
COMMAND = r"(?<![\w./-])"
END = r"(?=[ \t]*(?:[\x60\"';&|)]|\r?$)|[ \t]+#)"
TOKEN_END = r"(?=[ \t\r\n\x60\"';&|)]|$)"
COMMIT = r"(?:[a-fA-F0-9]{7,40}|v\d+\.\d+\.\d+-(?:[\w.-]+\.)?\d{14}-[a-f0-9]{12}(?:\+incompatible)?)"


def go_paths(name: str, modules: list[Path]) -> dict[Path, str]:
    from .oss_check import go_module

    own = f"github.com/bowerbird-si/{name}"
    paths = {module: go_module(module).strip('"') for module in modules}
    return {module: path for module, path in paths.items() if path == own or path.startswith(own + "/")}


def _go_pin(module: str) -> str:
    return rf"{COMMAND}go[ \t]+get[ \t]+{re.escape(module)}@(?:main|{COMMIT}){TOKEN_END}"


def _minor(version: str) -> str:
    return ".".join(version.split(".")[:2])


def rewrite(text: str, language: str, artifacts: list[str], repo: str, version: str) -> str:
    for name in artifacts:
        if language == "go":
            text = re.sub(_go_pin(name), f"go get {name}", text)
            continue
        crate = re.escape(name)
        url = rf"https://github\.com/bowerbird-si/{re.escape(repo)}(?:\.git)?"
        text = re.sub(rf"{COMMAND}cargo[ \t]+add[ \t]+{crate}[ \t]+--git[ \t]+"
                      rf"{url}(?:[ \t]+--branch[ \t]+main)?{END}", f"cargo add {name}", text, flags=re.M)
        # Match only the git/branch fields. Preserve escaped quotes in home.toml basic strings.
        git = rf'git[ \t]*=[ \t]*\\?"{url}\\?"'
        branch = r'branch[ \t]*=[ \t]*\\?"main\\?"'
        prefix = r"(^[ \t]*|(?<=[\x60\"']))"
        fields = rf"(?:{git}(?:[ \t]*,[ \t]*{branch})?|{branch}[ \t]*,[ \t]*{git})"
        minor = _minor(version)

        def registry_table(match: re.Match[str]) -> str:
            quote = r'\"' if r'\"' in match[0] else '"'
            return f"{match[1]}{name} = {quote}{minor}{quote}"

        text = re.sub(rf"{prefix}{crate}[ \t]*=[ \t]*\{{[ \t]*{fields}[ \t]*\}}",
                      registry_table, text, flags=re.M)
    return text


def stale(text: str, language: str, name: str, version: str) -> list[str]:
    """Registry replacements to suggest for this artifact's non-registry installs."""
    if language == "go":
        return [f"go get {name}"] if re.search(_go_pin(name), text) else []
    crate = re.escape(name)
    replacements = []
    for action in ("add", "install"):
        flag = r"--(?:git|path)"
        command = rf"{COMMAND}cargo[ \t]+{action}[ \t]+"
        named_first = rf"{crate}[ \t]+(?:[^;&|\x60\x22\x27\r\n]*?[ \t]+)?{flag}(?=[=\s]|$)"
        flag_first = rf"{flag}(?:=|[ \t]+)[^ \t;&|\x60\x22\x27\r\n]+[ \t]+{crate}{TOKEN_END}"
        if re.search(command + rf"(?:{named_first}|{flag_first})", text):
            replacements.append(f"cargo {action} {name}")
    if re.search(rf"(?<![\w./-]){crate}[ \t]*=[ \t]*\{{(?:[^{{}}\r\n]*,)?[ \t]*git[ \t]*=", text):
        replacements.append(f'{name} = "{_minor(version)}"')
    return replacements


def release_updates(root: Path, language: str, artifacts: list[str], repo: str, version: str,
                    *, image: bool = False) -> dict[Path, str]:
    if not artifacts and not image:
        return {}

    def refuse_symlink(path: Path) -> None:
        if path.is_symlink():
            raise KitError(f"{path.relative_to(root)} must not be a symlink")

    docs = root / "docs"
    refuse_symlink(docs)
    paths = [root / "README.md", docs / "home.toml"]
    for directory, dirs, files in os.walk(docs):
        dirs.sort()
        for name in dirs:
            refuse_symlink(Path(directory) / name)
        paths.extend(Path(directory) / name for name in sorted(files) if name.endswith(".md"))
    updates = {}
    for path in paths:
        refuse_symlink(path)
        if path.is_file():
            before = path.read_bytes().decode("utf-8")
            after = rewrite(before, language, artifacts, repo, version)
            if image and path.suffix == ".md":
                name = f"ghcr.io/bowerbird-si/{repo}:"
                after = re.sub(rf"{COMMAND}{re.escape(name)}[0-9]+\.[0-9]+\.[0-9]+(?![\w.@+-])",
                               name + version, after)
            if after != before:
                updates[path] = after
    return updates
