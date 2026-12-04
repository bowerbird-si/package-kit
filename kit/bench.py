"""Run benchmarks and record enough context to reproduce them."""

from __future__ import annotations

import datetime as dt
import re
import tomllib
from pathlib import Path

from . import config
from .util import KitError, run


def _cpu_model() -> str:
    try:
        info = Path("/proc/cpuinfo").read_text()
    except OSError:
        return "Unavailable (/proc/cpuinfo could not be read)"
    model = re.search(r"(?mi)^(?:model name|hardware|cpu model)[ \t]*:[ \t]*(.+)$", info)
    return model[1].strip() if model else "Unavailable (no CPU model in /proc/cpuinfo)"


def _code_block(text: str) -> str:
    fence = "`" * max(3, max((len(match) + 1 for match in re.findall(r"`+", text)), default=0))
    if not text.endswith("\n"):
        text += "\n"
    return f"{fence}text\n{text}{fence}"


def main(root: Path) -> int:
    cfg = config.load(root)
    bench = tomllib.loads(cfg.path.read_text()).get("bench")
    if not isinstance(bench, dict):
        raise KitError("kit.toml needs a [bench] section with a command")
    for key in ("command", "baseline", "notes"):
        if (key in bench or key == "command") and (
                not isinstance(bench.get(key), str) or not bench[key].strip()):
            raise KitError(f"[bench] {key} must be a non-empty string")

    try:
        tools = [["rustc", "--version"]] if cfg.language == "rust" else [["go", "version"]]
        if "baseline" in bench:
            tools.append(["php", "-v"])
        versions = [run(cmd, root, capture=True).stdout.strip() for cmd in tools]
        system = run(["uname", "-srm"], root, capture=True).stdout.strip()
        sections = ["# Benchmarks", f"- Date: {dt.date.today().isoformat()}\n- System: {system}\n"
                    f"- CPU: {_cpu_model()}", "## Toolchains", _code_block("\n".join(versions))]
        if "notes" in bench:
            sections.extend(["## Notes", bench["notes"]])
        for key, title in (("command", "Package benchmark"), ("baseline", "Baseline benchmark")):
            if key not in bench:
                continue
            command = bench[key]
            result = run(command, root, capture=True)
            sections.extend([f"## {title}", "Command", _code_block(command),
                             "Standard output", _code_block(result.stdout)])
            if result.stderr:
                sections.extend(["Standard error", _code_block(result.stderr)])
        path = root / "design" / "benchmarks.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n\n".join(sections) + "\n")
    except OSError as error:
        raise KitError(f"kit bench: {error}") from error
    print(f"Wrote {path.relative_to(root)}")
    return 0
