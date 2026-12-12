"""`parity.toml` (ports only): the upstream pin, the PHP environment, the coverage matrix and the parity level.

The format is documented in parity/README.md. This module validates it, computes the level the matrix
supports, renders the README table and the badge JSON, and runs the regeneration contract.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from .util import KitError, git, github_main_url, run, which

LEVELS = ["partial", "core", "full"]
STATUSES = {"covered", "diverged", "planned"}
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
IMAGE_RE = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]*$")
SOURCE_RE = re.compile(r"^github\.com/(?P<repo>bowerbird-si/[A-Za-z0-9._-]+)@(?P<sha>[0-9a-f]{40}):(?P<path>[^\s]+)$")
GITHUB_RE = re.compile(r"github\.com/([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*)")
TAG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/-]*")
TOP_KEYS = {"schema", "upstream", "environment", "regenerate", "fixtures", "parity", "ability"}


def upstream_name(package: str) -> str:
    """The lowercase vendor/package or owner/repository used for discovery, not for pins."""
    return package.lower().removeprefix("github.com/")


def upstream_topic(package: str) -> str:
    return re.sub(r"[^a-z0-9-]", "-", upstream_name(package))


def description_prefix(language: str, independent: bool) -> str:
    if independent:
        return f"Independent {language} implementation of the behaviour of"
    return f"{language} port of"


def description_pattern(prefix: str, package: str) -> str:
    """Match an upstream name in plain text, code spans or Markdown links."""
    name = rf"`*{re.escape(package)}(?![\w/-]|\.[\w.-])`*"
    link = rf"\[{name}\](?:\((?:[^()\n]|\([^()\n]*\))*\)|\[[^\]\n]*\])?"
    return rf"{re.escape(prefix)}\s+(?:{link}|{name})"


@dataclass
class Ability:
    id: str
    upstream: str
    status: str
    core: bool
    tests: list[str]
    reason: str


@dataclass
class Parity:
    path: Path
    package: str
    version: str
    commit: str
    license: str
    url: str
    image: str
    php: str
    packages: dict[str, str]
    command: str
    setup: str
    outputs: list[str]
    hand_maintained: list[str]
    fixture_count: int
    fixture_source: str
    fixture_path: str
    level: str
    verified: dt.date
    abilities: list[Ability] = field(default_factory=list)
    porting: str = ""  # "independent": a maintainer's decision for a licence the kit can't classify

    @property
    def root(self) -> Path:
        return self.path.parent

    def computed_level(self) -> str:
        core = [a for a in self.abilities if a.core]
        if not core:
            return "partial"
        if all(a.status != "planned" for a in self.abilities):
            return "full"
        if all(a.status != "planned" for a in core):
            return "core"
        return "partial"

    def counts(self) -> dict[str, int]:
        out = {s: 0 for s in ("covered", "diverged", "planned")}
        for a in self.abilities:
            out[a.status] += 1
        return out

    def upstream_short(self) -> str:
        """`mews/captcha 3.5`: the package and its major.minor."""
        parts = self.version.lstrip("v").split(".")
        return f"{self.package} {'.'.join(parts[:2])}"


def github_commit(package: str, tag: str) -> str:
    """Resolve the tag (not a branch), peeling annotated tags to a commit."""
    from .release_setup import GitHub
    match = GITHUB_RE.fullmatch(package)
    if not match or not TAG_RE.fullmatch(tag):
        raise KitError("GitHub upstream must be github.com/owner/repo at a tag")
    api = GitHub(match[1], None, public=True)
    ref = api("git/ref/tags/" + quote(tag, safe=""))
    if not isinstance(ref, dict) or ref.get("ref") != "refs/tags/" + tag:
        raise KitError(f"{package}: no GitHub tag {tag}")
    obj = ref.get("object")
    for _ in range(10):
        if not isinstance(obj, dict) or not SHA_RE.fullmatch(str(obj.get("sha", ""))):
            break
        if obj.get("type") == "commit":
            return obj["sha"]
        if obj.get("type") != "tag":
            break
        record = api(f"git/tags/{obj['sha']}") or {}
        obj = record.get("object")
    raise KitError(f"{package}: tag {tag} does not resolve to a commit")


def check_pin(p: Parity) -> None:
    if GITHUB_RE.fullmatch(p.package):
        found = github_commit(p.package, p.version)
        if found != p.commit:
            raise KitError(f"{p.package}: tag {p.version} resolves to {found}, not {p.commit}")


def _need(table: dict, key: str, kind, where: str):
    value = table.get(key)
    if not isinstance(value, kind) or (kind is str and not value.strip()):
        raise KitError(f"parity.toml {where}: `{key}` is required ({kind.__name__})")
    return value


def load(root: Path) -> Parity:
    path = root / "parity.toml"
    if not path.is_file():
        raise KitError("parity.toml is missing (every port has one; see the kit's parity/README.md)")
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as error:
        raise KitError(f"parity.toml: {error}") from error
    unknown = set(data) - TOP_KEYS
    if unknown:
        raise KitError(f"parity.toml: unknown keys {sorted(unknown)}")
    if type(data.get("schema")) is not int or data["schema"] != 1:
        raise KitError("parity.toml: `schema = 1` is required")
    up = _need(data, "upstream", dict, "")
    regen = data.get("regenerate", {})
    if not isinstance(regen, dict):
        raise KitError("parity.toml: [regenerate] must be a table")
    fixtures = _need(data, "fixtures", dict, "")
    par = _need(data, "parity", dict, "")

    commit = _need(up, "commit", str, "[upstream]")
    if not SHA_RE.match(commit):
        raise KitError("parity.toml [upstream] commit must be a full 40-character commit SHA")
    url = _need(up, "url", str, "[upstream]")
    if not url.startswith("https://"):
        raise KitError("parity.toml [upstream] url must be https")
    package = _need(up, "package", str, "[upstream]")
    version = _need(up, "version", str, "[upstream]")
    if package.startswith("github.com/") and (
            not GITHUB_RE.fullmatch(package) or url != f"https://{package}" or not TAG_RE.fullmatch(version)):
        raise KitError("parity.toml [upstream] GitHub pin needs github.com/owner/repo, its https URL and a tag")
    porting = up.get("porting", "")
    if porting not in ("", "independent"):
        raise KitError('parity.toml [upstream] porting can only be "independent"')
    level = _need(par, "level", str, "[parity]")
    if level not in LEVELS:
        raise KitError(f"parity.toml [parity] level must be one of {LEVELS}")
    verified = par.get("verified")
    if not isinstance(verified, dt.date) or isinstance(verified, dt.datetime):
        raise KitError("parity.toml [parity] verified must be a date (verified = 2026-12-04)")
    count = fixtures.get("count")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise KitError("parity.toml [fixtures] count must be a whole number")
    source = fixtures.get("source", "self")
    if not isinstance(source, str) or (source != "self" and not SOURCE_RE.fullmatch(source)):
        raise KitError('parity.toml [fixtures] source must be "self" or '
                       '"github.com/bowerbird-si/<repo>@<40-hex sha>:<path>"')
    if source != "self" and ("environment" in data or "regenerate" in data):
        raise KitError("parity.toml: a package that follows another's fixtures has no [environment] or "
                       "[regenerate]; it inherits both from the owner at [fixtures] source")
    if source == "self":
        env = _need(data, "environment", dict, "")
        image = _need(env, "image", str, "[environment]")
        if not IMAGE_RE.fullmatch(image):
            raise KitError("parity.toml [environment] image must be pinned by digest: name:tag@sha256:<64 hex>")
    else:
        env, image = {}, ""
    outputs = _need(regen, "outputs", list, "[regenerate]") if source == "self" else []
    hand = regen.get("hand_maintained", [])
    if not isinstance(hand, list) or not all(isinstance(h, str) for h in hand):
        raise KitError("parity.toml [regenerate] hand_maintained must be a list of paths")
    unknown_regen = set(regen) - {"setup", "command", "outputs", "hand_maintained"}
    if unknown_regen:
        raise KitError(f"parity.toml [regenerate]: unknown keys {sorted(unknown_regen)}")
    command = _need(regen, "command", str, "[regenerate]") if source == "self" else regen.get("command", "")

    abilities = []
    seen = set()
    rows = data.get("ability", [])
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise KitError("parity.toml: abilities must be written as [[ability]] rows")
    for i, row in enumerate(rows):
        where = f"[[ability]] #{i + 1}"
        aid = _need(row, "id", str, where)
        if not ID_RE.match(aid):
            raise KitError(f"parity.toml {where}: id {aid!r} must be lowercase letters, digits, . _ : -")
        if aid in seen:
            raise KitError(f"parity.toml: duplicate ability id {aid!r}")
        seen.add(aid)
        unknown = set(row) - {"id", "upstream", "status", "core", "tests", "reason"}
        if unknown:
            raise KitError(f"parity.toml ability {aid}: unknown keys {sorted(unknown)}")
        status = _need(row, "status", str, f"ability {aid}")
        if status not in STATUSES:
            raise KitError(f"parity.toml ability {aid}: status must be one of {sorted(STATUSES)}")
        tests = row.get("tests", [])
        if not isinstance(tests, list) or not all(isinstance(t, str) for t in tests):
            raise KitError(f"parity.toml ability {aid}: tests must be a list of test references")
        core = row.get("core", False)
        if not isinstance(core, bool):
            raise KitError(f"parity.toml ability {aid}: core must be a boolean")
        abilities.append(Ability(id=aid, upstream=_need(row, "upstream", str, f"ability {aid}"), status=status,
                                 core=core, tests=tests,
                                 reason=str(row.get("reason", ""))))
    return Parity(
        path=path, package=package, version=version,
        commit=commit, license=_need(up, "license", str, "[upstream]"), url=url, image=image,
        php=str(env.get("php", "")), packages={str(k): str(v) for k, v in env.get("packages", {}).items()},
        command=command, setup=str(regen.get("setup", "")), outputs=[str(o) for o in outputs],
        hand_maintained=list(hand),
        fixture_count=count, fixture_source=source, fixture_path=str(fixtures.get("path", "")),
        level=level, verified=verified, abilities=abilities, porting=porting,
    )


def validate(p: Parity) -> list[str]:
    """Problems that make the parity claims untrue. Empty when the file is sound."""
    problems = []
    if not p.abilities:
        problems.append("parity.toml has no [[ability]] rows: list every upstream ability, `planned` at first")
    elif not any(a.core for a in p.abilities):
        problems.append("parity.toml must have at least one ability with core = true")
    for a in p.abilities:
        if a.status == "covered" and not a.tests:
            problems.append(f"ability {a.id} is covered but names no tests")
        for t in a.tests:
            path, *selector = re.split(r"::|#", t, maxsplit=1)
            if not path.strip() or not selector or not selector[0].strip():
                problems.append(f"ability {a.id}: {t!r} must name a specific test or case "
                                "(path::test_name or path#case-id)")
                continue
            target = (p.root / path).resolve()
            if Path(path).is_absolute() or not target.is_relative_to(p.root.resolve()):
                problems.append(f"ability {a.id}: test path {path} must be a relative path inside the package")
            elif not target.is_file():
                problems.append(f"ability {a.id}: test path {path} does not exist or is not a file")
            elif not _names_test(target, t[len(path)], selector[0].strip()):
                kind = "a test function" if t[len(path)] == ":" else "a case id"
                problems.append(f"ability {a.id}: {path} has no {kind} {selector[0].strip()!r}")
        if a.status == "diverged" and len(a.reason.strip()) < 15:
            problems.append(f"ability {a.id} is diverged: give the reason in a sentence (`reason`)")
    computed = p.computed_level()
    if LEVELS.index(p.level) > LEVELS.index(computed):
        problems.append(f"parity.toml claims level {p.level!r} but the matrix supports {computed!r}")
    for h in p.hand_maintained:
        if not any(h == o or h.startswith(o.rstrip("/") + "/") for o in p.outputs):
            problems.append(f"[regenerate] hand_maintained {h} must sit inside an output")
        elif not (p.root / h).is_file():
            problems.append(f"[regenerate] hand_maintained {h} does not exist")
    if p.fixture_source == "self":
        for out in p.outputs:
            if not (p.root / out).exists():
                problems.append(f"[regenerate] output {out} does not exist")
    elif not p.fixture_path or not (p.root / p.fixture_path).exists():
        problems.append("[fixtures] path must name the local copy of the shared fixtures")
    if p.verified > dt.date.today():
        problems.append("[parity] verified is in the future")
    return problems


def _names_test(path: Path, sep: str, name: str) -> bool:
    """Does the file declare that test (path::name) or hold that case id (path#id)?"""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return False
    if sep == "#":
        return json.dumps(name) in text
    func = name.split("/", 1)[0]
    pattern = rf"\bfn\s+{re.escape(func)}\s*[<(]|^func\s+{re.escape(func)}\s*\("
    return re.search(pattern, text, re.M) is not None


def badge(p: Parity) -> dict:
    """The shields.io endpoint JSON the docs site serves at /badges/<slug>/parity.json."""
    colours = {"full": "brightgreen", "core": "green", "partial": "yellow"}
    return {
        "schemaVersion": 1,
        "label": "PHP parity",
        "message": f"{p.level} · {p.fixture_count:,} fixtures · {p.upstream_short()}",
        "color": colours[p.level],
    }


def table(p: Parity, repo: str) -> str:
    """The README's parity section body (between the kit:parity markers)."""
    c = p.counts()
    total = sum(c.values())
    lines = [
        f"Follows [{p.package}]({p.url}) {p.version} (commit `{p.commit[:12]}`).",
        "",
        "| Parity level | Abilities | Covered | Diverged | Planned | PHP fixtures | Last verified |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        f"| {p.level} | {total} | {c['covered']} | {c['diverged']} | {c['planned']} | {p.fixture_count:,} | "
        f"{p.verified.isoformat()} |",
        "",
    ]
    env = [f"PHP {p.php}"] if p.php else []
    env += [f"{k} {v}" for k, v in sorted(p.packages.items())]
    if env:
        lines += [f"Fixtures are generated by PHP itself: {', '.join(env)}.", ""]
    matrix = github_main_url(repo, "parity.toml")
    lines.append(f"Every ability is listed in [`parity.toml`]({matrix}), with the tests that cover it or the "
                 "reason it differs.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------------------------
# The regeneration contract


def regenerate(p: Parity, local: bool = False) -> None:
    """Run the regeneration command, applying setup only inside the pinned image."""
    if p.fixture_source != "self":
        raise KitError("this package reads shared fixtures; refresh them with `kit parity sync`")
    env = {"KIT_UPSTREAM_REPOSITORY": p.package, "KIT_UPSTREAM_COMMIT": p.commit} if GITHUB_RE.fullmatch(p.package) else {}
    if p.image and not local:
        if not which("docker"):
            raise KitError("docker is needed to regenerate in the pinned image (or pass --local to use the "
                           "PHP on PATH; such fixtures are not normative and must not be committed)")
        uid, gid = os.getuid(), os.getgid()
        script = " && ".join(s for s in (p.setup, p.command) if s)
        # Runs as root so the setup step may install PHP extensions; the files it touches are handed back to
        # the caller afterwards, whatever the command's result.
        inner = f"({script}); rc=$?; chown -R {uid}:{gid} /work; exit $rc"
        run(["docker", "run", "--rm", "-v", f"{p.root}:/work", "-w", "/work", "-e", "COMPOSER_ALLOW_SUPERUSER=1",
             *(arg for key, value in env.items() for arg in ("-e", f"{key}={value}")),
             "--entrypoint", "sh", p.image, "-c", inner], cwd=p.root)
    else:
        run(p.command, cwd=p.root, env=env)


DIFF_LINES = 200


def check(p: Parity, local: bool = False) -> None:
    """Verify a follower's pinned mirror or regenerate and diff an owner's fixtures.

    For owners, on a difference it prints the changed files and the first lines of the diff, and, when
    KIT_ARTIFACTS_DIR is set (CI sets it), copies the regenerated outputs to <dir>/parity/ so the CI run
    can upload them for packages that can't run the pinned image locally.
    """
    if p.fixture_source != "self":
        problems = follower_check(p)
        if problems:
            raise KitError("the shared fixtures don't match the pinned owner:\n" + "\n".join(problems))
        print("✓ shared fixtures match the pinned owner")
        return
    regenerate(p, local=local)
    status = git(["status", "--porcelain", "--untracked-files=all", "--", *p.outputs], p.root)
    if not status:
        print("✓ committed fixtures match what PHP generates")
        return
    stat = git(["diff", "--stat", "--", *p.outputs], p.root)
    diff = git(["diff", "--unified=1", "--", *p.outputs], p.root).splitlines()
    shown = "\n".join(diff[:DIFF_LINES])
    more = f"\n… {len(diff) - DIFF_LINES} more diff lines" if len(diff) > DIFF_LINES else ""
    saved = save_outputs(p)
    raise KitError("regenerated fixtures differ from the committed ones:\n" + status + "\n" + stat +
                   "\n\nFirst differences:\n" + shown + more +
                   (f"\n\nThe regenerated outputs are saved in {saved} (uploaded by CI as the "
                    "`kit-parity-regenerated` artifact)." if saved else "") +
                   "\nRead the php-parity skill: commit them if the change is intended, otherwise fix the case.")


def save_outputs(p: Parity) -> Path | None:
    """Copy the regenerated outputs to $KIT_ARTIFACTS_DIR/parity/, keeping their paths."""
    base = os.environ.get("KIT_ARTIFACTS_DIR")
    if not base:
        return None
    dest = Path(base) / "parity"
    for out in p.outputs:
        src = p.root / out
        target = dest / out
        if src.is_dir():
            shutil.copytree(src, target, dirs_exist_ok=True)
        elif src.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    return dest


class _Owner:
    """The fixture owner's repository at the pinned commit, fetched into a temporary directory."""

    def __init__(self, source: str):
        m = SOURCE_RE.fullmatch(source)
        if not m:
            raise KitError('[fixtures] source is "self": this package owns its fixtures')
        self.repo, self.sha, self.path = m["repo"], m["sha"], m["path"]
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "owner"

    def __enter__(self) -> "_Owner":
        self.root.mkdir()
        try:
            git(["init", "-q"], self.root)
            git(["fetch", "-q", "--depth", "1", f"https://github.com/{self.repo}", self.sha], self.root)
            git(["checkout", "-q", "FETCH_HEAD"], self.root)
        except KitError as error:
            self._tmp.cleanup()
            raise KitError(f"could not fetch the fixture owner {self.repo}@{self.sha[:12]} (network needed): "
                           f"{str(error).splitlines()[-1]}") from error
        if not (self.root / self.path).is_dir():
            self._tmp.cleanup()
            raise KitError(f"{self.path} is not a directory in {self.repo} at {self.sha[:12]}")
        return self

    def __exit__(self, *exc) -> None:
        self._tmp.cleanup()

    @property
    def fixtures(self) -> Path:
        return self.root / self.path

    def parity(self) -> Parity:
        return load(self.root)


def _files(base: Path) -> dict[str, bytes]:
    return {f.relative_to(base).as_posix(): f.read_bytes() for f in sorted(base.rglob("*"))
            if f.is_file() and f.relative_to(base).as_posix() != "SOURCE"}


def _format_version(base: Path) -> str:
    manifest = base / "manifest.json"
    try:
        return str(json.loads(manifest.read_text()).get("format_version", ""))
    except (OSError, ValueError, AttributeError):
        return ""


def _set_count(path: Path, count: int) -> None:
    text = path.read_text()
    new, n = re.subn(r"(?ms)(^\[fixtures\][^\[]*?^count\s*=\s*)\d+", lambda m: f"{m.group(1)}{count}", text, count=1)
    if n != 1:
        raise KitError("could not update [fixtures] count in parity.toml")
    path.write_text(new)


def _sync_abilities(p: Parity, owner: Parity) -> tuple[list[str], list[str]]:
    """Append the owner's abilities the follower lacks, as planned rows. Existing rows keep their status and
    tests. Returns the added ids and the follower's ids the owner doesn't have."""
    mine = {a.id for a in p.abilities}
    added = [a for a in owner.abilities if a.id not in mine]
    extra = sorted(mine - {a.id for a in owner.abilities})
    if added:
        blocks = []
        for a in added:
            blocks.append("\n".join([
                "[[ability]]", f"id = {json.dumps(a.id)}", f"upstream = {json.dumps(a.upstream, ensure_ascii=False)}",
                'status = "planned"', f"core = {'true' if a.core else 'false'}"]))
        text = p.path.read_text().rstrip("\n")
        p.path.write_text(text + "\n\n" + "\n\n".join(blocks) + "\n")
    return [a.id for a in added], extra


def _same_upstream(p: Parity, owner: Parity) -> None:
    """A follower ports the same upstream release, under the same licence, as the fixture owner."""
    def pin(parity):
        version = parity.version if parity.package.startswith("github.com/") else parity.version.removeprefix("v")
        return parity.package, version, parity.commit, parity.license

    if pin(p) != pin(owner):
        raise KitError(f"[upstream] is {p.package} {p.version} ({p.license}) but the fixture owner's is "
                       f"{owner.package} {owner.version} ({owner.license}); copy the owner's [upstream] "
                       "package, version, commit and license, and re-check the licence rules (STANDARDS.md section 2)")


def sync(p: Parity) -> None:
    """Copy shared fixtures from their owner's repository at the pinned commit, with the owner's count."""
    dest = p.root / p.fixture_path
    old_format = _format_version(dest) if dest.is_dir() else ""
    with _Owner(p.fixture_source) as owner:
        owner_parity = owner.parity()
        _same_upstream(p, owner_parity)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(owner.fixtures, dest)
        new_format = _format_version(dest)
        _set_count(p.path, owner_parity.fixture_count)
        added, extra = _sync_abilities(p, owner_parity)
        (dest / "SOURCE").write_text(
            f"Copied unchanged from https://github.com/{owner.repo} at {owner.sha}, path {owner.path}.\n"
            "Written by `scripts/kit parity sync`; never edit these files.\n")
    print(f"✓ {p.fixture_path} synced from {owner.repo}@{owner.sha[:12]} "
          f"({owner_parity.fixture_count:,} fixtures)")
    if added:
        print(f"✓ added {len(added)} of the owner's abilities as planned rows (the ids are shared)")
    if extra:
        print(f"! these ability ids aren't the owner's: {', '.join(extra[:10])}; rename or remove them")
    if old_format and new_format != old_format:
        print(f"! the fixtures' format_version changed from {old_format} to {new_format}: check your runner")


def follower_check(p: Parity) -> list[str]:
    """A follower's copy equals the owner's fixtures, its count and ability ids match the owner's."""
    relative = Path(p.fixture_path)
    if not relative.parts or relative.is_absolute() or ".." in relative.parts:
        raise KitError("[fixtures] path must be a directory inside the package")
    problems = []
    with _Owner(p.fixture_source) as owner:
        theirs = _files(owner.fixtures)
        dest = p.root / p.fixture_path
        ours = _files(dest) if dest.is_dir() else {}
        for rel in sorted(set(theirs) | set(ours)):
            if theirs.get(rel) != ours.get(rel):
                state = "missing" if rel not in ours else "extra" if rel not in theirs else "changed"
                problems.append(f"{p.fixture_path}/{rel} is {state} compared with {owner.repo}@{owner.sha[:12]}; "
                                "run `scripts/kit parity sync`")
        owner_parity = owner.parity()
        try:
            _same_upstream(p, owner_parity)
        except KitError as error:
            problems.append(str(error))
        if owner_parity.fixture_count != p.fixture_count:
            problems.append(f"[fixtures] count is {p.fixture_count} but the owner's is "
                            f"{owner_parity.fixture_count}; run `scripts/kit parity sync`")
        mine = {a.id for a in p.abilities}
        owners = {a.id for a in owner_parity.abilities}
        if mine != owners:
            missing = sorted(owners - mine)[:10]
            extra = sorted(mine - owners)[:10]
            problems.append("the ability ids differ from the owner's (they are shared): "
                            + (f"missing {missing} " if missing else "") + (f"extra {extra}" if extra else ""))
    return problems


def badge_json(p: Parity) -> str:
    return json.dumps(badge(p), ensure_ascii=False)
