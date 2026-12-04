"""Publish verified Cargo archives without running Cargo or extracting files."""

from __future__ import annotations

import hashlib
import io
import json
import re
import struct
import tarfile
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import PurePosixPath

from . import release_setup
from .util import KitError

NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
REGISTRY_INDEXES = {"https://github.com/rust-lang/crates.io-index", "sparse+https://index.crates.io/"}
KINDS = {"dependencies": "normal", "build-dependencies": "build", "dev-dependencies": "dev"}
FIELDS = ("description", "documentation", "homepage", "repository", "license", "links", "rust-version")
LISTS = ("authors", "keywords", "categories")


def _version_req(requirement):
    # Cargo serializes semver's parsed comparators, including an implicit caret
    # and canonical wildcard spelling and spacing.
    if requirement.strip() in {"*", "x", "X"}:
        return "*"
    comparators = []
    for part in requirement.split(","):
        match = re.fullmatch(r"([<=>~^]*)\s*([0-9][^\s]*)", part.strip())
        if not match:
            raise KitError("invalid version requirement in normalized Cargo manifest")
        operator, version = match.groups()
        version = version.split("+", 1)[0]
        if wildcard := re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(?:\.[xX*]){1,2}", version):
            version = wildcard[1] + ("" if operator else ".*")
        else:
            operator = operator or "^"
        comparators.append(operator + version)
    return ", ".join(comparators)


def _platform(target):
    if target is None or not target.startswith("cfg("):
        return target
    # Match Cargo's Display for cfg expressions without changing quoted values.
    tokens = re.findall(r'"[^"]*"|[^\s(),=]+|[(),=]', target)
    parts = []
    for index, token in enumerate(tokens):
        if token == "=":
            parts.append(" = ")
        elif token == ",":
            if tokens[index + 1:index + 2] != [")"]:
                parts.append(", ")
        else:
            parts.append(token)
    return "".join(parts)


def _dependencies(manifest):
    for target, tables in [(None, manifest), *manifest.get("target", {}).items()]:
        for table, kind in KINDS.items():
            for alias, spec in tables.get(table, {}).items():
                if isinstance(spec, str):
                    spec = {"version": spec}
                name = spec.get("package", alias)
                version = spec.get("version")
                if (not NAME.fullmatch(name) or not isinstance(version, str) or not version
                        or set(spec) & {"git", "path", "workspace"}
                        or spec.get("registry") not in (None, "crates-io")
                        or ("registry-index" in spec and spec["registry-index"] not in REGISTRY_INDEXES)):
                    raise KitError(f"{alias}: expected a normalized crates.io registry dependency")
                if set(spec) & {"artifact", "target", "lib"}:
                    raise KitError(f"{alias}: Cargo artifact dependencies are unsupported")
                dependency = {
                    "name": name, "version_req": _version_req(version), "features": spec.get("features", []),
                    "optional": spec.get("optional", False), "target": _platform(target), "kind": kind,
                    "default_features": spec.get("default-features", spec.get("default_features", True)),
                }
                # Cargo omits registry for a dependency on the destination registry.
                if "package" in spec:
                    dependency["explicit_name_in_toml"] = alias
                yield dependency


def _metadata(data, name, version):
    prefix = f"{name}-{version}"
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        members = {}
        for member in archive:
            if member.name in members:
                raise KitError(f"{prefix}: duplicate archive entry")
            members[member.name] = member

        def regular_member(path):
            relative = PurePosixPath(path)
            if relative.is_absolute() or ".." in relative.parts:
                raise KitError(f"{prefix}: invalid archive path")
            member = members.get(f"{prefix}/{relative}")
            if not member or not member.isfile():
                raise KitError(f"{prefix}: missing regular archive file {path}")
            return member

        def read(path):
            with archive.extractfile(regular_member(path)) as file:
                return file.read().decode("utf-8")

        manifest = tomllib.loads(read("Cargo.toml"))
        package = manifest["package"]
        if (package["name"], package["version"]) != (name, version):
            raise KitError(f"{prefix}: unexpected Cargo package name or version")
        if package.get("publish") is False or (
                isinstance(package.get("publish"), list) and "crates-io" not in package["publish"]):
            raise KitError(f"{prefix}: Cargo manifest does not allow publishing to crates.io")
        readme = package.get("readme") or None
        license_file = package.get("license-file")
        if license_file:
            regular_member(license_file)
        return {
            "name": name, "vers": version, "deps": list(_dependencies(manifest)),
            # Cargo sends all feature syntax here, including dep: and ?/. The registry
            # decides which entries need features2 in its index representation.
            "features": manifest.get("features", {}), "badges": manifest.get("badges", {}),
            "readme": read(readme) if readme else None, "readme_file": readme,
            "license_file": license_file,
            **{field.replace("-", "_"): package.get(field) for field in FIELDS},
            **{field: package.get(field, []) for field in LISTS},
        }


@dataclass(frozen=True)
class Archive:
    name: str
    version: str
    data: bytes
    checksum: str
    metadata: dict

    @classmethod
    def load(cls, directory, name, version, checksum):
        if not NAME.fullmatch(name):
            raise KitError("invalid verified crate name")
        path = directory / f"{name}-{version}.crate"
        if path.is_symlink() or not path.is_file():
            raise KitError(f"expected a regular file for {path.name}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != checksum:
            raise KitError(f"{path.name} differs from verification")
        return cls(name, version, data, checksum, _metadata(data, name, version))

    def body(self):
        metadata = json.dumps(self.metadata, ensure_ascii=False, separators=(",", ":")).encode()
        return struct.pack("<I", len(metadata)) + metadata + struct.pack("<I", len(self.data)) + self.data


def ordered(archives):
    remaining = {archive.name: archive for archive in archives}
    while remaining:
        ready = [archive for archive in remaining.values()
                 if not any(dep["name"] in remaining for dep in archive.metadata["deps"])]
        if not ready:
            raise KitError("verified workspace crates have a circular publish dependency")
        for archive in ready:
            del remaining[archive.name]
            yield archive


def index_path(name):
    name = name.lower()
    if len(name) < 3:
        return f"{len(name)}/{name}"
    if len(name) == 3:
        return f"3/{name[0]}/{name}"
    return f"{name[:2]}/{name[2:4]}/{name}"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Registry:
    def __init__(self, *, api="https://crates.io", index="https://index.crates.io", timeout=120):
        self.api = api
        self.index = index
        self.timeout = timeout
        self.opener = urllib.request.build_opener(NoRedirect())

    def record(self, name, version=None):
        path = f"{name}/{version}" if version else name
        return release_setup.request_json(f"{self.api}/api/v1/crates/{path}")

    def indexed(self, archive):
        url = f"{self.index}/{index_path(archive.name)}"
        request = urllib.request.Request(url, headers={
            "User-Agent": release_setup.USER_AGENT, "Cache-Control": "no-cache"})
        try:
            with self.opener.open(request, timeout=15) as response:
                for line in response:
                    row = json.loads(line)
                    if row["vers"] == archive.version:
                        self._check(archive, row["cksum"], row.get("yanked"))
                        return True
        except urllib.error.HTTPError as error:
            if error.code not in {404, 429, 500, 502, 503, 504}:
                raise KitError(f"crates.io index for {archive.name}: HTTP {error.code}") from error
        return False

    @staticmethod
    def _check(archive, checksum, yanked):
        if checksum != archive.checksum or yanked:
            raise KitError(f"crates.io has a different or yanked {archive.name}@{archive.version}")

    def wait(self, archive):
        deadline = time.monotonic() + self.timeout
        while not self.indexed(archive):
            if time.monotonic() >= deadline:
                raise KitError(f"crates.io index did not confirm {archive.name}@{archive.version}; retry the run")
            time.sleep(2)

    def published(self, archive):
        record = self.record(archive.name, archive.version)
        if record:
            version = record["version"]
            self._check(archive, version["checksum"], version.get("yanked"))
            self.wait(archive)
            return True
        return self.indexed(archive)

    def plan(self, archives, *, bootstrap=False):
        ready, blocked, new = [], set(), []
        for archive in ordered(archives):
            if self.published(archive):
                print(f"{archive.name}@{archive.version}: registry checksum matches the verified archive.")
                continue
            exists = self.record(archive.name) is not None
            if not exists:
                new.append(archive.name)
            if exists == bootstrap or any(dep["name"] in blocked for dep in archive.metadata["deps"]):
                blocked.add(archive.name)
            else:
                ready.append(archive)
        return ready, blocked, new

    def publish(self, archive, token):
        if self.published(archive):
            return
        if not token or not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", token):
            raise KitError("invalid crates.io upload token")
        request = urllib.request.Request(f"{self.api}/api/v1/crates/new", method="PUT",
                                         data=archive.body(), headers={
            "Authorization": token, "Content-Type": "application/octet-stream",
            "Accept": "application/json", "User-Agent": release_setup.USER_AGENT,
        })
        try:
            with self.opener.open(request, timeout=60) as response:
                result = response.read()
                if result and json.loads(result).get("errors"):
                    raise KitError(f"crates.io rejected {archive.name}@{archive.version}")
        except urllib.error.HTTPError as error:
            raise KitError(f"crates.io upload for {archive.name}: HTTP {error.code}; see registry and retry") from error
        self.wait(archive)
        print(f"Published {archive.name}@{archive.version} ({archive.checksum}).")
