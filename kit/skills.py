"""The kit's skills, vendored into a package's .agents/skills/ at the pinned kit commit."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .util import KIT_ROOT, KitError

SKILLS = KIT_ROOT / "skills"
INDEX = "README.md"


def kit_skills() -> list[str]:
    return sorted(p.name for p in SKILLS.iterdir() if (p / "SKILL.md").is_file())


def describe(skill_md: Path) -> str:
    m = re.search(r"(?ms)^description:\s*>-\n(.*?)^---", skill_md.read_text())
    if not m:
        m = re.search(r"(?m)^description:\s*(.+)$", skill_md.read_text())
    text = " ".join(line.strip() for line in m.group(1).splitlines()) if m else ""
    return text.split(". Use when")[0].rstrip(".") + "."


def vendor(dest: Path, remove: list[str] | None = None) -> list[str]:
    """Copy every kit skill into dest/.agents/skills, replacing older copies, and write the index.

    `remove` names skills an older kit shipped that this kit no longer has; they are deleted.
    Package-specific skills (names the kit doesn't use) are left alone.
    """
    target = dest / ".agents" / "skills"
    target.mkdir(parents=True, exist_ok=True)
    for name in remove or []:
        if (target / name).is_dir() and name not in kit_skills():
            shutil.rmtree(target / name)
    for name in kit_skills():
        if (target / name).exists():
            shutil.rmtree(target / name)
        shutil.copytree(SKILLS / name, target / name)
    write_index(dest)
    return kit_skills()


def index_sources(root: Path) -> list[Path]:
    """Find index sources without following symlinked entries."""
    target = root / ".agents" / "skills"
    package = root.resolve()

    def check(path: Path) -> None:
        relative = path.relative_to(root)
        if path.is_symlink():
            raise KitError(f"unsafe skill path {relative}: symlinks are not allowed")
        if not path.resolve().is_relative_to(package):
            raise KitError(f"unsafe skill path {relative}: must stay inside the package")

    check(target.parent)
    check(target)
    if not target.exists():
        return []
    sources = []
    for directory in sorted(target.iterdir()):
        check(directory)
        if directory.is_dir():
            skill_md = directory / "SKILL.md"
            check(skill_md)
            if skill_md.is_file():
                sources.append(skill_md)
    return sources


def write_index(root: Path) -> None:
    rows = []
    managed = set(kit_skills())
    for source in index_sources(root):
        name = source.parent.name
        origin = "kit" if name in managed else "this package"
        rows.append(f"| [`{name}`]({name}/SKILL.md) | {describe(source)} | {origin} |")
    (root / ".agents" / "skills" / INDEX).write_text(
        "# Skills\n\n"
        "Agent skills for this repository. The kit's skills are vendored at the kit commit pinned in\n"
        "`kit.toml` and replaced by `kit upgrade`; never edit them here. Add package-specific skills under\n"
        "other names.\n\n"
        "| Skill | What it is for | From |\n| --- | --- | --- |\n" + "\n".join(rows) + "\n")
