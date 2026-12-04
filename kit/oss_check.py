"""`oss-check` v0.1: the checks for problems that have already bitten, run by `kit oss-check` and `kit ci`.

Each finding names its rule, so a failure points at the standard it enforces. Errors fail the run;
warnings are printed. Network checks (the docs site's validator, the GitHub repository metadata, the
packaged archive) run when `--network` is on, which `kit ci` sets in CI.
"""

from __future__ import annotations

import fnmatch
import glob
import json
import os
import re
import subprocess
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import config, names, parity
from .util import KIT_ROOT, KitError, git, kit_commit, tracked_files

DISCLAIMER = "Community package, not affiliated with Laravel."
TRUST_LINE = "Used in production across multiple projects"
BANNED_WORDS = [
    "blazing", "blazingly", "seamless", "seamlessly", "robust", "comprehensive", "powerful", "leverage",
    "leverages", "leveraging", "effortless", "effortlessly", "cutting-edge", "state-of-the-art", "game-changer",
    "game-changing", "supercharge", "supercharged", "revolutionary", "world-class", "best-in-class",
    "lightning-fast", "next-generation", "unleash", "elevate", "delve",
]
BANNED_RE = re.compile(r"(?<![\w-])(" + "|".join(re.escape(w) for w in BANNED_WORDS) + r")(?![\w-])", re.I)
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
RETINA_ASSET_RE = re.compile(r"[1-9][0-9]*x\.(?:png|svg|jpe?g|gif|webp)", re.I)
MAX_PRIVACY_BYTES = 2_000_000
MAILTO_RE = re.compile(r"mailto:", re.I)
# Addresses that are placeholders by definition (RFC 2606 and 6761), not anyone's address.
PLACEHOLDER_DOMAINS = ("example.com", "example.org", "example.net", "example", "test", "invalid", "localhost")
BOWERBIRD_RE = re.compile(r"\bBowerbird\b(?!\s+SI\b)(?!-si\b)", re.I)
USES_RE = re.compile(r"^\s*(?:-\s+)?uses:\s*['\"]?([^'\"\s#]+)['\"]?\s*(#.*)?$")
FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
LINK_TARGET_RE = re.compile(
    r"\]\((?:[^()\n]|\([^()\n]*\))*\)|^ {0,3}\[[^\]\n]+\]:\s*\S+|https?://[^\s<>]+"
)
UTM_RE = re.compile(r"[?&]utm_", re.I)
TEXT_SUFFIXES = {".md", ".txt", ".toml", ".rs", ".go", ".yml", ".yaml", ".json", ".html", ".sh", ".py", ".php",
                 ".mod", ".cfg", ".ini", ".j2", ".jinja", ".svg", ""}
# Third-party text: notices, lock files, vendored code and generated fixtures keep upstream names as written.
THIRD_PARTY = [
    "NOTICE", "NOTICE.*", "CREDITS.md", "LICENSE-*", "LICENSES/**", "**/LICENSE", "**/NOTICE", "*.lock",
    "**/*.lock", "go.sum", "**/go.sum", "**/vendor/**", "third_party/**", "conformance/**/expected/**",
    "conformance/**/fixtures/**", "conformance/fixtures/**", "conformance/expected/**", "testdata/**",
    "**/testdata/**", ".agents/skills/**",
]
REQUIRED_TOPICS = {"rust": {"laravel", "rust", "laravel-rust"}, "go": {"laravel", "go", "laravel-go"}}
DOCS_REPO = "bowerbird-si/docs"
# The docs site's validator, at a pinned commit, so a package that passes here publishes there.
DOCS_PIN = "f0c73c6048693c6d08eb285302e93a75c168d1a6"
AI_TOOLS = r"claude|anthropic|codex|openai|chatgpt|gpt-?\d|copilot|cursor|gemini|grok|devin|aider|windsurf|" \
    r"codeium|tabnine|amazon q|jules|kiro|sourcegraph|cody"
# A Co-authored-by trailer naming an AI tool or an AI vendor's address.
AI_TRAILER_RE = re.compile(rf"^\s*co-authored-by:.*({AI_TOOLS})", re.I)
GENERATED_WITH_RE = re.compile(rf"generated (with|by)\b.*({AI_TOOLS})", re.I)
BADGE_RE = re.compile(r"\[!\[([^\]]*)\]\(([^)\s]+)\)\]\(([^)\s]+)\)")


@dataclass
class Finding:
    rule: str
    message: str
    where: str = ""
    warning: bool = False

    def __str__(self) -> str:
        mark = "!" if self.warning else "✗"
        where = f"{self.where}: " if self.where else ""
        return f"{mark} [{self.rule}] {where}{self.message}"


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)

    def error(self, rule: str, message: str, where: str = "") -> None:
        self.findings.append(Finding(rule, message, where))

    def warn(self, rule: str, message: str, where: str = "") -> None:
        self.findings.append(Finding(rule, message, where, warning=True))

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if not f.warning]


def _matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch("/" + path, "*/" + p) for p in patterns)


def _text(root: Path, rel: str) -> str | None:
    path = root / rel
    if path.suffix.lower() not in TEXT_SUFFIXES and path.name not in {"LICENSE", "NOTICE", "Makefile"}:
        return None
    try:
        with path.open("rb") as source:
            data = source.read(MAX_PRIVACY_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_PRIVACY_BYTES or b"\0" in data:
        return None
    return data.decode("utf-8", errors="replace")


def _strip_code(markdown: str) -> str:
    """Markdown without fenced code blocks and inline code, keeping line numbers."""
    out, fence = [], ""
    for line in markdown.splitlines():
        match = FENCE_RE.match(line)
        if fence:
            if match:
                marker, tail = match.groups()
                if marker[0] == fence[0] and len(marker) >= len(fence) and not tail.strip():
                    fence = ""
            out.append("")
        elif match and (match[1][0] == "~" or "`" not in match[2]):
            fence = match[1]
            out.append("")
        else:
            out.append(INLINE_CODE_RE.sub(" ", line))
    return "\n".join(out)


# ---------------------------------------------------------------------------------------------------------------
# Cargo and Go metadata


def cargo_manifests(root: Path) -> tuple[dict, list[tuple[Path, dict]]]:
    """The root manifest and every member manifest of the workspace."""
    top = tomllib.loads((root / "Cargo.toml").read_text())
    members: list[tuple[Path, dict]] = []
    if "package" in top:
        members.append((root / "Cargo.toml", top))
    for pattern in top.get("workspace", {}).get("members", []):
        for d in sorted(glob.glob(str(root / pattern))):
            manifest = Path(d) / "Cargo.toml"
            if manifest.is_file():
                members.append((manifest, tomllib.loads(manifest.read_text())))
    return top, members


def _field(manifest: dict, top: dict, key: str):
    value = manifest.get("package", {}).get(key)
    if isinstance(value, dict) and value.get("workspace"):
        return top.get("workspace", {}).get("package", {}).get(key)
    return value


def publishable(manifest: dict) -> bool:
    return manifest.get("package", {}).get("publish", True) is not False


def rust_version(root: Path) -> str:
    top, members = cargo_manifests(root)
    for _, m in members:
        v = _field(m, top, "rust-version")
        if v:
            return str(v)
    return ""


def go_version(root: Path) -> str:
    m = re.search(r"(?m)^go[ \t]+(\d+\.\d+(?:\.\d+)?)[ \t]*(?://[^\n]*)?$", (root / "go.mod").read_text())
    return m.group(1) if m else ""


def go_module(root: Path) -> str:
    m = re.search(r"(?m)^module\s+(\S+)", (root / "go.mod").read_text())
    return m.group(1) if m else ""


def main_crate(root: Path, cfg: config.KitToml) -> str:
    top, members = cargo_manifests(root)
    names_ = [m["package"]["name"] for _, m in members if publishable(m)]
    return cfg.name if cfg.name in names_ else (names_[0] if names_ else cfg.name)


# ---------------------------------------------------------------------------------------------------------------
# The checks


def check_licence(root: Path, cfg: config.KitToml, r: Report, network: bool) -> None:
    lic = root / "LICENSE"
    if not lic.is_file():
        r.error("licence", "LICENSE is missing (MIT, Copyright (c) <year> Bowerbird SI)")
    else:
        text = lic.read_text()
        if "MIT License" not in text or "Permission is hereby granted, free of charge" not in text:
            r.error("licence", "LICENSE must be the MIT licence", "LICENSE")
        if not re.search(r"(?m)^Copyright \(c\) \d{4}(?:-\d{4})? Bowerbird SI[ \t]*$", text):
            r.error("licence", "the copyright line must read `Copyright (c) <year> Bowerbird SI`", "LICENSE")
    if cfg.language == "rust":
        top, members = cargo_manifests(root)
        for path, m in members:
            if not publishable(m):
                continue
            rel = path.relative_to(root).as_posix()
            if _field(m, top, "license") != "MIT":
                r.error("licence", 'license = "MIT" is required', rel)
            authors = _field(m, top, "authors") or []
            if authors and authors != ["Bowerbird SI"]:
                r.error("licence", 'authors must be ["Bowerbird SI"] or left out', rel)
            if network:
                name = m["package"]["name"]
                result = subprocess.run(["cargo", "package", "--list", "--allow-dirty", "-p", name], cwd=root,
                                        capture_output=True, text=True)
                if result.returncode != 0:
                    r.error("archive", f"cargo package --list failed: {result.stderr.strip()[-400:]}", rel)
                    continue
                files = set(result.stdout.split())
                for needed in ("LICENSE", "README.md"):
                    if needed not in files:
                        r.error("archive", f"the packaged crate lacks {needed} (set `include` or copy it into "
                                           "the crate folder)", rel)
                if (root / "NOTICE").is_file() and "NOTICE" not in files:
                    r.error("archive", "the packaged crate lacks NOTICE", rel)
    else:
        if not (root / "go.mod").is_file():
            r.error("licence", "go.mod is missing")
        # The module zip holds every file under the module root; LICENSE at the root is what pkg.go.dev reads.


def check_privacy(root: Path, cfg: config.KitToml, r: Report, files: list[str]) -> None:
    third_party = THIRD_PARTY + cfg.third_party
    allowed = set(cfg.allow_emails)
    for rel in files:
        if _matches(rel, third_party):
            continue
        text = _text(root, rel)
        if text is None:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if MAILTO_RE.search(line):
                r.error("privacy", "a mailto: link (people reach maintainers through GitHub)", f"{rel}:{number}")
            for email in EMAIL_RE.findall(line):
                domain = email.split("@", 1)[1].lower()
                if email in allowed or any(
                    domain == placeholder or domain.endswith("." + placeholder)
                    for placeholder in PLACEHOLDER_DOMAINS
                ):
                    continue
                if RETINA_ASSET_RE.fullmatch(domain):
                    continue  # retina asset names such as logo@2x.png
                r.error("privacy", "an email address in publisher copy", f"{rel}:{number}")
            if names.contains(line):
                r.error("privacy", "a blocked personal name", f"{rel}:{number}")


def check_commits(root: Path, r: Report, rev_range: str) -> None:
    """Blocked names in commit authors, committers and messages. Contributors' own identities are fine."""
    try:
        log = git(["log", "--format=%H%x1f%an%x1f%cn%x1f%B%x1e", rev_range], root)
    except KitError:
        r.warn("commits", f"could not read the commits in {rev_range}")
        return
    for entry in log.split("\x1e"):
        parts = entry.strip().split("\x1f")
        if len(parts) < 4:
            continue
        sha, author, committer, message = parts
        if names.contains(" ".join((author, committer, message))):
            r.error("commits", "a blocked personal name in the author, committer or message", sha[:12])
        for line in message.splitlines():
            if AI_TRAILER_RE.search(line):
                r.error("commits", f"an AI co-author trailer ({line.strip()[:80]}); commits carry no AI attribution",
                        sha[:12])
            elif GENERATED_WITH_RE.search(line):
                r.error("commits", f"a \"Generated with\" line ({line.strip()[:80]}); commits carry no AI "
                                   "attribution", sha[:12])


def check_wording(root: Path, cfg: config.KitToml, r: Report) -> None:
    readme = root / "README.md"
    if not readme.is_file():
        r.error("readme", "README.md is missing")
        return
    text = readme.read_text()
    if (TRUST_LINE in text) != cfg.trust_line:
        if cfg.trust_line:
            r.error("wording", "trust_line = true in kit.toml, but the README lacks the trust line", "README.md")
        else:
            r.error("wording", "the trust line is opt-in: set trust_line = true in kit.toml only when it is true",
                    "README.md")
    md_files = ["README.md"] + sorted(p.relative_to(root).as_posix() for p in (root / "docs").glob("*.md")
                                      if not p.name.startswith(("_", ".")))
    for rel in md_files:
        body = _strip_code(text if rel == "README.md" else (root / rel).read_text())
        if rel in {"README.md", "docs/index.md"} and cfg.laravel and DISCLAIMER not in body:
            label = "README" if rel == "README.md" else "docs index"
            r.error("wording", f'the {label} must say "{DISCLAIMER}"', rel)
        for number, line in enumerate(body.splitlines(), 1):
            if line.lstrip().startswith(">"):
                continue
            targets = LINK_TARGET_RE.findall(line)
            prose = LINK_TARGET_RE.sub(" ", line)
            for m in BANNED_RE.finditer(prose):
                r.error("voice", f"banned word {m.group(1)!r}: say what it does instead", f"{rel}:{number}")
            if line.lstrip().startswith("#") and EMOJI_RE.search(prose):
                r.error("voice", "no emoji in headings", f"{rel}:{number}")
            if not cfg.used_in_bowerbird and BOWERBIRD_RE.search(prose):
                r.error("wording", "name Bowerbird only when Bowerbird runs the package (used_in_bowerbird)",
                        f"{rel}:{number}")
            if any(UTM_RE.search(target) for target in targets):
                r.error("wording", "no UTM parameters in links", f"{rel}:{number}")


def check_manifest_metadata(root: Path, cfg: config.KitToml, r: Report) -> None:
    if cfg.language != "rust":
        return
    top, members = cargo_manifests(root)
    want = {
        "homepage": f"https://oss.bowerbird.si/{cfg.slug}/",
        "repository": f"https://github.com/bowerbird-si/{cfg.name}",
    }
    for path, m in members:
        if not publishable(m):
            continue
        rel = path.relative_to(root).as_posix()
        crate = m["package"]["name"]
        for key, value in {**want, "documentation": f"https://docs.rs/{crate}"}.items():
            got = _field(m, top, key)
            if got != value:
                r.error("metadata", f'{key} = "{value}" (found {got!r})', rel)
        for key in ("description", "readme", "keywords", "categories", "rust-version"):
            if not _field(m, top, key):
                r.error("metadata", f"`{key}` is required for a published crate", rel)
        desc = _field(m, top, "description") or ""
        if cfg.laravel and not desc.endswith(DISCLAIMER):
            r.error("wording", 'the description must end with "Community package, not affiliated with Laravel."',
                    rel)


def check_rust_code(root: Path, cfg: config.KitToml, r: Report) -> None:
    if cfg.language != "rust":
        return
    top, members = cargo_manifests(root)
    workspace_lints = top.get("workspace", {}).get("lints", {})

    def level(table: dict, name: str) -> str:
        value = table.get(name)
        return value.get("level", "") if isinstance(value, dict) else (value or "")

    checked_clippy = set()
    for path, manifest in members:
        lib = path.parent / manifest.get("lib", {}).get("path", "src/lib.rs")
        if not lib.is_file():
            continue
        rel = lib.relative_to(root).as_posix()
        lint_path = path.relative_to(root).as_posix()
        lints = manifest.get("lints", {})
        if lints.get("workspace") is True:
            lints = workspace_lints
            lint_path = "Cargo.toml"
        rust_lints = lints.get("rust", {})
        clippy = lints.get("clippy", {})
        head = lib.read_text()
        for lint, levels in (("unsafe_code", ("forbid",)), ("missing_docs", ("deny", "forbid"))):
            attr = rf"(?m)^[ \t]*#!\[\s*(?:{'|'.join(levels)})\s*\(\s*{lint}\s*\)\s*\]"
            if level(rust_lints, lint) not in levels and not re.search(attr, head):
                r.error("code", f'#![{levels[0]}({lint})] or {lint} = "{levels[0]}" in the crate\'s Cargo lints', rel)
        if lint_path not in checked_clippy:
            for lint in ("unwrap_used", "expect_used"):
                if level(clippy, lint) not in {"deny", "forbid"}:
                    r.error("code", f'{lint} = "deny" in the crate\'s Clippy lints (tests may unwrap; see clippy.toml)',
                            lint_path)
            checked_clippy.add(lint_path)


def _workflow_events(lines: list[str]) -> set[str]:
    """Read the scalar, flow-list and block forms of the top-level GitHub Actions `on` key."""
    lines = [re.split(r"\s+#", line, maxsplit=1)[0].rstrip() for line in lines]
    for index, line in enumerate(lines):
        on = re.match(r"""^(?:on|'on'|"on")\s*:\s*(.*)$""", line)
        if not on:
            continue
        value = on[1]
        if value.startswith("[") and value.endswith("]"):
            return {item.strip().strip("'\"") for item in value[1:-1].split(",")}
        if value:
            return {value.strip("'\"")}
        events = set()
        event_indent = None
        for line in lines[index + 1:]:
            item = line.lstrip()
            if not item or item.startswith("#"):
                continue
            indent = len(line) - len(item)
            if not indent and not item.startswith("- "):
                break
            if event_indent is None:
                event_indent = indent
            if indent == event_indent:
                key = re.fullmatch(r"-\s+(.+)", item) or re.match(r"""([^:]+)\s*:""", item)
                if key:
                    events.add(key[1].strip().strip("'\""))
        return events
    return set()


def check_workflows(root: Path, cfg: config.KitToml, r: Report) -> None:
    wf_dir = root / ".github" / "workflows"
    for bot in (".github/renovate.json", "renovate.json", ".renovaterc", ".renovaterc.json",
                ".github/dependabot.yml", ".github/dependabot.yaml"):
        if (root / bot).exists():
            r.error("workflows", "no dependency bots in packages (no CI storms); dependencies move when the "
                                 "package is next worked on", bot)
    if not wf_dir.is_dir():
        r.error("workflows", ".github/workflows/ci.yml is missing (the thin wrapper around the kit)")
        return
    kit_uses = []
    for wf in sorted(wf_dir.glob("*.y*ml")):
        rel = wf.relative_to(root).as_posix()
        text = wf.read_text()
        lines = text.splitlines()
        events = _workflow_events(lines)
        if not re.search(r"""(?m)^(?:permissions|'permissions'|"permissions")\s*:""", text):
            r.error("workflows", "set top-level `permissions:` explicitly", rel)
        if "schedule" in events:
            r.error("workflows", "no scheduled workflows in packages; the kit's central daily run covers them", rel)
        if "pull_request_target" in events:
            r.error("workflows", "pull_request_target is not allowed", rel)
        if re.search(r"""(?m)^\s*(?:secrets|'secrets'|"secrets")\s*:\s*(?:inherit|'inherit'|"inherit")\s*(?:#.*)?$""", text):
            r.error("workflows", "secrets: inherit is not allowed", rel)
        expressions = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
        if "pull_request" in events and re.search(r"\$\{\{[^}]*\bsecrets\s*[.\[]", expressions, re.I):
            r.error("workflows", "no secrets in workflows that run on pull requests", rel)
        for number, line in enumerate(lines, 1):
            m = USES_RE.match(line)
            if not m:
                continue
            ref = m.group(1)
            if ref.startswith("./") or ref.startswith("docker://"):
                continue
            target, _, version = ref.partition("@")
            if not re.fullmatch(r"[0-9a-f]{40}", version):
                r.error("workflows", f"pin {target} by full commit SHA", f"{rel}:{number}")
            elif not (m.group(2) or "").lstrip("#").strip():
                r.error("workflows", f"add the version as a comment after the SHA of {target}", f"{rel}:{number}")
            if target.startswith("bowerbird-si/package-kit/"):
                kit_uses.append((version, f"{rel}:{number}"))
    if not kit_uses:
        r.error("workflows", "no workflow calls the kit (bowerbird-si/package-kit/.github/workflows/package.yml)")
    for version, where in kit_uses:
        if version != cfg.kit_commit:
            r.error("pin", f"the workflow pins the kit at {version[:12]} but kit.toml pins {cfg.kit_commit[:12]}; "
                           "run `kit upgrade`", where)


def check_agents(root: Path, cfg: config.KitToml, r: Report) -> None:
    claude = root / "CLAUDE.md"
    if not claude.is_file() or claude.read_text().strip() != "@AGENTS.md":
        r.error("agents", "CLAUDE.md must contain only `@AGENTS.md`", "CLAUDE.md")
    if not (root / "AGENTS.md").is_file():
        r.error("agents", "AGENTS.md is missing")
    settings = root / ".claude" / "settings.json"
    try:
        attribution = json.loads(settings.read_text()).get("attribution", {})
    except (OSError, ValueError, AttributeError):
        attribution = None
    if not isinstance(attribution, dict) or attribution.get("commit") != "" or attribution.get("pr") != "":
        r.error("agents", '.claude/settings.json must turn AI attribution off: {"attribution": {"commit": "", '
                          '"pr": ""}}', ".claude/settings.json")
    link = root / ".claude" / "skills"
    if not link.is_symlink() or os.readlink(link) != "../.agents/skills" or not link.is_dir():
        r.error("agents", ".claude/skills must be a symlink to ../.agents/skills", ".claude/skills")
    for f in ("CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md", "CODE_OF_CONDUCT.md",
              ".github/pull_request_template.md", ".github/ISSUE_TEMPLATE/config.yml"):
        if not (root / f).is_file():
            r.error("layout", f"{f} is missing")
    if not (root / "docs" / "index.md").is_file():
        r.error("layout", "docs/index.md is missing")
    if cfg.kind == "original" and not (root / "design").is_dir():
        r.error("layout", "original packages keep their spec and decisions in design/")
    if cfg.security_sensitive and not (root / "design" / "threat-model.md").is_file():
        r.warn("security", "security-sensitive packages need design/threat-model.md before a release")


def check_vendored(root: Path, cfg: config.KitToml, r: Report) -> None:
    """The vendored skills equal the kit's skills at the pinned commit (not the latest kit)."""
    pinned = cfg.kit_commit
    running = kit_commit()
    expected: dict[str, bytes] = {}
    if running == pinned:
        base = KIT_ROOT / "skills"
        for p in sorted(base.rglob("*")):
            if p.is_file():
                expected[p.relative_to(base).as_posix()] = p.read_bytes()
    else:
        try:
            listing = git(["ls-tree", "-r", "--name-only", pinned, "--", "skills"], KIT_ROOT)
        except KitError:
            r.error("pin", f"the running kit ({running[:12] or 'unknown'}) does not have the pinned commit "
                           f"{pinned[:12]}; run scripts/kit, which uses the pinned kit")
            return
        for rel in listing.splitlines():
            out = subprocess.run(["git", "show", f"{pinned}:{rel}"], cwd=KIT_ROOT, capture_output=True)
            expected[rel.removeprefix("skills/")] = out.stdout
    target = root / ".agents" / "skills"
    kit_skills = {k.split("/", 1)[0] for k in expected}
    for rel, data in expected.items():
        path = target / rel
        if not path.is_file():
            r.error("skills", f".agents/skills/{rel} is missing; run `kit upgrade`")
        elif path.read_bytes() != data:
            r.error("skills", f".agents/skills/{rel} differs from the pinned kit; vendored skills are never "
                              "edited in place (run `kit upgrade`)")
    if target.is_dir():
        for skill in sorted(kit_skills):
            for p in sorted((target / skill).rglob("*")):
                if p.is_file() and p.relative_to(target).as_posix() not in expected:
                    r.error("skills", f".agents/skills/{p.relative_to(target).as_posix()} is not in the pinned kit")


def check_parity(root: Path, cfg: config.KitToml, r: Report) -> None:
    present = (root / "parity.toml").is_file()
    if cfg.kind == "original":
        if present:
            r.error("parity", "parity.toml is for ports; set kind = \"port\" in kit.toml or remove it")
        return
    try:
        p = parity.load(root)
    except KitError as error:
        r.error("parity", str(error))
        return
    for problem in parity.validate(p):
        r.error("parity", problem, "parity.toml")


def classify_badge(img: str, link: str) -> str:
    if "/actions/workflows/" in img and "/badge.svg" in img:
        return "ci"
    if "img.shields.io/crates/v/" in img or "pkg.go.dev/badge/" in img:
        return "registry"
    if "img.shields.io/docsrs/" in img or "docs.rs/" in img:
        return "docs"
    if "img.shields.io/endpoint" in img and "parity.json" in img:
        return "parity"
    if re.search(r"img\.shields\.io/badge/(MSRV|rustc|Go)-", img, re.I):
        return "toolchain"
    if re.search(r"img\.shields\.io/badge/licen[cs]e-MIT", img, re.I):
        return "licence"
    if re.search(r"img\.shields\.io/badge/unsafe-forbidden", img, re.I) or "securityscorecards.dev" in img:
        return "safety"
    return "unknown"


def _readme_flag(root: Path, key: str) -> bool:
    return bool(tomllib.loads((root / "kit.toml").read_text()).get("readme", {}).get(key))


BADGE_ORDER = ["ci", "registry", "docs", "parity", "toolchain", "licence", "safety"]


def check_badges(root: Path, cfg: config.KitToml, r: Report) -> None:
    readme = root / "README.md"
    if not readme.is_file():
        return
    lines = readme.read_text().splitlines()
    try:
        title = next(i for i, line in enumerate(lines) if line.startswith("# "))
    except StopIteration:
        r.error("readme", "the README starts with `# <package name>`", "README.md")
        return
    block = []
    for line in lines[title + 1:]:
        if line.strip().startswith("<!--") and line.strip().endswith("-->"):
            continue  # the kit:badges markers
        if not line.strip():
            if block:
                break
            continue
        if not BADGE_RE.search(line):
            break
        block.append(line)
    found = [(classify_badge(img, link), alt, img, link) for line in block for alt, img, link in BADGE_RE.findall(line)]
    if not found:
        r.error("badges", "the badge row goes directly under the title (the readme skill)", "README.md")
        return
    if len(found) > 7:
        r.error("badges", "at most seven badges", "README.md")
    kinds = [k for k, *_ in found]
    for kind, alt, img, _ in found:
        if kind == "unknown":
            r.error("badges", f"badge {alt!r} is not one of the seven allowed ({img})", "README.md")
    if [k for k in kinds if k != "unknown"] != [k for k in BADGE_ORDER if k in kinds]:
        r.error("badges", "badges must follow the order " + ", ".join(BADGE_ORDER), "README.md")
    if len(set(kinds)) != len(kinds):
        r.error("badges", "each badge appears once", "README.md")
    for required in ("ci", "toolchain", "licence"):
        if required not in kinds:
            r.error("badges", f"the {required} badge is required", "README.md")
    by_kind = {k: (alt, img, link) for k, alt, img, link in found}
    repo = f"github.com/bowerbird-si/{cfg.name}"
    if "ci" in by_kind:
        _, img, link = by_kind["ci"]
        if repo not in img or "ci.yml" not in img or repo not in link:
            r.error("badges", f"the CI badge shows and links to {repo}/actions/workflows/ci.yml", "README.md")
    if "parity" in by_kind:
        if not cfg.is_port:
            r.error("badges", "the parity badge is for ports", "README.md")
        elif not _readme_flag(root, "parity_badge"):
            r.error("badges", "parity_badge = false in kit.toml, but the README shows the parity badge", "README.md")
        _, img, _ = by_kind["parity"]
        if f"oss.bowerbird.si%2Fbadges%2F{cfg.slug}%2Fparity.json" not in img:
            r.error("badges", f"the parity badge reads https://oss.bowerbird.si/badges/{cfg.slug}/parity.json",
                    "README.md")
    elif cfg.is_port and _readme_flag(root, "parity_badge"):
        r.error("badges", "parity_badge = true in kit.toml, but the README lacks the parity badge", "README.md")
    if "toolchain" in by_kind:
        _, img, _ = by_kind["toolchain"]
        want = rust_version(root) if cfg.language == "rust" else go_version(root)
        shown = re.search(r"badge/[^-]+-([0-9.]+)", img)
        if want and (not shown or shown.group(1) != want):
            r.error("badges", f"the toolchain badge must show {want} (from the manifest)", "README.md")
    if "safety" in by_kind:
        _, img, _ = by_kind["safety"]
        if "unsafe-forbidden" in img:
            if cfg.language != "rust":
                r.error("badges", "the unsafe badge is for Rust", "README.md")
            else:
                f = Report()
                check_rust_code(root, cfg, f)
                if any("unsafe_code" in x.message for x in f.errors):
                    r.error("badges", "the unsafe-forbidden badge needs forbid(unsafe_code) in every library crate",
                            "README.md")
            if cfg.security_sensitive:
                r.error("badges", "security-sensitive packages show the OpenSSF Scorecard badge instead",
                        "README.md")


def check_generated(root: Path, cfg: config.KitToml, r: Report) -> None:
    from . import readme as readme_mod
    try:
        stale = readme_mod.stale_sections(root, cfg)
    except KitError as error:
        r.error("readme", str(error), "README.md")
        return
    for section in stale:
        r.error("readme", f"the generated `{section}` section is stale; run `scripts/kit readme`", "README.md")


def check_docs(root: Path, cfg: config.KitToml, r: Report, network: bool) -> None:
    from . import docs_validator
    try:
        problems = docs_validator.validate(root, cfg, DOCS_REPO, DOCS_PIN, network=network)
    except KitError as error:
        if network:
            r.error("docs", str(error))
        else:
            r.warn("docs", f"{error} (the docs site's validator runs in CI)")
        return
    for problem in problems:
        r.error("docs", problem)


def _github(path: str):
    req = urllib.request.Request(f"https://api.github.com/{path}",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "bowerbird-kit"})
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def check_github(cfg: config.KitToml, r: Report) -> None:
    try:
        data = _github(f"repos/bowerbird-si/{cfg.name}")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            r.warn("github", f"bowerbird-si/{cfg.name} is not public yet; repository metadata not checked")
        else:
            r.warn("github", f"GitHub API: {error}")
        return
    except (urllib.error.URLError, TimeoutError) as error:
        r.warn("github", f"GitHub API unreachable: {error}")
        return
    if not data.get("description"):
        r.error("github", "set the repository description (the crate or module description)")
    homepage = f"https://oss.bowerbird.si/{cfg.slug}/"
    if (data.get("homepage") or "").rstrip("/") + "/" != homepage:
        r.error("github", f"set the repository homepage to {homepage}")
    missing = REQUIRED_TOPICS[cfg.language] - set(data.get("topics", []))
    if missing:
        r.error("github", f"add the repository topics {', '.join(sorted(missing))} (and the package's domain)")
    try:
        reporting = _github(f"repos/bowerbird-si/{cfg.name}/private-vulnerability-reporting")
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        r.warn("github", f"could not read the private vulnerability reporting setting: {error}")
        return
    if not reporting.get("enabled"):
        r.error("github", "turn on private vulnerability reporting (Settings, Security); SECURITY.md relies on it")


def run_checks(root: Path, network: bool = False, rev_range: str | None = None) -> Report:
    cfg = config.load(root)
    r = Report()
    files = tracked_files(root)
    # Cheap, high-value checks first.
    check_licence(root, cfg, r, network)
    check_privacy(root, cfg, r, files)
    check_wording(root, cfg, r)
    check_badges(root, cfg, r)
    check_manifest_metadata(root, cfg, r)
    check_rust_code(root, cfg, r)
    check_workflows(root, cfg, r)
    check_agents(root, cfg, r)
    check_vendored(root, cfg, r)
    check_parity(root, cfg, r)
    check_generated(root, cfg, r)
    check_docs(root, cfg, r, network)
    if rev_range:
        check_commits(root, r, rev_range)
    if network:
        check_github(cfg, r)
    return r


def main(root: Path, network: bool, rev_range: str | None) -> int:
    report = run_checks(root, network=network, rev_range=rev_range)
    for f in report.findings:
        print(f)
    errors = len(report.errors)
    warnings = len(report.findings) - errors
    if errors:
        print(f"oss-check: {errors} error(s), {warnings} warning(s)")
        return 1
    print(f"✓ oss-check passed ({warnings} warning(s))")
    return 0
