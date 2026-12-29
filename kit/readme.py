"""`kit readme`: the README's generated sections, between `<!-- kit:<name> -->` and `<!-- /kit:<name> -->`.

Most sections are built from the repository. Related packages use GitHub and the pinned docs catalogue.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from urllib.parse import quote

from . import licences, parity, related
from .config import KitToml
from .util import KitError, git, github_main_url

MARKER_RE = re.compile(r"<!-- kit:(?P<name>[a-z-]+) -->\n(?P<body>.*?)<!-- /kit:(?P=name) -->", re.S)
RELATED_START = "<!-- kit:related -->"
RELATED_END = "<!-- /kit:related -->"
RUST_TEST_RE = re.compile(r"#\[(?:[A-Za-z_][\w]*::)*test(?:\([^)]*\))?\]")
GO_TEST_RE = re.compile(r"(?m)^func (Test|Example)\w*\(")
GO_FUZZ_RE = re.compile(r"(?m)^func Fuzz\w*\(")
CARGO_COMPARATOR = re.compile(
    r"(?P<op>\^|~|>=|<=|>|<|=)?\s*(?P<core>[0-9]+(?:\.[0-9]+){0,2})"
    r"(?:\.[*xX]|-(?P<pre>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z.-]+)?"
)


def _released(root: Path) -> bool:
    """Released, or a release candidate: CHANGELOG.md has a dated `## [X.Y.Z] - YYYY-MM-DD` section.

    Read from the changelog, not from git tags, so the release PR (which adds that section) and the
    tagged commit render the same badges, and shallow clones without tags agree.
    """
    from .stats import latest_release
    return latest_release(root) is not None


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
    from .oss_check import cargo_manifests, publishable, rust_version, rust_lib
    top, members = cargo_manifests(root)
    crates, libraries, frameworks = [], [], {}
    for path, m in members:
        if not publishable(m):
            continue
        crate = m["package"]["name"]
        crates.append(crate)
        if cfg.app and rust_lib(path, m):
            libraries.append(crate)
        frameworks[crate] = _crate_framework(m, top)
    main = cfg.name if cfg.name in crates else (crates[0] if crates else cfg.name)
    framework = frameworks.get(main) or next((v for v in frameworks.values() if v), "")
    return {"crates": crates, "libraries": libraries, "main": main, "framework": framework, "frameworks": frameworks,
            "toolchain": rust_version(root)}


def _rust_licence(root: Path, cfg: KitToml) -> tuple[str | None, list[tuple[str, Path, tuple[str, ...]]]]:
    """Summarise publishable crates without replacing the icon exception's hand-written notices."""
    from .oss_check import _field, cargo_manifests, icon_licence_files, publishable

    top, members = cargo_manifests(root)
    crates = []
    bundled = False
    for path, manifest in members:
        if not publishable(manifest):
            continue
        expression = _field(manifest, top, "license")
        try:
            if notices := icon_licence_files(manifest, top, cfg):
                ids = tuple(Path(file).stem for file in notices[1:] if file != "LICENSES/MIT.txt")
            else:
                ids = licences.rust_licence_ids(expression)
                bundled |= bool(ids)
        except (KitError, ValueError):
            return None, []
        crates.append((manifest["package"]["name"], path.parent.relative_to(root), ids))
    terms = tuple(dict.fromkeys(identifier for _, _, ids in crates for identifier in ids))
    if terms and not bundled:
        return None, []
    return " AND ".join(("MIT", *terms)), crates


def _go_info(root: Path) -> dict:
    from .framework import go_requirement
    from .oss_check import go_module, go_version
    return {"module": go_module(root), "framework": go_requirement(root), "toolchain": go_version(root)}


def _unsafe_evidence(root: Path, cfg: KitToml, main: str) -> str | None:
    """Find a published crate's source evidence first, then its Cargo lint declaration."""
    from .oss_check import (Report, cargo_lints, cargo_manifests, check_rust_code,
                            has_rust_lint_attribute, lint_level, publishable, rust_code_targets)

    # Keep the workspace-wide badge requirement, even though its link shows only one crate.
    report = Report()
    check_rust_code(root, cfg, report)
    if any("unsafe_code" in finding.message for finding in report.errors):
        return None

    top, members = cargo_manifests(root)
    crates = [(path, manifest) for path, manifest in members if publishable(manifest)]
    crates.sort(key=lambda member: member[1]["package"]["name"] != main)
    fallback = None
    for path, manifest in crates:
        targets = rust_code_targets(path, manifest, cfg)
        if not targets:
            continue
        for source, _ in targets:
            if has_rust_lint_attribute(source.read_text(), "unsafe_code", ("forbid",)):
                return source.relative_to(root).as_posix()
        if fallback is None:
            lint_path, lints = cargo_lints(root, path, manifest, top)
            if lint_level(lints.get("rust", {}), "unsafe_code") == "forbid":
                fallback = lint_path.relative_to(root).as_posix()
    return fallback


SHIELDS = "https://img.shields.io"
BADGE_LIMIT = 7
MIT_LICENCE_LINE = "Licence: [MIT](LICENSE)."
STATUS_COLOURS = {"pre-release": "orange", "alpha": "orange", "beta": "yellowgreen", "stable": "brightgreen"}
PARITY_COLOURS = {"full": "brightgreen", "core": "green", "partial": "yellow"}


def _shield_text(text: str) -> str:
    """Escape a label or message for a shields.io static badge path."""
    return quote(text.replace("-", "--").replace("_", "__"), safe="")


def static_badge(label: str, message: str, colour: str, logo: str = "") -> str:
    url = f"{SHIELDS}/badge/{_shield_text(label)}-{_shield_text(message)}-{colour}?style=flat"
    return url + (f"&logo={logo}" if logo else "")


def listed(root: Path) -> bool:
    """Listed on the docs site: [readme] listed (or the older parity_badge) in kit.toml."""
    flags = _readme_flags(root)
    return bool(flags.get("listed") or flags.get("parity_badge"))


def badge_list(root: Path, cfg: KitToml) -> list[tuple[str, str, str, str]]:
    """The badge row as (kind, alt text, image, link), with up to seven signals and a community link.

    Signal order: CI, status, registry, docs, PHP parity, toolchain, licence, unsafe. The signals come
    from the repository at this commit. The static community badge always comes last.
    """
    flags = _readme_flags(root)
    repo = f"bowerbird-si/{cfg.name}"
    released = _released(root)
    row: list[tuple[str, str, str, str]] = [(
        "ci", "CI",
        f"{SHIELDS}/github/actions/workflow/status/{repo}/ci.yml?branch=main&style=flat&logo=githubactions"
        "&logoColor=white&label=CI",
        f"https://github.com/{repo}/actions/workflows/ci.yml")]
    status = cfg.status if cfg.maintenance == "active" else f"{cfg.status} · {cfg.maintenance}"
    colour = STATUS_COLOURS[cfg.status] if cfg.maintenance == "active" else (
        "blue" if cfg.maintenance == "maintenance" else "lightgrey")
    row.append(("status", f"status: {status}", static_badge("status", status, colour), "#status-and-licence"))
    guide = f"https://oss.bowerbird.si/{cfg.slug}/" if listed(root) else github_main_url(repo, "docs/index.md")
    if cfg.language == "rust":
        info = _rust_info(root, cfg)
        crate = cfg.app.bin if cfg.app else info["main"]
        if cfg.independent_crates and released:
            from .stats import crate_releases
            dated = crate_releases(root)
            if crate not in dated:
                crate = next(iter(dated), crate)
        if released:
            row.append(("registry", "crates.io", f"{SHIELDS}/crates/v/{crate}?style=flat&logo=rust&label=crates.io",
                        f"https://crates.io/crates/{crate}"))
            docs = next(iter(info["libraries"]), "") if cfg.app else crate
            if docs:
                row.append(("docs", "docs.rs", f"{SHIELDS}/docsrs/{docs}?style=flat&logo=docsdotrs&label=docs.rs",
                            f"https://docs.rs/{docs}"))
        else:
            row.append(("docs", "docs", static_badge("docs", "guide", "blue", "readthedocs"), guide))
    else:
        info = _go_info(root)
        if released:
            row.append(("registry", "Go reference", static_badge("pkg.go.dev", "reference", "blue", "go"),
                        f"https://pkg.go.dev/{info['module']}"))
        row.append(("docs", "docs", static_badge("docs", "guide", "blue", "readthedocs"), guide))
    if cfg.is_port and (root / "parity.toml").is_file():
        try:
            p = parity.load(root)
            row.append(("parity", f"PHP parity: {p.level}",
                        static_badge("parity", f"{p.level} · {p.fixture_count:,} fixtures",
                                     PARITY_COLOURS[p.level], "php"), "#php-parity"))
        except KitError:
            pass
    tool = info["toolchain"]
    if cfg.language == "rust":
        row.append(("toolchain", f"MSRV {tool}", static_badge("MSRV", tool, "blue", "rust"), "#compatibility"))
    else:
        row.append(("toolchain", f"Go {tool}", static_badge("Go", tool, "blue", "go"), "#compatibility"))
    licence = cfg.license if cfg.language == "go" else _rust_licence(root, cfg)[0]
    if licence:
        link = "LICENSE" if licence == "MIT" else "#status-and-licence"
        row.append(("licence", f"Licence: {licence}", static_badge("licence", licence, "blue"), link))
    if flags.get("scorecard_badge"):
        row.append(("safety", "OpenSSF Scorecard", f"https://api.securityscorecards.dev/projects/github.com/{repo}/badge",
                    f"https://scorecard.dev/viewer/?uri=github.com/{repo}"))
    elif (cfg.language == "rust" and not cfg.security_sensitive
          and (evidence := _unsafe_evidence(root, cfg, info["main"]))):
        row.append(("safety", "unsafe forbidden", static_badge("unsafe", "forbidden", "brightgreen", "rust"),
                    github_main_url(repo, evidence)))
    if len(row) > BADGE_LIMIT and licence == "MIT":
        row = [b for b in row if b[0] != "licence"]  # Licence details are still in the README's last section.
    row = row[:BADGE_LIMIT]
    row.append(("community", "Discord", static_badge("community", "Discord", "5865F2", "discord"),
                "https://bowerbird.si/community"))
    return row


def badges(root: Path, cfg: KitToml) -> str:
    """One line of badges (GitHub renders a line of images as one row)."""
    return " ".join(f"[![{alt}]({img})]({link})" for _, alt, img, link in badge_list(root, cfg))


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


def _semver_key(version: str) -> tuple:
    bare, _, _ = version.partition("+")
    core, _, pre = bare.partition("-")
    identifiers = tuple((0, int(part)) if part.isdigit() else (1, part) for part in pre.split(".")) if pre else ()
    return tuple(map(int, core.split("."))), not pre, identifiers


def _lowest_supported(requirement: str) -> str | None:
    """Derive the lower bound without querying which framework versions were published."""
    bounds = []
    for part in requirement.split(","):
        part = part.strip()
        if part in {"*", "x", "X"}:
            continue
        match = CARGO_COMPARATOR.fullmatch(part)
        if not match:
            return None
        if match["op"] in {"<", "<="}:
            continue
        core = list(map(int, match["core"].split(".")))
        pre = match["pre"]
        if match["op"] == ">":
            if pre:
                pre += ".0"
            else:
                # Cargo compares only the specified components (e.g. >0.2 starts at 0.3.0).
                core[-1] += 1
        core += [0] * (3 - len(core))
        bounds.append(".".join(map(str, core)) + (f"-{pre}" if pre else ""))
    return max(bounds, key=_semver_key, default=None)


def _locked_framework_versions(root: Path) -> list[str]:
    try:
        with (root / "Cargo.lock").open("rb") as lockfile:
            packages = tomllib.load(lockfile).get("package", [])
    except FileNotFoundError:
        return []
    return sorted({p["version"] for p in packages if p["name"] == "laravel-rust"},
                  key=lambda version: (_semver_key(version), version), reverse=True)


def _latest_tested(requirement: str, locked: list[str]) -> str | None:
    from .framework import requirement_matches

    try:
        for version in locked:
            core, stable, _ = _semver_key(version)
            if stable and requirement_matches(requirement, ".".join(map(str, core))):
                return version
    except KitError:
        # The fleet matcher handles stable requirements only.
        pass
    return locked[0] if locked else None


def compatibility(root: Path, cfg: KitToml) -> str:
    columns = "| Framework | Lowest supported | Latest tested |"
    separator = "| --- | --- | --- | --- | --- |"
    if cfg.language == "rust":
        info = _rust_info(root, cfg)
        rows = [f"| Crate {columns} MSRV |", separator]
        locked = _locked_framework_versions(root) if info["framework"] else []
        for crate, requirement in info["frameworks"].items():
            framework, lowest, latest = "none", None, None
            if requirement:
                framework = f"`laravel-rust` {requirement}"
                lowest = _lowest_supported(requirement)
                latest = _latest_tested(requirement, locked)
            rows.append(f"| `{crate}` | {framework} | {lowest or '—'} | {latest or '—'} | {info['toolchain']} |")
        return "\n".join(rows)
    info = _go_info(root)
    version = info["framework"]
    framework = f"`go.laravel.com` {version}" if version else "none"
    version = version or "—"
    return (f"| Module {columns} Go |\n{separator}\n"
            f"| `{info['module']}` | {framework} | {version} | {version} | {info['toolchain']} |")


def install(root: Path, cfg: KitToml) -> str:
    from .stats import latest_release
    app = cfg.app
    lines = [f"- Install from crates.io with `cargo install --locked {app.bin}`."]
    if app.binaries:
        lines.append(f"- Download an archive for your platform from [GitHub Releases]"
                     f"(https://github.com/bowerbird-si/{cfg.name}/releases).")
    if app.image:
        release = latest_release(root)
        version = release["version"] if release else "<version>"
        lines.append(f"- Run the image with `docker run ghcr.io/bowerbird-si/{cfg.name}:{version}`.")
    return "\n".join(lines)


def package_readme(root: Path) -> Path:
    path = root / "README.md"
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise KitError("README.md must be a regular file inside the package, not a symlink")
    return path


def add_app_install(root: Path, cfg: KitToml) -> bool:
    """Insert the app install block without replacing the existing README or its examples."""
    from .oss_check import _strip_code

    path = package_readme(root)
    if not path.is_file():
        return False
    text = path.read_text()
    start, end = "<!-- kit:install -->", "<!-- /kit:install -->"
    if start in text or end in text:
        if (text.count(start) != 1 or text.count(end) != 1
                or not any(m["name"] == "install" for m in MARKER_RE.finditer(text))):
            raise KitError(f"README.md has an invalid install marker pair. Repair it so {start} and {end} occur "
                           "once in order, or remove the stray markers before upgrading.")
        return False
    lines = text.splitlines(keepends=True)
    headings = [(i, line) for i, line in enumerate(_strip_code(text).splitlines()) if line.startswith("## ")]
    block = f"{start}\n{install(root, cfg)}\n{end}"
    existing = next((i + 1 for i, line in headings if line.rstrip() == "## Install"), None)
    if existing is None:
        index = headings[0][0] if headings else len(lines)
        block = "## Install\n\n" + block
    else:
        index = existing
    before = "".join(lines[:index]).rstrip("\n")
    after = "".join(lines[index:]).lstrip("\n")
    path.write_text((before + "\n\n" if before else "") + block + ("\n\n" + after if after else "\n"))
    return True


def with_related_markers(text: str) -> str:
    """Insert an empty generated section before Contributing without rewriting existing content."""
    from .oss_check import _strip_code

    if RELATED_START in text or RELATED_END in text:
        if (text.count(RELATED_START) != 1 or text.count(RELATED_END) != 1
                or not any(m["name"] == "related" for m in MARKER_RE.finditer(text))):
            raise KitError("README.md has an invalid related marker pair. Repair it so "
                           f"{RELATED_START} and {RELATED_END} occur once in order.")
        return text
    lines = text.splitlines(keepends=True)
    index = next((i for i, line in enumerate(_strip_code(text).splitlines())
                  if line.rstrip() == "## Contributing"), len(lines))
    before = "".join(lines[:index])
    if before and not before.endswith("\n\n"):
        before += "\n" if before.endswith("\n") else "\n\n"
    return before + f"{RELATED_START}\n{RELATED_END}\n" + (
        "\n" + "".join(lines[index:]) if index < len(lines) else "")


def generate(root: Path, cfg: KitToml) -> dict[str, str]:
    repo = f"bowerbird-si/{cfg.name}"
    out = {"badges": badges(root, cfg), "counts": counts(root, cfg), "compatibility": compatibility(root, cfg)}
    licence, crates = (cfg.license, []) if cfg.language == "go" else _rust_licence(root, cfg)
    if licence == "MIT":
        out["licence"] = MIT_LICENCE_LINE
    elif licence:
        out["licence"] = f"Licence: `{licence}`. See the [MIT licence](LICENSE)."

        def notices(path: Path) -> str:
            notice = (path / "NOTICE").as_posix()
            texts = (path / "LICENSES").as_posix() + "/"
            if cfg.language == "rust":
                # Every crate gets the same README, even when it ships only its own notices.
                notice = github_main_url(repo, notice)
                texts = github_main_url(repo, texts, directory=True)
            return f"[NOTICE]({notice}) and [LICENSES/]({texts})"

        if len(crates) <= 1:
            out["licence"] += f" See {notices(crates[0][1] if crates else Path('.'))} for third-party licences."
        else:
            out["licence"] += "\n\n" + "\n".join(
                f"- `{name}`: `{' AND '.join(('MIT', *ids))}`"
                + (f". See {notices(path)} for third-party licences." if ids else ".")
                for name, path, ids in crates
            )
    if cfg.is_port and (root / "parity.toml").is_file():
        out["parity"] = parity.table(parity.load(root), repo)
    if cfg.app:
        out["install"] = install(root, cfg)
    return out


def required(cfg: KitToml, generated: dict[str, str]) -> set[str]:
    return {"badges", "compatibility", "related"} | ({"parity"} if cfg.is_port else set()) | (
        {"licence"} if generated.get("licence") not in (None, MIT_LICENCE_LINE) else set()
    ) | ({"install"} if cfg.app else set())


def _with_disclaimer(text: str, *, readme: bool = False) -> str:
    from .oss_check import DISCLAIMER, _strip_code

    if DISCLAIMER in _strip_code(text):
        return text
    # Keep badges directly under the README title. Insert after the first prose
    # paragraph, before the next section, table or other block.
    badge = next((m for m in MARKER_RE.finditer(text) if m["name"] == "badges"), None) if readme else None
    start = badge.end() if badge else 0
    if not badge:
        for index, line in enumerate(_strip_code(text).splitlines()):
            if line.startswith("# "):
                start = len("".join(text.splitlines(keepends=True)[:index + 1]))
                break
    rest = text[start:].lstrip("\n")
    intro_end = 0
    for line in rest.splitlines(keepends=True):
        if not line.strip() or line.lstrip().startswith(("#", "|", "```", "~~~", "<!--", ">", "- ", "* ")):
            break
        intro_end += len(line)
    if intro_end:
        start = len(text) - len(rest) + intro_end
    before, after = text[:start].rstrip(), text[start:].lstrip("\n")
    return (before + "\n\n" if before else "") + DISCLAIMER + ("\n\n" + after if after else "\n")


def crate_disclaimer_edits(root: Path, cfg: KitToml) -> list[str]:
    from .oss_check import cargo_manifests, crate_disclaimer_edit, publishable

    if not cfg.laravel or cfg.language != "rust":
        return []
    top, members = cargo_manifests(root)
    edits = set()
    for path, manifest in members:
        if publishable(manifest) and (edit := crate_disclaimer_edit(manifest, top)):
            table, desc = edit
            target = "Cargo.toml" if table == "workspace.package" else path.relative_to(root).as_posix()
            edits.add(f'{target} [{table}]: set description = {json.dumps(desc, ensure_ascii=False)}')
    return sorted(edits)


def stale_sections(root: Path, cfg: KitToml, *, network: bool = False) -> list[str]:
    path = package_readme(root)
    text = path.read_text() if path.is_file() else ""
    present = {m["name"]: m["body"] for m in MARKER_RE.finditer(text)}
    want = generate(root, cfg)
    try:
        want["related"] = related.body(root, cfg, network=network)
    except related.Unavailable:
        if network:
            raise
        # The offline check can compare this section only if the network data has been cached.
    stale = [name for name in sorted(required(cfg, want)) if name not in present]
    stale += [name for name, body in present.items() if name in want and body.strip() != want[name].strip()]
    if text.count(RELATED_START) != 1 or text.count(RELATED_END) != 1:
        stale.append("related")
    return sorted(set(stale))


def _add_licence(text: str, line: str) -> str:
    block = f"<!-- kit:licence -->\n{line}\n<!-- /kit:licence -->"
    heading = "## Status and licence"
    status = re.search(rf"(?m)^{heading}[ \t]*$", text)
    if not status:
        return text.rstrip() + f"\n\n{heading}\n\n{block}\n"
    start = status.end()
    following = text[start:].lstrip("\n")
    # Replace the old scaffold sentence but keep custom text (including data notices).
    legacy = re.match(r"(Maintenance status: [^\n]+?\.) MIT licensed, see \[LICENSE\]\(LICENSE\)\.(?=\n|\Z)", following)
    if legacy:
        tail = following[legacy.end():]
        return text[:start] + f"\n\n{legacy[1]}\n\n{block}" + tail
    return text[:start] + f"\n\n{block}\n\n" + following


def write(root: Path, cfg: KitToml, *, network: bool = False) -> list[str]:
    path = package_readme(root)
    text = path.read_text()
    marked = with_related_markers(text)
    changed = ["related"] if marked != text else []
    want = generate(root, cfg)
    if network:
        try:
            want["related"] = related.body(root, cfg, network=True)
        except related.Unavailable as error:
            print(f"! Related packages left unchanged: {error}")

    def repl(m: re.Match) -> str:
        name = m["name"]
        if name not in want or m["body"].strip() == want[name].strip():
            return m.group(0)
        if name not in changed:
            changed.append(name)
        body = want[name] + "\n" if want[name] else ""
        return f"<!-- kit:{name} -->\n{body}<!-- /kit:{name} -->"

    text = MARKER_RE.sub(repl, marked)
    missing = required(cfg, want) - {m["name"] for m in MARKER_RE.finditer(text)}
    if "licence" in missing:
        text = _add_licence(text, want["licence"])
        changed.append("licence")
        missing.remove("licence")
    if missing:
        raise KitError("README.md lacks the markers for " + ", ".join(sorted(missing)) +
                       ": add `<!-- kit:<name> -->` and `<!-- /kit:<name> -->` where each section goes")
    if cfg.laravel:
        synced = _with_disclaimer(text, readme=True)
        if synced != text:
            changed.append("README.md Laravel disclaimer")
            text = synced
        index = root / "docs/index.md"
        if index.is_file():
            index_text = index.read_text()
            synced = _with_disclaimer(index_text)
            if synced != index_text:
                index.write_text(synced)
                changed.append("docs/index.md Laravel disclaimer")
    path.write_text(text)
    return changed
