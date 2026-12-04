"""The kit's skills, vendored into a package's .agents/skills/ at the pinned kit commit."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .util import KIT_ROOT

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
    write_index(target)
    return kit_skills()


def write_index(target: Path) -> None:
    rows = []
    for d in sorted(p for p in target.iterdir() if (p / "SKILL.md").is_file()):
        origin = "kit" if d.name in kit_skills() else "this package"
        rows.append(f"| [`{d.name}`]({d.name}/SKILL.md) | {describe(d / 'SKILL.md')} | {origin} |")
    (target / INDEX).write_text(
        "# Skills\n\n"
        "Agent skills for this repository. The kit's skills are vendored at the kit commit pinned in\n"
        "`kit.toml` and replaced by `kit upgrade`; never edit them here. Add package-specific skills under\n"
        "other names.\n\n"
        "| Skill | What it is for | From |\n| --- | --- | --- |\n" + "\n".join(rows) + "\n")
