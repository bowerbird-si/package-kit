"""Prepare the package version, changelog and tag plan."""

from __future__ import annotations

import datetime as dt
import re
import tomllib
from collections import defaultdict
from pathlib import Path

from . import ci, config, installs, oss_check, security_policy
from .util import KitError, git, run, tracked_files

GROUPS = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")
HEADLINE = re.compile(r"([a-z][a-z-]*)(?:\(([^\n()]+)\))?(!)?: (.+)")
BREAKING_FOOTER = re.compile(r"(?m)^(?:BREAKING CHANGE|BREAKING-CHANGE):[ \t]+\S")
UNRELEASED = re.compile(r"(?ms)^## (?:\[Unreleased\]|Unreleased)[ \t]*\r?\n(.*?)(?=^## |\Z)")
DEPENDENCIES = {"dependencies", "dev-dependencies", "build-dependencies",
                "dev_dependencies", "build_dependencies"}
DEV_DEPENDENCIES = {"dev-dependencies", "dev_dependencies"}


def _version(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str) or not (match := ci.STABLE_VERSION.fullmatch(value)):
        raise KitError(f"expected a version in X.Y.Z form, got {value!r}")
    return tuple(map(int, match.groups()))


def bump_version(base: str, bump: str) -> str:
    major, minor, patch = _version(base)
    if bump == "major":
        return f"{major + 1}.0.0"
    if bump == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


SUPPORT_BRANCH = re.compile(r"release/((?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))")


def support_patch(root, line, prefixes, *, exclude_version=None, go_bases=None):
    """Require the actual last tag, even when a stale branch cannot see it in its history."""
    if not SUPPORT_BRANCH.fullmatch(f"release/{line}"):
        raise KitError("expected a support line in X.Y form")
    patches = set()
    for prefix in prefixes:
        tags = ci._stable_tags(root, prefix, exclude_version, merged=False)
        latest = next(tags, None)
        if not latest or _version(latest[len(prefix) + 1:])[:2] <= _version(f"{line}.0")[:2]:
            raise KitError(f"release/{line} must be an older published line")
        tag = next((t for t in tags if t.startswith(f"{prefix}v{line}.")), None)
        if not tag or ci.latest_tag(root, prefix, exclude_version=exclude_version) != tag:
            raise KitError(f"release/{line} must be based on the last tag of that line")
        if go_bases is not None and not any(b.tag == tag for b in go_bases.values()):
            raise KitError(f"Go comparison requires the support line base {tag}")
        patches.add(bump_version(tag[len(prefix) + 1:], "patch"))
    if len(patches) != 1:
        raise KitError("all modules must have the same support line base")
    return patches.pop()


def _commit_bump(base: str, breaking: bool, feature: bool) -> str:
    major, _, _ = _version(base)
    if breaking:
        return "major" if major else "minor"
    return "minor" if major and feature else "patch"


def _go_changelog_base(baselines: dict[Path, ci.GoBaseline]) -> tuple[str | None, str | None]:
    candidates = ((baseline.tag, baseline.version[1:]) for baseline in baselines.values())
    return max(candidates, key=lambda pair: _version(pair[1]), default=(None, None))


def _draft(root: Path, tag: str | None, *, crate_path: Path | None = None) -> tuple[dict[str, list[str]], bool, bool]:
    groups = defaultdict(list)
    breaking = feature = False
    if not git(["rev-parse", "--verify", "HEAD"], root, check=False):
        return groups, breaking, feature
    args = ["log", "-z", "--format=%B%x00%(trailers:key=Changelog,valueonly,unfold)"]
    if tag:
        args.append(f"{tag}..HEAD")
    if crate_path is not None:
        args += ["--", crate_path.relative_to(root).as_posix()]
    fields = git(args, root).split("\0")
    for message, trailers in zip(fields[::2], fields[1::2]):
        subject, _, body = message.strip().partition("\n")
        header = HEADLINE.fullmatch(subject)
        is_breaking = bool((header and header[3]) or BREAKING_FOOTER.search(body))
        if not header and not is_breaking:
            continue
        kind, scope, _, description = header.groups() if header else ("", "", "", subject)
        breaking |= is_breaking
        feature |= kind == "feat"
        # A draft opt-out does not change version or migration requirements.
        if "skip" in (value.strip() for value in trailers.splitlines()):
            continue
        if not tag and kind == "fix":
            if not is_breaking:
                continue
            group = "Changed"
        elif kind in {"security", "sec"} or scope == "security":
            group = "Security"
        elif kind in {"deprecate", "deprecated"}:
            group = "Deprecated"
        elif kind in {"remove", "removed"}:
            group = "Removed"
        elif kind == "feat":
            group = "Added"
        elif kind == "fix":
            group = "Fixed"
        elif is_breaking or kind in {"perf", "refactor", "revert"}:
            group = "Changed"
        else:
            continue
        entry = "- " + ("**Breaking:** " if is_breaking else "") + description
        if entry not in groups[group]:
            groups[group].append(entry)
    return groups, breaking, feature


def _changelog(original: str, target: str, draft: dict[str, list[str]]) -> tuple[str, str]:
    if re.search(rf"(?m)^## \[{re.escape(target)}\](?:[ \t]|\r?$)", original):
        raise KitError(f"CHANGELOG.md already has a section for {target}")
    unreleased = UNRELEASED.search(original)
    entry = f"## [{target}] - {dt.date.today().isoformat()}"
    newline = "\r\n" if original.partition("\n")[0].endswith("\r") else "\n"
    if unreleased and unreleased[1].strip():
        # Move the hand-written body as-is, including its line endings and spacing.
        entry += newline + unreleased[1]
        updated = original[:unreleased.start(1)] + newline + entry + original[unreleased.end():]
        return entry, updated
    if unreleased:
        before, after = original[:unreleased.start()], original[unreleased.end():]
    else:
        section = re.search(r"(?m)^## ", original)
        start = section.start() if section else len(original)
        before, after = original[:start], original[start:]
    for group in GROUPS:
        if entries := draft.get(group):
            entry += newline * 2 + f"### {group}" + newline * 2 + newline.join(entries)
    updated = before.rstrip() + newline * 2 + "## [Unreleased]" + newline * 2 + entry + newline
    if after:
        updated += newline + after.lstrip("\r\n")
    return entry, updated


# tomllib validates the manifest. These tokens locate values for edits that
# preserve comments, quoted keys and Cargo's table and inline dependency forms.
STRING = (r'"{3}(?:\\[\s\S]|"(?!"")|[^"\\])*?"{3,5}(?!")|'
          r"\x27{3}[\s\S]*?\x27{3,5}(?!\x27)|"
          r'"(?:\\.|[^"\\])*"|\x27[^\x27]*\x27')
TOKEN = re.compile(STRING + r"|\#[^\n]*|[\[\]{}=.,\n]|[^\s\[\]{}=.,#\"']+")


def _manifest_spans(contents: str) -> tuple[dict, dict, dict]:
    """Offsets for values, inline table endings, and assignment keys."""
    tokens = [match for match in TOKEN.finditer(contents) if not match[0].startswith("#")]
    values, inline_ends, assignments = {}, {}, {}
    cursor = 0

    def token():
        return tokens[cursor][0] if cursor < len(tokens) else ""

    def key_path():
        nonlocal cursor
        parts = []
        while token():
            key = token()
            if key.startswith(("'", '"')):
                key = tomllib.loads(f"{key} = 0").popitem()[0]
            parts.append(key)
            cursor += 1
            if token() != ".":
                break
            cursor += 1
        return tuple(parts)

    def value(path):
        nonlocal cursor
        start = tokens[cursor].start()
        if token() == "{":
            cursor += 1
            while token() and token() != "}":
                child = key_path()
                cursor += 1  # =
                value(path + child)
                if token() == ",":
                    cursor += 1
            inline_ends[path] = tokens[cursor].start()
            cursor += 1
        else:
            depth = 0
            while token():
                item = token()
                if depth == 0 and item in {",", "}", "\n"}:
                    break
                if item == "[":
                    depth += 1
                elif item == "]":
                    depth -= 1
                cursor += 1
        values[path] = (start, tokens[cursor - 1].end())

    table = ()
    while token():
        if token() == "[":
            cursor += 1
            array_table = token() == "["
            if array_table:
                cursor += 1
            table = key_path()
            if array_table:
                # Array tables in manifests are unrelated to package versions.
                table = (None, *table)
            while token() and token() != "\n":
                cursor += 1
        elif token() == "\n":
            cursor += 1
        else:
            start = tokens[cursor].start()
            field = key_path()
            equals = tokens[cursor].start()
            cursor += 1
            path = table + field
            value(path)
            assignments[path] = (start, equals)
    return values, inline_ends, assignments


def _update_manifest(contents: str, edits: dict[tuple[str, ...], tuple], version: str) -> str:
    spans, inline_ends, assignments = _manifest_spans(contents)
    replacements = []
    quoted = f'"{version}"'
    parsed = tomllib.loads(contents)
    for field, where in edits.items():
        value = parsed
        for key in field:
            value = value.get(key, {})
        if value == version:
            continue
        if field in spans:
            start, end = spans[field]
            replacements.append((start, end, quoted))
        elif (parent := field[:-1]) in inline_ends:
            start = inline_ends[parent]
            while contents[start - 1] in " \t":
                start -= 1
            replacements.append((start, start, f", version = {quoted}"))
        elif where in assignments:
            start, equals = assignments[where]
            key = contents[start:equals].rstrip()
            dot = key.rfind(".")
            sibling = key[:dot + 1] + "version"
            # Insert before the path assignment so its trailing comment stays intact.
            replacements.append((start, start, f"{sibling} = {quoted}\n"))
        else:
            raise KitError(f"cannot update Cargo manifest field {'.'.join(field)}")
    for start, end, replacement in sorted(replacements, reverse=True):
        contents = contents[:start] + replacement + contents[end:]
    updated = tomllib.loads(contents)
    for field in edits:
        value = updated
        for key in field:
            value = value[key]
        if value != version:
            raise KitError(f"could not rewrite Cargo manifest field {'.'.join(field)}")
    return contents


def _dependency_tables(manifest: dict):
    parents = [((), manifest), (("workspace",), manifest.get("workspace", {}))]
    parents.extend((("target", name), target) for name, target in manifest.get("target", {}).items())
    for prefix, parent in parents:
        for name, table in parent.items():
            if name in DEPENDENCIES:
                yield (*prefix, name), table


def _rust_files(root: Path, target: str, crate_name: str | None = None) -> dict[Path, str]:
    top, members = oss_check.cargo_manifests(root)
    top_path = root / "Cargo.toml"
    selected = [(path, m) for path, m in members if crate_name is None or m["package"]["name"] == crate_name]
    local_names = {manifest["package"]["name"] for _, manifest in selected}
    local_paths = {path.parent.resolve() for path, _ in selected}
    updates = {}
    for path, manifest in dict([(top_path, top), *members]).items():
        edits = {}
        if crate_name is None and isinstance(manifest.get("workspace", {}).get("package", {}).get("version"), str):
            edits["workspace", "package", "version"] = ()
        if path.parent.resolve() in local_paths and isinstance(manifest.get("package", {}).get("version"), str):
            edits["package", "version"] = ()
        for table_path, dependencies in _dependency_tables(manifest):
            for name, dep in dependencies.items():
                key = (*table_path, name)
                if isinstance(dep, str):
                    if name in local_names:
                        edits[key] = ()
                    continue
                if dep.get("workspace") or dep.get("package", name) not in local_names or "git" in dep:
                    continue
                dep_path = dep.get("path")
                if dep_path and (path.parent / dep_path).resolve() not in local_paths:
                    continue
                if table_path[-1] in DEV_DEPENDENCIES and "version" not in dep:
                    # Cargo drops a path-only dev-dependency from the published manifest. Versioning it would
                    # make `cargo package` resolve it from crates.io, which breaks a dev-dependency cycle
                    # (a crate's tests using the crate that depends on it) on a first publish.
                    continue
                edits[(*key, "version")] = (*key, "path")
        if edits:
            original = path.read_text()
            updated = _update_manifest(original, edits, target)
            if updated != original:
                updates[path] = updated
    return updates


def _other_locks(root: Path) -> list[tuple[Path, list[tuple[str, str]]]]:
    """Lockfiles of separate Cargo workspaces (such as `fuzz/`) that pin this workspace's crates by path."""
    _, members = oss_check.cargo_manifests(root)
    local = {manifest["package"]["name"] for _, manifest in members}
    found = []
    for rel in tracked_files(root):
        if rel == "Cargo.lock" or not rel.endswith("/Cargo.lock"):
            continue
        lock = root / rel
        if not (lock.parent / "Cargo.toml").is_file():
            continue
        try:
            packages = tomllib.loads(lock.read_text()).get("package", [])
        except tomllib.TOMLDecodeError as error:
            raise KitError(f"{rel}: {error}") from error
        sourced = {(p["name"], p["version"]) for p in packages if p.get("name") in local and "source" in p}
        path_packages = set()
        for p in packages:
            if p.get("name") not in local or "source" in p:
                continue
            name, version = p["name"], p["version"]
            if (name, version) in path_packages:
                raise KitError(f"{rel}: multiple path entries for {name}@{version}")
            if (name, version) in sourced:
                raise KitError(f"{rel}: cannot uniquely select path entry {name}@{version}; "
                               "a non-path entry has the same name and version")
            path_packages.add((name, version))
        if path_packages:
            found.append((lock, sorted(path_packages)))
    return found


def _listing_update(path: Path) -> str | None:
    """Set the listing flag without reformatting the package's TOML."""
    text = path.read_bytes().decode("utf-8")
    expected = tomllib.loads(text)
    readme = expected.setdefault("readme", {})
    listed = readme.get("listed")
    if listed is True:
        return None
    readme["listed"] = True

    if listed is False:
        # Validate each candidate so a lookalike line inside a multiline string is never edited.
        for match in re.finditer(r"""(?m)^[ \t]*(?:listed|"listed"|'listed')[ \t]*=[ \t]*(false)(?=[ \t]*(?:#|\r?$))""", text):
            candidate = text[:match.start(1)] + "true" + text[match.end(1):]
            if tomllib.loads(candidate) == expected:
                return candidate
    elif listed is None:
        newline = "\r\n" if "\r\n" in text else "\n"
        header = re.search(r"""(?m)^[ \t]*\[[ \t]*(?:readme|"readme"|'readme')[ \t]*\][ \t]*(?:#[^\r\n]*)?(\r?\n|$)""", text)
        if header:
            at = header.end()
            candidate = text[:at] + ("" if header[1] else newline) + "listed = true" + newline + text[at:]
        else:
            # The template puts [readme] before [ci].
            next_section = re.search(r"(?m)^[ \t]*\[\[?[ \t]*(?:readme\.|ci(?:\.|[ \t]*\]))", text)
            at = next_section.start() if next_section else len(text)
            before = text[:at]
            if before and not before.endswith(newline * 2):
                before += newline if before.endswith(newline) else newline * 2
            candidate = before + "[readme]" + newline + "listed = true" + newline
            if at < len(text):
                candidate += newline + text[at:]
        try:
            if tomllib.loads(candidate) == expected:
                return candidate
        except tomllib.TOMLDecodeError:
            pass
    raise KitError("kit.toml: could not set [readme] listed = true; use a [readme] table with a boolean listed key")


def _write_release(root: Path, updates: dict[Path, str], changelog: Path, text: str,
                   policy: str | None = None, *, doc_updates: dict[Path, str] | None = None) -> None:
    doc_updates = doc_updates or {}
    lock = root / "Cargo.lock"
    other_locks = _other_locks(root) if updates else []
    originals = {path: path.read_bytes() for path in (*updates, *doc_updates)}
    originals.update({path: path.read_bytes() for path, _ in other_locks})
    if changelog.is_file():
        originals[changelog] = changelog.read_bytes()
    refresh_lock = bool(updates) and lock.is_file()
    if refresh_lock:
        originals[lock] = lock.read_bytes()
    security = root / "SECURITY.md"
    if policy is not None:
        originals[security] = security.read_bytes()
    writing_changelog = False
    try:
        for path, contents in updates.items():
            path.write_text(contents)
        if policy is not None:
            security.write_text(policy, encoding="utf-8", newline="")
        if refresh_lock:
            run(["cargo", "update", "--workspace"], root)
        for other, packages in other_locks:
            # Match the pre-bump path entries, not any published versions of the same crates.
            run(["cargo", "update", "--manifest-path", str(other.parent / "Cargo.toml"),
                 *[arg for name, version in packages for arg in ("-p", f"{name}@{version}")]], root)
        for path, contents in doc_updates.items():
            path.write_text(contents, encoding="utf-8", newline="")
        writing_changelog = True
        changelog.write_text(text, encoding="utf-8", newline="")
    except (OSError, KitError, KeyboardInterrupt):
        for path, contents in originals.items():
            path.write_bytes(contents)
        if writing_changelog and changelog not in originals:
            changelog.unlink(missing_ok=True)
        raise


def main(root: Path, apply: bool, target: str | None, crate_name: str | None = None, *, line=None) -> int:
    try:
        return _release(root, apply, target, crate_name, line=line)
    except (OSError, ValueError, KeyError) as error:
        raise KitError(f"kit release: {error}") from error


def _release(root: Path, apply: bool, target: str | None, crate_name: str | None = None, *, line=None) -> int:
    from . import release_target, stats
    if (root / "kit.toml").is_symlink():
        raise KitError("kit.toml must not be a symlink")
    cfg = config.load(root)
    member = release_target.member(root, cfg, crate_name)
    prefix = f"{crate_name}/" if crate_name else ""
    if target is not None:
        _version(target)

    modules = ci.go_modules(root) if cfg.language == "go" else []
    if cfg.language == "go":
        if not modules:
            raise KitError("no go.mod files found")
        prefixes = [ci.go_tag_prefix(root, module) for module in modules]
        go_bases = ci.go_baselines(root)
        tag, base = _go_changelog_base(go_bases)
        initial = "0.1.0"
    elif member:
        tag = ci.latest_tag(root, prefix)
        base = tag[len(prefix) + 1:] if tag else None
        initial = member[1]["package"]["version"]
    else:
        tag = ci.latest_tag(root)
        base = tag[1:] if tag else None
        top, members = oss_check.cargo_manifests(root)
        initial = top.get("workspace", {}).get("package", {}).get("version")
        if initial is None and members:
            initial = oss_check._field(members[0][1], top, "version")

    branch = git(["branch", "--show-current"], root)
    if match := SUPPORT_BRANCH.fullmatch(branch):
        if line is not None and line != match[1]:
            raise KitError("support line differs from the checked out branch")
        line = match[1]
    if line is not None:
        patch = support_patch(root, line, prefixes if modules else [prefix], go_bases=go_bases if modules else None)
        if target is not None and target != patch:
            raise KitError(f"release/{line} requires the next patch {patch}")
        target = patch

    crate_path = member[0].parent if member else None
    changelog = (crate_path or root) / "CHANGELOG.md"
    original = changelog.read_bytes().decode("utf-8") if changelog.is_file() else "# Changelog\n\n## [Unreleased]\n"
    unreleased = UNRELEASED.search(original)
    draft, breaking, feature = _draft(root, tag, crate_path=crate_path)
    breaking |= bool(unreleased and re.search(r"(?m)^\s*[-*] \*\*Breaking:\*\*", unreleased[1]))
    if cfg.language == "go":
        api_bump = ci.required_bump(root, go_bases=go_bases, backport=line is not None)
    else:
        api_bump = ci.required_bump(root, crate_name=crate_name)
    if not base and api_bump and cfg.language == "rust":
        base = max(ci.rust_registry_baselines(root, crate_name=crate_name).values(), key=_version, default=None)
    if base:
        bump = max(_commit_bump(base, breaking, feature), api_bump, key=ci.BUMP_ORDER.__getitem__)
        minimum = bump_version(base, bump)
        breaking |= api_bump == ("minor" if _version(base)[0] == 0 else "major")
    else:
        _version(initial)
        minimum = initial
    proposed = target or minimum
    if _version(proposed) < _version(minimum):
        raise KitError(f"version {proposed} is below the required {minimum}")

    entry, contents = _changelog(original, proposed, draft)
    updates = _rust_files(root, proposed, crate_name) if cfg.language == "rust" else {}
    policy = None
    dated = stats.RELEASE_RE.search(original)
    previous = base or (dated[1] if dated else None)
    artifacts = []
    if modules and (go_bases or not dated):
        paths = installs.go_paths(cfg.name, modules)
        artifacts = [paths[module] for module in modules if module in paths and module not in go_bases]
    elif cfg.language == "rust" and previous is None:
        artifacts = [crate_name] if crate_name else [
            m["package"]["name"] for _, m in members if oss_check.publishable(m)
        ]
    doc_updates = installs.release_updates(root, cfg.language, artifacts, cfg.name, proposed,
                                           image=bool(cfg.app and cfg.app.image))
    first_package_release = previous is None
    if first_package_release and member:
        _, workspace = oss_check.cargo_manifests(root)
        first_package_release = not stats.crate_releases(root) and not any(
            ci.latest_tag(root, m["package"]["name"] + "/")
            for _, m in workspace if oss_check.publishable(m) and m["package"]["name"] != crate_name
        )
    listing = _listing_update(cfg.path) if first_package_release else None

    proposed_line = security_policy.minor_line(proposed)
    new_line = previous is None or security_policy.minor_line(previous) != proposed_line
    if new_line:
        security = root / "SECURITY.md"
        if security.is_symlink():
            raise KitError("SECURITY.md must be a regular file inside the package, not a symlink")
        # An independent workspace has one shared policy, not one table per crate.
        if security.is_file() and (not crate_name or (previous is None and not stats.crate_releases(root))):
            before = security.read_bytes().decode("utf-8")
            after = security_policy.prepare(before, proposed, prepend=not crate_name)
            if after != before:
                policy = after

    print(f"Release {prefix}v{proposed}" + (f" (from v{base})" if base else " (first release)"))
    print("\n" + entry.rstrip("\r\n"))
    if unreleased and unreleased[1].strip():
        print("\nCHANGELOG: kept the hand-written Unreleased entries")
    if breaking:
        print("\nAdd a migration note with before and after examples.")

    print("\nFiles to update")
    print(f"  {changelog.relative_to(root)}")
    for path in updates:
        print(f"  {path.relative_to(root)} (package versions and inter-crate dependencies)")
    for path in doc_updates:
        print(f"  {path.relative_to(root)} (registry installs)")
    if listing is not None:
        print("  kit.toml ([readme] listed = true)")
    if policy is not None:
        print("  SECURITY.md (supported versions)")
        if previous is not None:
            print(f"  Set the support end date for {security_policy.minor_line(previous)} "
                  "in the release PR (see the versioning skill).")
    elif crate_name and new_line:
        print(f"SECURITY.md lists supported lines for the package; update it by hand if "
              f"{crate_name} {proposed_line} changes support.")
    if updates and (root / "Cargo.lock").is_file():
        print("  Cargo.lock (workspace package versions)")

    if modules:
        print("\nGo module tags")
        for module, prefix in zip(modules, prefixes):
            print(f"  {(module / 'go.mod').relative_to(root)} → {prefix}v{proposed}")
        if (major := _version(proposed)[0]) >= 2:
            incorrect = [module for module in modules
                         if not oss_check.go_module(module).strip('"').endswith(f"/v{major}")]
            if incorrect:
                print(f"  Update module paths and imports to /v{major} before tagging.")
    print(f"\nOpen a pull request titled chore(release): v{proposed} and fast-forward it after CI passes.")
    destination = f"release/{line}" if line else "main"
    print(f"After merge and release environment setup, dispatch on {destination}:")
    selector = f" -f crate={crate_name}" if crate_name else ""
    print(f"  gh workflow run release.yml --ref {destination} -f version={proposed}{selector}")
    if apply:
        if listing is not None:
            doc_updates[cfg.path] = listing
        _write_release(root, updates, changelog, contents, policy, doc_updates=doc_updates)
        print("\nApplied the release plan.")
    return 0
