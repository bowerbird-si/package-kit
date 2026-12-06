"""Runs the docs site's own validator (bowerbird-si/docs, scripts/sync.py) over a package's docs/.

The kit doesn't keep a second validator: it fetches the docs site at a pinned commit and runs its
`check-package` command on the package's checkout, with the catalogue entry built from kit.toml. That
builds the package's pages exactly as a publish would, in a scratch directory, and reports the errors.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from .config import SLUG_RE, KitToml
from .util import KIT_ROOT, KitError, git

CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "bowerbird-kit"


def fetch_docs(repo: str, sha: str, network: bool) -> Path:
    target = CACHE / f"docs-{sha}"
    if (target / "scripts" / "sync.py").is_file():
        return target
    if not network:
        raise KitError(f"the docs site's validator ({repo}@{sha[:12]}) is not cached")
    tmp = Path(tempfile.mkdtemp(prefix="docs-", dir=_mkcache()))
    try:
        git(["init", "-q"], tmp)
        git(["fetch", "-q", "--depth", "1", f"https://github.com/{repo}", sha], tmp)
        git(["checkout", "-q", "FETCH_HEAD"], tmp)
    except (KitError, OSError) as error:
        shutil.rmtree(tmp, ignore_errors=True)
        raise KitError(f"could not fetch the docs site's validator: {error}") from error
    try:
        tmp.rename(target)
    except OSError:
        # Another run fetched the same commit first: use its copy.
        shutil.rmtree(tmp, ignore_errors=True)
        if not (target / "scripts" / "sync.py").is_file():
            raise KitError(f"could not fetch the docs site's validator into {target}") from None
    return target


def catalogue_slugs(repo: str, sha: str, network: bool) -> dict[str, str]:
    """The pinned catalogue's repository-to-slug mapping."""
    try:
        docs = fetch_docs(repo, sha, network)
        catalogue = tomllib.loads((docs / "packages.toml").read_text())
    except (OSError, ValueError) as error:
        raise KitError(f"could not read the pinned docs catalogue: {error}") from error
    return {entry["repo"]: entry["slug"] for entry in catalogue.get("package", [])
            if isinstance(entry, dict) and isinstance(entry.get("repo"), str)
            and isinstance(entry.get("slug"), str) and SLUG_RE.fullmatch(entry["slug"])}


def _mkcache() -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE


def _toml(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_toml(k)} = {_toml(v)}" for k, v in value.items()) + " }"
    return json.dumps(str(value), ensure_ascii=False)


def entry(root: Path, cfg: KitToml) -> str:
    """The package's catalogue entry, as the docs site's `check-package --entry` reads it, from kit.toml."""
    based_on = [{"name": cfg.name, "url": f"https://github.com/bowerbird-si/{cfg.name}",
                 "role": "Validation of the package's own docs."}]
    if cfg.is_port and (root / "parity.toml").is_file():
        from . import parity
        try:
            p = parity.load(root)
            based_on = [{"name": p.package, "url": p.url, "role": "The PHP package this port follows."}]
        except KitError:
            pass
    artifact_licenses = {}
    if cfg.language == "rust" and (root / "Cargo.toml").is_file():
        from . import oss_check
        top, members = oss_check.cargo_manifests(root)
        published = [m for _, m in members if oss_check.publishable(m)]
        artifacts = [m["package"]["name"] for m in published]
        for manifest in published:
            licence = oss_check._field(manifest, top, "license")
            if licence != "MIT" and oss_check.icon_licence_files(manifest, top, cfg):
                artifact_licenses[manifest["package"]["name"]] = licence
    elif (root / "go.mod").is_file():
        from . import oss_check
        artifacts = [oss_check.go_module(root)]
    else:
        artifacts = [cfg.name]
    fields = {"slug": cfg.slug, "name": cfg.name, "title": cfg.name, "summary": cfg.description or cfg.name,
              "artifacts": artifacts or [cfg.name],
              "used_in_bowerbird": cfg.used_in_bowerbird, "trust_line": cfg.trust_line,
              "maintenance": cfg.maintenance}
    if cfg.language == "go":
        fields["license"] = cfg.license
    if artifact_licenses:
        fields.update(license="MIT", artifact_licenses=artifact_licenses)
    lines = ["[[package]]"] + [f"{k} = {_toml(v)}" for k, v in fields.items()]
    for credit in based_on:
        lines += ["", "[[package.based_on]]"] + [f"{k} = {_toml(v)}" for k, v in credit.items()]
    return "\n".join(lines) + "\n"


def ecosystem(cfg: KitToml) -> str:
    return f"laravel-{cfg.language}" if cfg.laravel else cfg.language


def released_tag_exists(root: Path) -> bool:
    """The newest dated changelog version has its release tag, locally or on origin.

    The docs site's registry check (is the version on crates.io or the Go proxy?) only makes sense after
    the release: a release pull request adds the dated section before the tag and the upload exist.
    """
    from .stats import latest_release
    release = latest_release(root)
    if not release:
        return False
    names = {f"v{release['version']}"}
    try:
        local = git(["tag", "--list", f"v{release['version']}", f"*/v{release['version']}"], root).split()
        if local:
            return True
        remote = git(["ls-remote", "--tags", "origin", f"refs/tags/v{release['version']}",
                      f"refs/tags/*/v{release['version']}"], root)
    except KitError:
        return False
    return any(line.split("refs/tags/")[-1].removesuffix("^{}").endswith(tuple(names))
               for line in remote.splitlines() if "refs/tags/" in line)


def released_crates(root: Path) -> list[str]:
    """Only members whose own dated changelog version has a matching release tag."""
    from .stats import crate_releases
    found = []
    for name, release in crate_releases(root).items():
        tag = f"refs/tags/{name}/v{release['version']}"
        if git(["show-ref", "--verify", tag], root, check=False) or git(
                ["ls-remote", "--refs", "--tags", "origin", tag], root, check=False):
            found.append(name)
    return found


def validate(root: Path, cfg: KitToml, repo: str, sha: str, network: bool) -> list[str]:
    """Run `scripts/sync.py check-package` from the pinned docs site over the package's checkout."""
    docs_root = fetch_docs(repo, sha, network)
    with tempfile.TemporaryDirectory() as tmp:
        entry_file = Path(tmp) / "entry.toml"
        entry_file.write_text(entry(root, cfg))
        cmd = [sys.executable, "-B", str(docs_root / "scripts" / "sync.py"), "check-package", str(root),
               "--slug", cfg.slug, "--ecosystem", ecosystem(cfg), "--entry", str(entry_file),
               "--kit-dir", str(KIT_ROOT), "--json"]
        if network:
            if cfg.independent_crates:
                for name in released_crates(root):
                    cmd.extend(["--registry-artifact", name])
            elif released_tag_exists(root):
                cmd.append("--registry")
        result = subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        data = json.loads(result.stdout)
    except ValueError:
        tail = (result.stderr or result.stdout).strip().splitlines()[-3:]
        raise KitError("the docs site's check-package failed to run: " + " / ".join(tail)) from None
    return [] if data.get("ok") else [str(e) for e in data.get("errors", [])]
