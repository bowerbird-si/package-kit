"""`kit new`: generate a package repository from the templates.

Templates live in templates/<layer>/; the layers are common, then the language (rust, go), then the kind
(port, original). A file ending in `.tmpl` is rendered and loses the suffix; other files are copied.
`__crate__` and `__pkg__` in paths become the crate or Go package name.

Template syntax: `{{var}}`, `{{#flag}}…{{/flag}}` (kept when flag is true), `{{^flag}}…{{/flag}}` (kept
when false). A tag alone on its line takes the line with it.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import urllib.error
import urllib.request
from pathlib import Path

from . import crates_io, licences, parity, readme, skills
from .util import KIT_ROOT, KitError, git, kit_commit, kit_dirty, kit_version

TEMPLATES = KIT_ROOT / "templates"
DEFAULT_PHP_IMAGE = ("dunglas/frankenphp:1.13.1-php8.4-bookworm"
                     "@sha256:433c1d21d37e256069cd65fbb475cc0d2f75240e49a20584712bbe155b033814")
DEFAULT_GO = "1.27"
DEFAULT_RUST_FRAMEWORK = "0.4"
DEFAULT_GO_FRAMEWORK = "v0.4.0"
EXECUTABLE = {"scripts/kit", "conformance/generate.sh"}
SECTION_RE = re.compile(r"\{\{([#^])(\w+)\}\}(.*?)\{\{/\2\}\}", re.S)
VAR_RE = re.compile(r"(?<!\$)\{\{(\w+)\}\}")


def render(text: str, ctx: dict) -> str:
    text = re.sub(r"(?m)^[ \t]*(\{\{[#^/]\w+\}\})[ \t]*\n", r"\1", text)
    while True:
        new = SECTION_RE.sub(lambda m: m.group(3) if bool(ctx.get(m.group(2))) == (m.group(1) == "#") else "",
                             text)
        if new == text:
            break
        text = new

    def var(m: re.Match) -> str:
        key = m.group(1)
        if key not in ctx:
            raise KitError(f"template variable {{{{{key}}}}} is not defined")
        value = ctx[key]
        return str(value).lower() if isinstance(value, bool) else str(value)

    return VAR_RE.sub(var, text)


def packagist(package: str, version: str) -> dict:
    """The upstream's commit, licence and source URL for a release, from Packagist."""
    url = f"https://repo.packagist.org/p2/{package}.json"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "bowerbird-kit"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return {}
    for release in _expand(data.get("packages", {}).get(package, [])):
        if release.get("version", "").lstrip("v") == version.lstrip("v"):
            source = release.get("source") or {}
            repo = re.sub(r"\.git$", "", source.get("url", ""))
            # Several licences on Packagist mean the user may choose any of them.
            licences = release.get("license") or []
            commit = source.get("reference", "")
            return {"commit": commit,
                    "license": licences[0] if len(licences) == 1 else " OR ".join(f"({x})" for x in licences),
                    "license_text": licence_text(repo, commit),
                    "url": repo, "version": release["version"]}
    return {}


def licence_text(repo: str, commit: str) -> str:
    """The upstream's licence file at the pinned commit, for NOTICE; "" when it can't be fetched."""
    match = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+)", repo)
    if not match or not re.fullmatch(r"[0-9a-f]{40}", commit):
        return ""
    for name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "LICENCE", "LICENCE.md", "COPYING"):
        url = f"https://raw.githubusercontent.com/{match.group(1)}/{commit}/{name}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "bowerbird-kit"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read(256 * 1024 + 1)
        except (urllib.error.URLError, TimeoutError):
            continue
        if len(raw) > 256 * 1024:
            print(f"! {name} of {match.group(1)} is over 256 KiB; copy it into NOTICE by hand")
            return ""
        if text := raw.decode("utf-8", "replace").strip():
            return text
    return ""


def _expand(releases: list) -> list:
    """Packagist's p2 lists are minified: each release repeats only what changed since the previous one."""
    expanded, previous = [], {}
    for release in releases:
        current = {**previous, **release}
        current = {k: v for k, v in current.items() if v != "__unset"}
        expanded.append(current)
        previous = current
    return expanded


def latest_go_patch(minor: str) -> str:
    """The newest stable Go release of a minor (`1.27` gives `go1.27.4`), or "" when go.dev can't be reached."""
    try:
        req = urllib.request.Request("https://go.dev/dl/?mode=json", headers={"User-Agent": "bowerbird-kit"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            releases = json.load(resp)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return ""
    for release in releases:
        version = release.get("version", "")
        if release.get("stable") and re.fullmatch(rf"go{re.escape(minor)}\.\d+", version):
            return version
    return ""


def findability(ctx: dict, thing: str) -> None:
    """Keywords, the summary and the crate description that let people (and agents) find a port by its PHP name.

    A port's summary names the upstream, and its keywords hold `laravel`, the domain and the PHP vendor and
    package names (STANDARDS.md 16).
    """
    words = ["laravel"] if ctx["laravel"] else []
    words.append(crates_io.keyword(thing))
    rest = ctx["description"]
    if ctx["port"]:
        package = ctx["upstream_package"]
        lang = ctx["lang_name"]
        independent = ctx["independent"]
        prefix = parity.description_prefix(lang, independent)
        words += crates_io.upstream_keywords(parity.upstream_name(package))
        # Accept either wording so a supplied description can be rendered with the correct prefix.
        leads = "|".join(parity.description_pattern(parity.description_prefix(lang, mode), package)
                         for mode in (False, True))
        rest = re.sub(rf"^(?:{leads})(?=[:\s]|\.$)\s*:?\s*", "", rest, flags=re.IGNORECASE)
        if len(rest) > 1 and rest[1].islower():
            rest = rest[0].lower() + rest[1:]  # keep acronyms such as PHP
        details = f": {rest}" if rest != "." else rest
        ctx["summary"] = f"{prefix} {package}{details}"
        ctx["readme_lead"] = f"{prefix} [`{package}`]({ctx['upstream_url']}){details}"
        ctx["go_doc_sentence"] = ("is an " + ctx["summary"][0].lower() + ctx["summary"][1:]
                                  if independent else "is a " + ctx["summary"])
    else:
        ctx["summary"] = ctx["readme_lead"] = rest
        ctx["go_doc_sentence"] = f"is the {ctx['name']} module: {rest}"
    keywords = list(dict.fromkeys(filter(None, words)))[:crates_io.MAX_KEYWORDS]
    ctx["keywords"] = ", ".join(f'"{k}"' for k in keywords)
    ctx["crate_description"] = ctx["summary"] + (" Community package, not affiliated with Laravel."
                                                 if ctx["laravel"] else "")
    topics = ["laravel", f"laravel-{ctx['lang']}", ctx["lang"], thing] if ctx["laravel"] else [ctx["lang"], thing]
    if ctx["port"]:
        topics.append(parity.upstream_topic(ctx["upstream_package"]))
    ctx["topics"] = " ".join(dict.fromkeys(topics))


def context(args) -> dict:
    name, lang, kind = args.name, args.lang, args.kind
    laravel = not args.no_laravel
    prefix = f"laravel-{lang}-"
    app_port = kind == "app-port"
    if app_port and lang != "rust":
        raise KitError("app-port requires Rust")
    blade_companion = lang == "rust" and name.startswith("oxblade-")
    if laravel and not app_port and not blade_companion and not name.startswith(prefix):
        raise KitError(f"a Laravel {lang} package is named {prefix}<thing>"
                       + (" or oxblade-<thing> for a Blade companion" if lang == "rust" else "")
                       + " (or pass --no-laravel)")
    if not re.fullmatch(r"[a-z][a-z0-9-]*[a-z0-9]", name):
        raise KitError("the name is lowercase letters, digits and hyphens")
    if kind in {"port", "app-port"} and not args.upstream:
        raise KitError("a port needs --upstream vendor/package@version or github.com/owner/repo@tag")
    thing = name.removeprefix(prefix) if laravel else name
    # The docs site's slug: Rust drops the prefix (format), Go keeps `go-` (go-captcha), originals keep their name.
    slug = args.slug or (thing if not laravel or lang == "rust" else f"go-{thing}")
    requested_licence = getattr(args, "license", None)
    expression = "MIT" if requested_licence is None else requested_licence
    try:
        if lang == "go":
            expression, bundled_ids = licences.go_licence(expression, known_ids=True)
        else:
            bundled_ids = licences.rust_licence_ids(expression)
            expression = " AND ".join(("MIT", *bundled_ids))
    except ValueError as error:
        raise KitError(f"--license {error}") from None
    commit = kit_commit()
    if not commit:
        raise KitError("run kit new from a git checkout of the kit, so the package can pin its commit")
    if kit_dirty():
        print("! the kit checkout has uncommitted changes; the package pins its last commit")
    today = dt.date.today()
    description = (args.description or f"TODO: one sentence on what {name} does.").rstrip(".") + "."
    lang_name = {"rust": "Rust", "go": "Go"}[lang]
    framework = f"Laravel for {lang_name}" if laravel else lang_name
    go_package = re.sub(r"[^a-z0-9]", "", thing)
    ctx = {
        "name": name, "slug": slug, "lang": lang, "kind": kind, "description": description,
        "laravel": laravel, "security_sensitive": bool(args.security_sensitive),
        "license_expression": expression, "go_license": lang == "go" and requested_licence is not None,
        "bundled_ids": bundled_ids, "ship_notice": kind != "original" or bool(bundled_ids),
        "port": kind in {"port", "app-port"}, "app_port": app_port, "app_image": app_port, "app_bin": name, "original": kind == "original", "rust": lang == "rust", "go": lang == "go",
        "kit_commit": commit, "kit_version": kit_version(), "year": today.year, "today": today.isoformat(),
        "lang_name": lang_name, "framework_name": framework,
        "toolchain_name": "Rust (with rustup)" if lang == "rust" else f"Go {DEFAULT_GO} or newer",
        "crate": f"{name}-core" if app_port else name,
        "crate_ident": (name + ("-core" if app_port else "")).replace("-", "_"),
        "categories": '"web-programming"',
        "module": f"github.com/bowerbird-si/{name}", "go_package": go_package, "go_version": DEFAULT_GO,
        "rust_framework_version": DEFAULT_RUST_FRAMEWORK, "go_framework_version": DEFAULT_GO_FRAMEWORK,
        "php_image": DEFAULT_PHP_IMAGE, "php_version": "8.4",
    }
    if ctx["port"]:
        from .parity import GITHUB_RE, github_commit
        package, _, version = args.upstream.partition("@")
        github = bool(GITHUB_RE.fullmatch(package))
        ctx["github_upstream"] = github
        if github:
            from .release_setup import GitHub
            pin = github_commit(package, version)
            url = f"https://{package}"
            licence = GitHub(package.removeprefix("github.com/"), None, public=True)(f"license?ref={pin}") or {}
            info = {"url": url, "commit": pin, "license": (licence.get("license") or {}).get("spdx_id"),
                    "license_text": licence_text(url, pin)}
        else:
            if not re.fullmatch(r"[a-z0-9_.-]+/[a-z0-9_.-]+", package) or not version:
                raise KitError("--upstream is vendor/package@version or github.com/owner/repo@tag")
            info = packagist(package, version)
        if not info:
            print(f"! could not look up {package} {version} on Packagist; fill in [upstream] in parity.toml")
        upstream_version = info.get("version", version)
        ctx.update({
            "upstream_package": package, "upstream_version": upstream_version,
            "parity_version": upstream_version if github else upstream_version.removeprefix("v"),
            "upstream_commit": info.get("commit") or "0" * 40,
            "upstream_license": info.get("license") or "NOASSERTION",
            "upstream_license_text": info.get("license_text") or "Copy the upstream LICENSE text here, unchanged.",
            "upstream_url": info.get("url") or f"https://packagist.org/packages/{package}",
        })
    else:
        ctx.update({k: "" for k in ("upstream_package", "upstream_version", "upstream_commit",
                                    "upstream_license", "upstream_license_text", "upstream_url")})
    licence_kind = licences.classify(ctx["upstream_license"]) if ctx["port"] else ""
    ctx.update(translate=licence_kind == "translate", independent=licence_kind == "independent",
               licence_pending=licence_kind == "unknown")
    if licence_kind == "unknown":
        print(f"! the upstream licence {ctx['upstream_license']!r} isn't one the kit can classify; read the "
              "port-package skill and ask a maintainer before anyone reads the PHP source")
    source = getattr(args, "fixtures_from", None)
    if source and not ctx["port"]:
        raise KitError("--fixtures-from is for ports")
    if source:
        from .parity import SOURCE_RE
        if not SOURCE_RE.fullmatch(source):
            raise KitError("--fixtures-from is github.com/bowerbird-si/<repo>@<40-hex sha>:<path>")
    ctx.update({"follower": bool(source), "owner": ctx["port"] and not source, "fixtures_source": source or "",
                "fixtures_path": "testdata/conformance" if lang == "go" else "conformance/fixtures"})
    # The toolchain that builds and runs the tools: the newest patch of the minimum Go minor. It doesn't bind
    # importers; `go` stays the minimum that `kit ci minimum` tests.
    ctx["go_toolchain"] = latest_go_patch(DEFAULT_GO) if lang == "go" else ""
    ctx.setdefault("regen_command", "conformance/generate.sh")
    ctx.setdefault("regen_output", "conformance/fixtures")
    findability(ctx, thing)
    ctx["quickstart_rust"] = render(QUICKSTART_RUST, ctx).rstrip("\n")
    ctx["quickstart_go"] = render(QUICKSTART_GO, ctx).rstrip("\n")
    return ctx


QUICKSTART_RUST = """//! Quick start: the README shows this program, and CI builds and runs it.

fn main() {
    println!("{{crate}} {}", {{crate_ident}}::version());
}
"""

QUICKSTART_GO = """package {{go_package}}_test

import (
\t"fmt"

\t"{{module}}"
)

// The quick start: the README shows this example, and CI runs it.
func Example() {
\tfmt.Println({{go_package}}.Version != "")
\t// Output: true
}
"""


def layers(lang: str, kind: str) -> list[Path]:
    base = [TEMPLATES / "common", TEMPLATES / lang]
    return base + ([TEMPLATES / "port"] if kind == "app-port" else []) + [TEMPLATES / kind]


def generate(dest: Path, ctx: dict) -> list[str]:
    written = []
    for layer in layers(ctx["lang"], ctx["kind"]):
        for src in sorted(layer.rglob("*")):
            if src.is_dir():
                continue
            rel = src.relative_to(layer).as_posix()
            if ctx.get("github_upstream") and rel == "conformance/php/composer.json.tmpl":
                continue
            if ctx.get("follower") and rel.startswith("conformance/"):
                continue  # a follower has no PHP oracle of its own: its fixtures come from the owner
            rel = rel.replace("__crate__", ctx["crate"]).replace("__bin__", ctx.get("app_bin", "")).replace("__pkg__", ctx["go_package"])
            if rel.endswith(".tmpl"):
                rel = rel[: -len(".tmpl")]
                body = render(src.read_text(), ctx)
                if rel.endswith(".md"):
                    body = re.sub(r"\n{3,}", "\n\n", body)
                data = body.encode()
            else:
                data = src.read_bytes()
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            if rel in EXECUTABLE or os.access(src, os.X_OK):
                target.chmod(0o755)
            written.append(rel)
    return written


def bundled_licence_placeholders(dest: Path, ctx: dict) -> list[str]:
    ids = ctx["bundled_ids"]
    if not ids:
        return []
    if ctx["go"]:
        directories = [dest]
    else:
        crates = [ctx["crate"]] + ([ctx["app_bin"]] if ctx["app_port"] else [])
        directories = [dest / "crates" / crate for crate in crates]
    upstream = dest / "NOTICE"
    upstream_notice = upstream.read_text().rstrip() if upstream.is_file() else ""
    sections = [f"Third-party material\nLicence: {identifier}\n"
                f"TODO: record the source and preserve its notices (see LICENSES/{identifier}.txt)."
                for identifier in ids]
    notice_text = "\n\n--------------------------------------------------------------------------------\n".join(
        text for text in [upstream_notice, *sections] if text) + "\n"
    written = []
    for directory in directories:
        notice = directory / "NOTICE"
        notice.write_text(notice_text)
        written.append(notice.relative_to(dest).as_posix())
        texts = directory / "LICENSES"
        texts.mkdir()
        for identifier in ids:
            path = texts / f"{identifier}.txt"
            path.touch()  # An empty placeholder fails oss-check until the actual licence text is added.
            written.append(path.relative_to(dest).as_posix())
    return written


def finish(dest: Path, ctx: dict) -> None:
    """Vendored skills, links and the generated README sections."""
    skills.vendor(dest)
    link = dest / ".claude" / "skills"
    link.parent.mkdir(parents=True, exist_ok=True)
    if not link.is_symlink():
        link.symlink_to("../.agents/skills")
    if ctx["lang"] == "rust":
        crates = [ctx["crate"]] + ([ctx["app_bin"]] if ctx.get("app_port") else [])
        for crate in crates:
            crate_dir = dest / "crates" / crate
            for f in ("README.md", "LICENSE") + (("NOTICE",) if ctx["port"] else ()):
                target = crate_dir / f
                if not target.exists():
                    target.symlink_to(f"../../{f}")


def main(args) -> int:
    ctx = context(args)
    dest = Path(args.dir or ctx["name"]).resolve()
    if dest.exists() and any(dest.iterdir()):
        raise KitError(f"{dest} exists and is not empty")
    dest.mkdir(parents=True, exist_ok=True)
    written = set(generate(dest, ctx))
    written.update(bundled_licence_placeholders(dest, ctx))
    git(["init", "-q", "-b", "main"], dest)
    finish(dest, ctx)
    if ctx["follower"]:
        from . import parity
        try:
            parity.sync(parity.load(dest))
        except KitError as error:
            (dest / ctx["fixtures_path"]).mkdir(parents=True, exist_ok=True)
            print(f"! could not copy the shared fixtures yet ({error}); run `scripts/kit parity sync` later")
    from . import config
    readme.write(dest, config.load(dest))
    print(f"✓ generated {ctx['name']} ({ctx['lang']}, {ctx['kind']}) in {dest}: {len(written)} files")
    print("Next:")
    print(f"  cd {dest}")
    if ctx["description"].startswith("TODO"):
        print("  write the description in kit.toml, README.md and the manifest")
    if ctx["port"]:
        print("  fill parity.toml with every ability of the PHP package (the port-package skill)")
    else:
        print("  write design/SPEC.md (the new-package skill)")
    print("  If you bundle third-party data or code, add its licence text under LICENSES/ and list it in "
          "the licence expression (STANDARDS.md section 2).")
    print("  scripts/kit ci")
    print("  git add -A && git commit -m 'chore: scaffold the package from the kit'")
    return 0
