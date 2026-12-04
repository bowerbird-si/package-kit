"""`kit readme`: the README's generated sections, between `<!-- kit:<name> -->` and `<!-- /kit:<name> -->`.

Sections: `badges` (the fixed badge row), `parity` (ports), `counts` and `compatibility`. Each is built
from files in the repository, so the README never claims more than the repository shows.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from urllib.parse import quote

from . import parity
from .config import KitToml
from .util import KitError, git

MARKER_RE = re.compile(r"<!-- kit:(?P<name>[a-z-]+) -->\n(?P<body>.*?)<!-- /kit:(?P=name) -->", re.S)
RUST_TEST_RE = re.compile(r"#\[(?:[A-Za-z_][\w]*::)*test(?:\([^)]*\))?\]")
GO_TEST_RE = re.compile(r"(?m)^func (Test|Example)\w*\(")
GO_FUZZ_RE = re.compile(r"(?m)^func Fuzz\w*\(")


def _released(root: Path) -> bool:
    try:
        return bool(git(["tag", "--list", "v[0-9]*", "*/v[0-9]*"], root))
    except KitError:
        return False


def _readme_flags(root: Path) -> dict:
    data = tomllib.loads((root / "kit.toml").read_text())
    return data.get("readme", {})


def _crate_framework(m: dict, top: dict) -> str:
    """The `laravel-rust` requirement in one crate's own manifest (renamed or workspace-inherited), or ""."""
    workspace_deps = top.get("workspace", {}).get("dependencies", {})
    for table in ("dependencies", "build-dependencies"):
        for key, dep in m.get(table, {}).items():
            if isinstance(dep, dict) and dep.get("workspace"):
                inherited = workspace_deps.get(key, {})
                dep = inherited if isinstance(inherited, dict) else {"version": inherited}
            name = dep.get("package", key) if isinstance(dep, dict) else key
            if name != "laravel-rust":
                continue
            version = dep.get("version", "") if isinstance(dep, dict) else dep
            return str(version)
    return ""


def _rust_info(root: Path, cfg: KitToml) -> dict:
    from .oss_check import cargo_manifests, publishable, rust_version, _field
    top, members = cargo_manifests(root)
    crates, frameworks = [], {}
    for _, m in members:
        if not publishable(m):
            continue
        crate = m["package"]["name"]
        crates.append(crate)
        frameworks[crate] = _crate_framework(m, top)
    main = cfg.name if cfg.name in crates else (crates[0] if crates else cfg.name)
    framework = frameworks.get(main) or next((v for v in frameworks.values() if v), "")
    return {"crates": crates, "main": main, "framework": framework, "frameworks": frameworks,
            "toolchain": rust_version(root),
            "license": _field(members[0][1], top, "license") if members else "MIT"}


def _go_info(root: Path) -> dict:
    from .oss_check import go_module, go_version
    text = (root / "go.mod").read_text()
    m = re.search(r"(?m)^\s*(?:require\s+)?go\.laravel\.com\s+(v\S+)", text)
    return {"module": go_module(root), "framework": m.group(1) if m else "", "toolchain": go_version(root)}


def _forbids_unsafe(root: Path, cfg: KitToml) -> bool:
    from .oss_check import Report, check_rust_code
    r = Report()
    check_rust_code(root, cfg, r)
    return not any("unsafe_code" in f.message for f in r.errors)


def badges(root: Path, cfg: KitToml) -> str:
    flags = _readme_flags(root)
    repo = f"bowerbird-si/{cfg.name}"
    row = [f"[![CI](https://github.com/{repo}/actions/workflows/ci.yml/badge.svg?branch=main)]"
           f"(https://github.com/{repo}/actions/workflows/ci.yml)"]
    released = _released(root)
    if cfg.language == "rust":
        info = _rust_info(root, cfg)
        crate = info["main"]
        if released:
            row.append(f"[![crates.io](https://img.shields.io/crates/v/{crate}.svg)](https://crates.io/crates/{crate})")
            row.append(f"[![docs.rs](https://img.shields.io/docsrs/{crate})](https://docs.rs/{crate})")
    else:
        info = _go_info(root)
        if released:
            row.append(f"[![Go reference](https://pkg.go.dev/badge/{info['module']}.svg)]"
                       f"(https://pkg.go.dev/{info['module']})")
    if cfg.is_port and flags.get("parity_badge"):
        url = quote(f"https://oss.bowerbird.si/badges/{cfg.slug}/parity.json", safe="")
        row.append(f"[![PHP parity](https://img.shields.io/endpoint?url={url})]"
                   f"(https://oss.bowerbird.si/{cfg.slug}/#php-parity)")
    tool = info["toolchain"]
    if cfg.language == "rust":
        row.append(f"[![MSRV {tool}](https://img.shields.io/badge/MSRV-{tool}-blue)](#compatibility)")
    else:
        row.append(f"[![Go {tool}](https://img.shields.io/badge/Go-{tool}-blue)](#compatibility)")
    row.append("[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue)](LICENSE)")
    if flags.get("scorecard_badge"):
        row.append(f"[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/{repo}/badge)]"
                   f"(https://scorecard.dev/viewer/?uri=github.com/{repo})")
    elif cfg.language == "rust" and not cfg.security_sensitive and _forbids_unsafe(root, cfg):
        row.append("[![unsafe forbidden](https://img.shields.io/badge/unsafe-forbidden-success)]"
                   "(https://github.com/rust-secure-code/safety-dance/)")
    return "\n".join(row)


def count_values(root: Path, cfg: KitToml) -> tuple[int, int | None, int]:
    """Tests, PHP fixtures (ports, else None) and fuzz targets, counted from the repository's files."""
    from .util import tracked_files
    tests = fuzz = 0
    for rel in tracked_files(root):
        if rel.startswith((".agents/", "target/", "vendor/")) or "/vendor/" in rel:
            continue
        if cfg.language == "rust" and rel.endswith(".rs"):
            text = (root / rel).read_text(errors="replace")
            if rel.startswith("fuzz/fuzz_targets/"):
                fuzz += 1
            else:
                tests += len(RUST_TEST_RE.findall(text))
        elif cfg.language == "go" and rel.endswith("_test.go"):
            text = (root / rel).read_text(errors="replace")
            tests += len(GO_TEST_RE.findall(text))
            fuzz += len(GO_FUZZ_RE.findall(text))
    fixtures = None
    if cfg.is_port and (root / "parity.toml").is_file():
        try:
            fixtures = parity.load(root).fixture_count
        except KitError:
            pass
    return tests, fixtures, fuzz


def counts(root: Path, cfg: KitToml) -> str:
    tests, fixtures, fuzz = count_values(root, cfg)
    parts = [f"{tests:,} tests"]
    if fixtures is not None:
        parts.append(f"{fixtures:,} PHP fixtures")
    if fuzz:
        parts.append(f"{fuzz} fuzz target{'s' if fuzz != 1 else ''}")
    return " · ".join(parts) + " (counted by `kit readme`)"


def compatibility_values(root: Path, cfg: KitToml) -> dict:
    """The framework requirement and the minimum toolchain, per crate (Rust) or for the module (Go)."""
    if cfg.language == "rust":
        info = _rust_info(root, cfg)
        return {"framework": f"laravel-rust {info['framework']}" if info["framework"] else None,
                "frameworks": {c: (f"laravel-rust {v}" if v else None) for c, v in info["frameworks"].items()},
                "toolchain": {"rust": info["toolchain"]}, "artifacts": info["crates"]}
    info = _go_info(root)
    return {"framework": f"go.laravel.com {info['framework']}" if info["framework"] else None,
            "toolchain": {"go": info["toolchain"]}, "artifacts": [info["module"]]}


def compatibility(root: Path, cfg: KitToml) -> str:
    if cfg.language == "rust":
        info = _rust_info(root, cfg)

        def cell(crate: str) -> str:
            version = info["frameworks"].get(crate, "")
            return f"`laravel-rust` {version}" if version else "none"

        return ("| Crate | Framework | MSRV |\n| --- | --- | --- |\n" +
                "\n".join(f"| `{c}` | {cell(c)} | {info['toolchain']} |" for c in info["crates"]))
    info = _go_info(root)
    framework = f"`go.laravel.com` {info['framework']}" if info["framework"] else "none"
    return f"| Module | Framework | Go |\n| --- | --- | --- |\n| `{info['module']}` | {framework} | {info['toolchain']} |"


def generate(root: Path, cfg: KitToml) -> dict[str, str]:
    out = {"badges": badges(root, cfg), "counts": counts(root, cfg), "compatibility": compatibility(root, cfg)}
    if cfg.is_port and (root / "parity.toml").is_file():
        out["parity"] = parity.table(parity.load(root))
    return out


def required(cfg: KitToml) -> set[str]:
    return {"badges", "compatibility"} | ({"parity"} if cfg.is_port else set())


def stale_sections(root: Path, cfg: KitToml) -> list[str]:
    text = (root / "README.md").read_text() if (root / "README.md").is_file() else ""
    present = {m["name"]: m["body"] for m in MARKER_RE.finditer(text)}
    want = generate(root, cfg)
    stale = [name for name in sorted(required(cfg)) if name not in present]
    stale += [name for name, body in present.items() if name in want and body.strip() != want[name].strip()]
    return sorted(set(stale))


def write(root: Path, cfg: KitToml) -> list[str]:
    path = root / "README.md"
    text = path.read_text()
    want = generate(root, cfg)
    changed = []

    def repl(m: re.Match) -> str:
        name = m["name"]
        if name not in want or m["body"].strip() == want[name].strip():
            return m.group(0)
        changed.append(name)
        return f"<!-- kit:{name} -->\n{want[name]}\n<!-- /kit:{name} -->"

    text = MARKER_RE.sub(repl, text)
    missing = required(cfg) - {m["name"] for m in MARKER_RE.finditer(text)}
    if missing:
        raise KitError("README.md lacks the markers for " + ", ".join(sorted(missing)) +
                       ": add `<!-- kit:<name> -->` and `<!-- /kit:<name> -->` where each section goes")
    path.write_text(text)
    return changed
