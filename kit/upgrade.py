"""Move a package to the running kit or adopt the kit in an existing repository."""

from __future__ import annotations

import os
import json
import re
import shutil
import tomllib
from argparse import Namespace
from pathlib import Path

from . import config, new, oss_check, readme, skills
from .util import KIT_ROOT, KitError, git, kit_commit, kit_version

WORKFLOW = ".github/workflows/ci.yml"
WORKFLOW_PIN = re.compile(
    r"(?m)^(?P<uses>[ \t]*uses:[ \t]+bowerbird-si/package-kit/\.github/workflows/package\.yml@)"
    r"[^\s#]+[ \t]*(?:#[^\n]*)?$"
)
ISSUE_CONFIG = ".github/ISSUE_TEMPLATE/config.yml"
ADOPT_FILES = (
    "kit.toml", "scripts/kit", WORKFLOW, "CLAUDE.md", "CONTRIBUTING.md", "SECURITY.md",
    "CHANGELOG.md", "design/README.md", "CODE_OF_CONDUCT.md", ".github/pull_request_template.md",
    "SUPPORT.md", ISSUE_CONFIG, ".github/ISSUE_TEMPLATE/bug.yml", ".github/ISSUE_TEMPLATE/feature.yml",
    ".github/ISSUE_TEMPLATE/question.yml",
)
# Files a kit release added to every package; `kit upgrade` writes them into packages that lack them.
UPGRADE_ADDS = (".github/ISSUE_TEMPLATE/question.yml", "SUPPORT.md")
SKILLS_LINK = ".claude/skills"
SKILLS_TARGET = "../.agents/skills"


LISTED_COMMENT = ("# true once the package's listing on oss.bowerbird.si is approved; "
                  "the site lists only packages with true")


def migrate_kit_toml(root: Path) -> list[str]:
    """Bring kit.toml keys up to date without touching anything else: `parity_badge` becomes `listed`."""
    path = root / "kit.toml"
    text = path.read_text()
    changes = []
    pattern = re.compile(r"(?m)^parity_badge(\s*)=\s*(true|false)[^\n]*$")
    if pattern.search(text) and not re.search(r"(?m)^listed\s*=", text):
        text = pattern.sub(lambda m: f"listed = {m.group(2)}".ljust(32) + LISTED_COMMENT, text, count=1)
        changes.append("[readme] parity_badge is now listed")
    if changes:
        path.write_text(text)
    return changes


KIT_LINK_RE = re.compile(r"(https://github\.com/bowerbird-si/package-kit/blob/)[0-9a-f]{40}/")


def _markdown_files(root: Path) -> list[Path]:
    candidates = {*root.glob("*.md"), *root.glob("docs/*.md"), *root.glob(".github/**/*.md")}
    return sorted(path for path in candidates if not path.is_symlink() and path.is_file())


def repin_links(root: Path, commit: str) -> list[str]:
    """Point every SHA-pinned link to the kit (STANDARDS.md, CONTRIBUTING.md, …) at the new kit commit.

    Only the package's own Markdown files at the root and in docs/ and .github/; vendored skills are replaced
    whole by skills.vendor.
    """
    changed = []
    for path in _markdown_files(root):
        text = path.read_text()
        new = KIT_LINK_RE.sub(lambda m: f"{m.group(1)}{commit}/", text)
        if new != text:
            path.write_text(new)
            changed.append(path.relative_to(root).as_posix())
    return changed


def _attribution_off(root: Path) -> None:
    """Claude Code's commit and PR attribution off, keeping any other settings in the file."""
    path = root / ".claude" / "settings.json"
    try:
        data = json.loads(path.read_text()) if path.is_file() else {}
    except ValueError as error:
        raise KitError(f".claude/settings.json is not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise KitError(".claude/settings.json must hold a JSON object")
    if data.get("attribution") == {"commit": "", "pr": ""}:
        return
    data["attribution"] = {"commit": "", "pr": ""}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _check_destination(root: Path, rel: str | Path) -> None:
    """Reject symlinks in any part of a managed path, including dangling links."""
    relative = Path(rel)
    if relative.is_absolute() or ".." in relative.parts:
        raise KitError(f"unsafe upgrade destination {rel}: must stay inside the package")
    path = root
    for part in relative.parts:
        path /= part
        if path.is_symlink():
            raise KitError(f"unsafe upgrade destination {rel}: {path.relative_to(root)} is a symlink")


def _check_vendored_skill(root: Path, name: str) -> None:
    source = skills.SKILLS / name
    destination = Path(".agents/skills") / name
    _check_destination(root, destination)
    for path in source.rglob("*"):
        _check_destination(root, destination / path.relative_to(source))


def _write_template(root: Path, rel: str, ctx: dict, layer: str = "common") -> None:
    src = new.TEMPLATES / layer / rel
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if src.is_file():
        shutil.copyfile(src, target)
    else:
        target.write_text(new.render(src.with_name(src.name + ".tmpl").read_text(), ctx))
    if rel in new.EXECUTABLE:
        target.chmod(0o755)


def _ensure_skill_link(root: Path) -> None:
    link = root / SKILLS_LINK
    if link.is_symlink() and os.readlink(link) == SKILLS_TARGET:
        return
    if link.is_symlink():
        link.unlink()
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(SKILLS_TARGET)


def _old_skills(commit: str) -> set[str]:
    try:
        paths = git(["ls-tree", "-r", "--name-only", commit, "--", "skills/"], KIT_ROOT)
    except KitError:
        print(f"Previous kit commit {commit[:12]} is unavailable; existing skill directories will be kept.")
        return set()
    return {match[1] for path in paths.splitlines() if (match := re.fullmatch(r"skills/([^/]+)/SKILL\.md", path))}


def _print_changelog(old: str, new_version: str) -> None:
    path = KIT_ROOT / "CHANGELOG.md"
    if not path.is_file():
        return
    sections = re.split(r"(?m)(?=^## )", path.read_text())
    version_re = re.compile(r"## \[(?:kit-v|v)?(\d+\.\d+\.\d+)\]")
    old_parts, new_parts = (tuple(map(int, v.split("."))) for v in (old, new_version))
    relevant = []
    for section in sections:
        if match := version_re.match(section):
            parts = tuple(map(int, match[1].split(".")))
            if old_parts < parts <= new_parts:
                relevant.append(section.strip())
    if not any((match := version_re.match(section)) and match[1] == new_version for section in sections):
        relevant[:0] = [section.strip() for section in sections if section.startswith("## [Unreleased]")]
    if relevant:
        print("\n" + "\n\n".join(relevant))


def _upgrade(root: Path) -> int:
    _check_destination(root, "kit.toml")
    cfg = config.load(root)
    commit, version = kit_commit(), kit_version()
    if not commit:
        raise KitError("run kit upgrade from a git checkout of the kit")
    # Python may regenerate bytecode when importing the command itself.
    dirty = git(["status", "--porcelain", "--untracked-files=all", "--", ".",
                 ":(exclude,glob)**/__pycache__/**"], KIT_ROOT)
    if dirty and os.environ.get("KIT_ALLOW_DIRTY") != "1":
        raise KitError("the kit checkout has uncommitted changes; use a clean checkout or set KIT_ALLOW_DIRTY=1")

    destinations = [WORKFLOW, oss_check.RELEASE_WORKFLOW, "scripts/kit", "CLAUDE.md", ".claude/settings.json",
                    f".agents/skills/{skills.INDEX}", ISSUE_CONFIG, *UPGRADE_ADDS]
    if cfg.app:
        destinations.append("Dockerfile")
    for rel in destinations:
        _check_destination(root, rel)

    workflow = root / WORKFLOW
    if not workflow.is_file():
        raise KitError(f"{WORKFLOW} is missing; install the kit workflow wrapper before upgrading")
    wrapper, count = WORKFLOW_PIN.subn(lambda m: f"{m['uses']}{commit} # kit-v{version}", workflow.read_text())
    if count != 1:
        raise KitError(f"{WORKFLOW} must contain one call to the kit's reusable workflow")
    release = root / oss_check.RELEASE_WORKFLOW
    release_wrapper = oss_check.rendered_release(cfg.language, commit, version,
                                                  app_port=bool(cfg.app), app_image=bool(cfg.app and cfg.app.image))
    link = root / SKILLS_LINK
    # This one managed path is intentionally a symlink. Never write through it.
    if _exists(link) and not (link.is_symlink() and os.readlink(link) == SKILLS_TARGET):
        raise KitError(f"move {SKILLS_LINK} before upgrading so the kit can install its symlink to {SKILLS_TARGET}")

    current_skills = skills.kit_skills()
    removed = sorted(_old_skills(cfg.kit_commit) - set(current_skills))
    for name in current_skills:
        _check_vendored_skill(root, name)
    for name in removed:
        _check_destination(root, Path(".agents/skills") / name)
    skills.index_sources(root)
    for path in _markdown_files(root):
        _check_destination(root, path.relative_to(root))
    # Validate both marker pairs before changing the kit pin or other files.
    path = readme.package_readme(root)
    original_readme = path.read_text() if path.is_file() else None
    related_readme = readme.with_related_markers(original_readme) if original_readme is not None else None
    added_related = related_readme is not None and original_readme != related_readme
    added_install = cfg.app and readme.add_app_install(root, cfg)
    if added_related:
        path.write_text(readme.with_related_markers(path.read_text()) if added_install else related_readme)
    config.set_pin(cfg.path, version, commit)
    workflow.write_text(wrapper)
    release.write_text(release_wrapper)
    skills.vendor(root, remove=removed)
    _write_template(root, "scripts/kit", {})
    _write_template(root, "CLAUDE.md", {})
    _write_template(root, ISSUE_CONFIG, {})
    _ensure_skill_link(root)
    _attribution_off(root)
    for change in migrate_kit_toml(root):
        print(f"kit.toml: {change}")
    repinned = repin_links(root, commit)
    if repinned:
        print("Re-pinned kit links in: " + ", ".join(repinned))
    added = ["README.md related package markers"] if added_related else []
    for rel in UPGRADE_ADDS:  # kit-owned files a newer kit introduced: added when missing, never overwritten
        if not _exists(root / rel):
            _write_template(root, rel, {})
            added.append(rel)
    if cfg.app:
        if added_install:
            added.append("README.md install section")
        if not _exists(root / "Dockerfile"):
            _write_template(root, "Dockerfile", {"app_bin": cfg.app.bin}, "app-port")
            added.append("Dockerfile")
    if added:
        print("Added: " + ", ".join(added))
    print(f"Updated the kit from v{cfg.kit_version} to v{version} ({commit[:12]}).")
    _print_changelog(cfg.kit_version, version)
    print("\nRun scripts/kit ci and commit as:")
    print(f"  chore: upgrade the package kit to v{version}")
    return 0


def detect_name(root: Path, lang: str) -> str:
    """The package's name: the GitHub repository, else the manifest, else the folder."""
    try:
        url = git(["remote", "get-url", "origin"], root)
    except KitError:
        url = ""
    m = re.search(r"[/:]bowerbird-si/([A-Za-z0-9._-]+?)(?:\.git)?/?$", url)
    if m:
        return m.group(1).lower()
    if lang == "rust" and (root / "Cargo.toml").is_file():
        from . import oss_check
        _, members = oss_check.cargo_manifests(root)
        names = [m["package"]["name"] for _, m in members if oss_check.publishable(m)]
        if names:
            return min(names, key=len)  # the adapter or main crate, not its -core companion
    if lang == "go" and (root / "go.mod").is_file():
        module = re.search(r"(?m)^module\s+(\S+)", (root / "go.mod").read_text())
        if module:
            return re.sub(r"/v\d+$", "", module.group(1)).rsplit("/", 1)[-1].lower()
    return root.name.lower()


def detect_fixtures(root: Path) -> str | None:
    for candidate in ("conformance/fixtures", "conformance/expected"):
        if (root / candidate).is_dir():
            return candidate
    return None


def _adopt(root: Path, args) -> int:
    if not args.lang or not args.kind:
        raise KitError("kit upgrade --adopt needs --lang and --kind")
    name = args.name or detect_name(root, args.lang)
    print(f"Package name: {name} (pass --name to change it)")
    upstream = getattr(args, "upstream", None)
    real_port = args.kind == "port" and bool(upstream)
    args_for_context = Namespace(name=name, lang=args.lang, kind="port" if real_port else "original",
                                 upstream=upstream if real_port else None, slug=args.slug,
                                 description="", security_sensitive=False,
                                 no_laravel=not name.startswith(f"laravel-{args.lang}-"),
                                 fixtures_from=getattr(args, "fixtures_from", None) if real_port else None)
    ctx = new.context(args_for_context)
    existing = detect_fixtures(root)
    if existing:
        ctx["regen_output"] = existing
    files = [(rel, "common") for rel in ADOPT_FILES]
    files.append((oss_check.RELEASE_WORKFLOW, args.lang))
    if args.lang == "rust":
        files += [("deny.toml", "rust"), ("clippy.toml", "rust")]
    if not _exists(root / "docs" / "index.md"):
        # A docs folder is written whole, so the index never links a page that doesn't exist.
        files += [("docs/index.md", "common"), ("docs/getting-started.md", "common")]
        if args.kind == "port":
            files.append(("docs/migrating-from-php.md", "port"))
    if args.kind == "port" and (root / "parity.toml").is_file():
        # An existing parity.toml decides the licence texts, not the adopt flags.
        from . import licences, parity
        up = parity.load(root)
        kind = licences.porting_kind(up.license, up.porting)
        ctx.update(kind="port", port=True, original=False, upstream_package=up.package,
                   upstream_version=up.version, upstream_commit=up.commit, upstream_license=up.license,
                   upstream_url=up.url, translate=kind == "translate", independent=kind == "independent",
                   upstream_license_text="Copy the upstream LICENSE text here, unchanged.",
                   licence_pending=kind == "unknown")
        follower = up.fixture_source not in ("", "self")
        ctx.update(follower=follower, owner=not follower, fixtures_source=up.fixture_source if follower else "")
        thing = name.removeprefix(f"laravel-{args.lang}-") if ctx["laravel"] else name
        new.findability(ctx, thing)
    if not ctx.get("follower") and args.kind == "port" and not (root / ctx["regen_command"]).is_file():
        print(f"! {ctx['regen_command']} doesn't exist: set [regenerate] command in parity.toml to the "
              "command that regenerates your fixtures")
    if args.kind == "port":
        files.append(("NOTICE", "port"))
        print(f"! check NOTICE, README.md and CONTRIBUTING.md against the upstream licence "
              f"({ctx['upstream_license'] or 'not set'}): STANDARDS.md section 2")
    if real_port:
        files.append(("parity.toml", "port"))
    elif args.kind == "port" and not (root / "parity.toml").is_file():
        # The adopt CLI has no upstream flag. Supply a valid scaffold for the
        # maintainer to complete without requesting a placeholder from Packagist.
        ctx.update(kind="port", port=True, original=False, upstream_package="vendor/package",
                   upstream_version="0.0.0", parity_version="0.0.0", upstream_commit="0" * 40, upstream_license="NOASSERTION",
                   upstream_url="https://packagist.org/packages/vendor/package",
                   upstream_license_text="Copy the upstream LICENSE text here, unchanged.", translate=False, independent=False, licence_pending=True)
        files.append(("parity.toml", "port"))

    for rel, _ in files:
        if not _exists(root / rel):
            _check_destination(root, rel)
    _check_destination(root, ".agents/skills")
    _check_destination(root, ".claude/settings.json")
    target = root / ".agents" / "skills"
    if not _exists(target / skills.INDEX):
        skills.index_sources(root)

    skipped = []
    for rel, layer in files:
        if _exists(root / rel):
            skipped.append(rel)
        else:
            _write_template(root, rel, ctx, layer)

    target.mkdir(parents=True, exist_ok=True)
    for name in skills.kit_skills():
        if _exists(target / name):
            skipped.append(f".agents/skills/{name}")
        else:
            shutil.copytree(skills.SKILLS / name, target / name)
    if _exists(target / skills.INDEX):
        skipped.append(f".agents/skills/{skills.INDEX}")
    else:
        skills.write_index(root)
    if _exists(root / SKILLS_LINK):
        skipped.append(SKILLS_LINK)
    else:
        _ensure_skill_link(root)
    _attribution_off(root)

    if skipped:
        print("Skipped existing paths:\n  " + "\n  ".join(skipped))
    print("Next steps")
    print("  1. Run scripts/kit oss-check. Fix the licence and copyright, then the README and wording.")
    print("  2. Install the thin CI wrapper, remove scheduled workflows and bots, and link every docs page.")
    if args.kind == "port":
        if ctx.get("follower"):
            print("  3. Run scripts/kit parity sync: it copies the owner's fixtures, count and ability ids. Then set")
            print("     each ability's status and tests for this port.")
        else:
            print("  3. Fill in the upstream, coverage matrix and fixture regeneration in parity.toml.")
    print("  Merge the package AGENTS.md with the kit template, then run scripts/kit ci before committing.")
    return 0


def main(root: Path, args) -> int:
    try:
        return _adopt(root, args) if args.adopt else _upgrade(root)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise KitError(f"kit upgrade: {error}") from error
