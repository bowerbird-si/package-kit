"""`kit.toml`: the kit pin and a package's settings for the kit."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import licences
from .util import KitError

LANGUAGES = {"rust", "go"}
KINDS = {"port", "original", "app-port"}
APP_TARGETS = ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu")
MAINTENANCE = {"active", "maintenance", "unmaintained"}
STATUSES = ["pre-release", "alpha", "beta", "stable"]
SERVICES = {"postgres", "redis", "mysql"}
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
NAME_RE = re.compile(r"^[a-z][a-z0-9-]*[a-z0-9]$")
WHY_PUNCTUATION = """.,;:'"()/&+-"""
AUTOLINK_RE = re.compile(r"(?:https?://|www\.)\S+", re.I)

KNOWN = {
    "kit": {"version", "commit"},
    "package": {"name", "slug", "language", "kind", "description", "status", "maintenance",
                "security_sensitive", "trust_line", "used_in_bowerbird", "laravel", "independent_crates", "license"},
    "app": {"bin", "binaries", "image", "targets"},
    "ci": {"services", "env", "skip", "run_examples", "test_386_exclude"},
    "oss_check": {"third_party", "allow_emails"},
    "readme": {"listed", "parity_badge", "scorecard_badge", "twin", "related"},
    "lifecycle": {"last_supported_framework", "successor", "security_reports"},
    "bench": {"command", "baseline", "notes"},
}


@dataclass(frozen=True)
class App:
    bin: str
    binaries: bool = True
    image: bool = True
    targets: tuple[str, ...] = APP_TARGETS


@dataclass(frozen=True)
class RelatedPackage:
    package: str
    why: str


@dataclass
class KitToml:
    path: Path
    kit_version: str
    kit_commit: str
    name: str
    slug: str
    language: str
    kind: str
    description: str
    license: str = "MIT"
    status: str = "pre-release"
    maintenance: str = "active"
    security_sensitive: bool = False
    trust_line: bool = False
    used_in_bowerbird: bool = False
    laravel: bool = True
    independent_crates: bool = False
    services: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    skip: dict[str, str] = field(default_factory=dict)
    run_examples: list[str] = field(default_factory=list)
    test_386_exclude: list[str] = field(default_factory=list)
    third_party: list[str] = field(default_factory=list)
    allow_emails: list[str] = field(default_factory=list)
    lifecycle: dict[str, str] = field(default_factory=dict)

    app: App | None = None
    readme_twin: str | None = None
    related: tuple[RelatedPackage, ...] = ()

    @property
    def twin_language(self) -> str:
        return "go" if self.language == "rust" else "rust"

    @property
    def twin(self) -> str | None:
        return self.readme_twin or _automatic_twin(self.name, self.language)

    @property
    def root(self) -> Path:
        return self.path.parent

    @property
    def is_port(self) -> bool:
        return self.kind in {"port", "app-port"}


def _type(value, kind, where: str):
    if not isinstance(value, kind):
        raise KitError(f"{where} must be a {kind.__name__ if isinstance(kind, type) else kind}")
    return value


def _automatic_twin(name: str, language: str) -> str | None:
    prefix = f"laravel-{language}-"
    if name.startswith(prefix):
        other = "go" if language == "rust" else "rust"
        return f"laravel-{other}-{name.removeprefix(prefix)}"
    return None


def _repo_name(value, where: str, own_name: str) -> str:
    name = _type(value, str, where)
    if not NAME_RE.fullmatch(name):
        raise KitError(f"{where} {name!r}: use a repository name with lowercase letters, digits and hyphens")
    if name == own_name:
        raise KitError(f"{where} must not name this package ({own_name})")
    return name


def _related(settings: dict, own_name: str, twin: str | None) -> tuple[RelatedPackage, ...]:
    entries = _type(settings.get("related", []), list, "kit.toml [readme] related")
    if len(entries) > 6:
        raise KitError("kit.toml [readme] related allows at most 6 entries")
    seen = set()
    related = []
    for i, entry in enumerate(entries, 1):
        where = f"kit.toml [[readme.related]] entry {i}"
        _type(entry, dict, where)
        unknown = set(entry) - {"package", "why"}
        if unknown:
            raise KitError(f"{where}: unknown keys: {', '.join(sorted(unknown))}")
        name = _repo_name(entry.get("package"), f"{where} package", own_name)
        if name == twin:
            raise KitError(f"{where}: {name} is the twin; do not list it again")
        if name in seen:
            raise KitError(f"{where}: duplicate package {name}")
        seen.add(name)
        why = _type(entry.get("why"), str, f"{where} why")
        if not why.strip() or len(why) > 80 or why.splitlines() != [why]:
            raise KitError(f"{where} why must be one non-empty line of at most 80 characters")
        why = why.strip()
        if why.endswith("."):
            raise KitError(f"{where} why must not end with a period")
        if why.startswith("-") or any(
            not (char.isalpha() or char.isdecimal() or char in " " + WHY_PUNCTUATION) for char in why
        ):
            raise KitError(f"{where} why must be plain text: use letters, digits, spaces and punctuation "
                           f"{WHY_PUNCTUATION!r}, with no leading hyphen")
        if AUTOLINK_RE.search(why):
            raise KitError(f"{where} why must not contain a link")
        related.append(RelatedPackage(name, why))
    return tuple(related)


def _test_386_exclude(ci: dict, language: str) -> list[str]:
    where = "kit.toml [ci] test_386_exclude"
    if "test_386_exclude" not in ci:
        return []
    if language != "go":
        raise KitError(f"{where} is only for Go packages")
    patterns = _type(ci["test_386_exclude"], list, where)
    seen = set()
    for pattern in patterns:
        _type(pattern, str, f"{where} entry")
        parts = pattern.removeprefix("./").split("/")
        if parts[-1] == "...":
            parts.pop()
        if (not pattern.startswith("./") or re.search(r"[\s\\:\x00-\x1f\x7f]", pattern)
                or any(not part or ".." in part for part in parts)):
            raise KitError(f"{where} {pattern!r}: use a module-relative Go package pattern "
                           "starting with ./, with ... only as the final component and no ..")
        if pattern in seen:
            raise KitError(f"{where}: duplicate pattern {pattern!r}")
        seen.add(pattern)
    return patterns


def load(root: Path) -> KitToml:
    path = root / "kit.toml"
    if not path.is_file():
        raise KitError(f"{root}: no kit.toml. Generate a package with `kit new`, or adopt the kit with "
                       "`kit upgrade --adopt`.")
    return parse(path, path.read_text())


def parse(path: Path, text: str) -> KitToml:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise KitError(f"kit.toml: {error}") from error
    for section, value in data.items():
        if section not in KNOWN:
            raise KitError(f"kit.toml: unknown section [{section}]")
        _type(value, dict, f"kit.toml [{section}]")
        unknown = set(value) - KNOWN[section]
        if unknown:
            raise KitError(f"kit.toml: unknown keys in [{section}]: {', '.join(sorted(unknown))}")
    kit = data.get("kit", {})
    pkg = data.get("package", {})
    ci = data.get("ci", {})
    oss = data.get("oss_check", {})

    version = _type(kit.get("version"), str, "kit.toml [kit] version")
    commit = _type(kit.get("commit"), str, "kit.toml [kit] commit")
    if not VERSION_RE.match(version):
        raise KitError("kit.toml [kit] version must look like 0.1.0")
    if not SHA_RE.match(commit):
        raise KitError("kit.toml [kit] commit must be a full 40-character commit SHA")

    name = _type(pkg.get("name"), str, "kit.toml [package] name")
    if not NAME_RE.fullmatch(name):
        raise KitError(f"kit.toml [package] name {name!r}: lowercase letters, digits and hyphens")
    slug = _type(pkg.get("slug"), str, "kit.toml [package] slug")
    if not SLUG_RE.match(slug):
        raise KitError(f"kit.toml [package] slug {slug!r}: 2-31 lowercase letters, digits and hyphens")
    language = _type(pkg.get("language"), str, "kit.toml [package] language")
    if language not in LANGUAGES:
        raise KitError(f"kit.toml [package] language must be one of {sorted(LANGUAGES)}")
    license_ = "MIT"
    if "license" in pkg:
        if language != "go":
            raise KitError("kit.toml [package] license is only for Go; Rust uses Cargo.toml")
        license_expr = _type(pkg["license"], str, "kit.toml [package] license")
        try:
            license_, _ = licences.go_licence(license_expr)
        except (ValueError, RecursionError) as error:
            raise KitError(f"kit.toml [package] license: {error}") from None
    kind = _type(pkg.get("kind"), str, "kit.toml [package] kind")
    if kind not in KINDS:
        raise KitError(f"kit.toml [package] kind must be one of {sorted(KINDS)}")
    app = None
    if kind == "app-port":
        if language != "rust":
            raise KitError("kit.toml app-port requires Rust")
        settings = data.get("app", {})
        binary = _type(settings.get("bin"), str, "kit.toml [app] bin")
        if not NAME_RE.fullmatch(binary):
            raise KitError("kit.toml [app] bin must be a lowercase crate name")
        targets = _type(settings.get("targets", list(APP_TARGETS)), list, "kit.toml [app] targets")
        if (not targets or any(target not in APP_TARGETS for target in targets)
                or len(targets) != len(set(targets))):
            raise KitError(f"kit.toml [app] targets must select distinct targets from {APP_TARGETS}")
        app = App(binary, _type(settings.get("binaries", True), bool, "kit.toml [app] binaries"),
                  _type(settings.get("image", True), bool, "kit.toml [app] image"), tuple(targets))
    elif "app" in data:
        raise KitError("kit.toml [app] requires kind = app-port")
    status = pkg.get("status", "pre-release")
    if status not in STATUSES:
        raise KitError(f"kit.toml [package] status must be one of {STATUSES}")
    maintenance = pkg.get("maintenance", "active")
    if maintenance not in MAINTENANCE:
        raise KitError(f"kit.toml [package] maintenance must be one of {sorted(MAINTENANCE)}")
    flags = {}
    for flag, default in (("security_sensitive", False), ("trust_line", False), ("used_in_bowerbird", False),
                          ("laravel", True), ("independent_crates", False)):
        flags[flag] = _type(pkg.get(flag, default), bool, f"kit.toml [package] {flag}")

    if flags["independent_crates"] and (language != "rust" or kind != "original"):
        raise KitError("kit.toml [package] independent_crates requires an original Rust package")

    lifecycle = _type(data.get("lifecycle", {}), dict, "kit.toml [lifecycle]")
    for key, value in lifecycle.items():
        if not isinstance(value, str) or not value.strip():
            raise KitError(f"kit.toml [lifecycle] {key} must be a non-empty string")
    if maintenance == "unmaintained":
        missing = KNOWN["lifecycle"] - set(lifecycle)
        if missing:
            raise KitError("kit.toml: an unmaintained package records [lifecycle] " + ", ".join(sorted(missing)))

    services = _type(ci.get("services", []), list, "kit.toml [ci] services")
    for service in services:
        if service not in SERVICES:
            raise KitError(f"kit.toml [ci] services: {service!r} is not one of {sorted(SERVICES)}")
    env = _type(ci.get("env", {}), dict, "kit.toml [ci.env]")
    skip = _type(ci.get("skip", {}), dict, "kit.toml [ci.skip]")
    for step, reason in skip.items():
        if not isinstance(reason, str) or len(reason.strip()) < 10:
            raise KitError(f"kit.toml [ci.skip] {step}: give the reason as a sentence")

    readme = data.get("readme", {})
    twin = _repo_name(readme["twin"], "kit.toml [readme] twin", name) if "twin" in readme else None

    return KitToml(
        path=path, kit_version=version, kit_commit=commit, name=name, slug=slug, language=language, kind=kind,
        description=_type(pkg.get("description", ""), str, "kit.toml [package] description"),
        license=license_, status=status, maintenance=maintenance, app=app, **flags,
        readme_twin=twin, related=_related(readme, name, twin or _automatic_twin(name, language)),
        services=services, env={str(k): str(v) for k, v in env.items()}, skip=skip,
        run_examples=_type(ci.get("run_examples", []), list, "kit.toml [ci] run_examples"),
        test_386_exclude=_test_386_exclude(ci, language),
        third_party=_type(oss.get("third_party", []), list, "kit.toml [oss_check] third_party"),
        allow_emails=_type(oss.get("allow_emails", []), list, "kit.toml [oss_check] allow_emails"),
        lifecycle={str(k): str(v) for k, v in lifecycle.items()},
    )


def set_pin(path: Path, version: str, commit: str) -> None:
    """Rewrite the [kit] version and commit in place, keeping the rest of the file as written."""
    text = path.read_text()
    section = re.search(r"(?ms)^\[kit\]\s*$(.*?)(?=^\[|\Z)", text)
    if not section:
        raise KitError("kit.toml has no [kit] section")
    body = section.group(1)
    body = re.sub(r'(?m)^version\s*=\s*"[^"]*"', f'version = "{version}"', body, count=1)
    body = re.sub(r'(?m)^commit\s*=\s*"[^"]*"', f'commit = "{commit}"', body, count=1)
    path.write_text(text[: section.start(1)] + body + text[section.end(1):])
