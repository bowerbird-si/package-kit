"""Publish verified Cargo archives without running Cargo or extracting files."""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import stat
import struct
import tarfile
import time
import tomllib
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path, PurePosixPath

from . import crates_io, release_setup
from .util import KitError

NAME = crates_io.NAME
REGISTRY_INDEXES = ("https://github.com/rust-lang/crates.io-index", "sparse+https://index.crates.io/")
KINDS = {"dependencies": "normal", "build-dependencies": "build", "dev-dependencies": "dev"}
FIELDS = ("description", "documentation", "homepage", "repository", "license", "links", "rust-version")
LISTS = ("authors", "keywords", "categories")
MAX_CRATE = 10 * 1024**2
MAX_BUNDLE = 50 * 1024**2
MAX_TAR = 64 * 1024**2
MAX_ENTRIES = 10_000
MAX_MANIFEST = 256 * 1024
MAX_README = crates_io.MAX_METADATA_BYTES
MAX_INDEX = 16 * 1024**2
MAX_RESPONSE = 4 * 1024**2
SHA256 = re.compile(r"[0-9a-f]{64}")


def _mapping(value, label):
    if not isinstance(value, dict):
        raise KitError(f"{label} must be a table")
    return value


def _strings(value, label):
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise KitError(f"{label} must be an array of strings")
    return value


def _text(value, label):
    if value is not None and not isinstance(value, str):
        raise KitError(f"{label} must be a string")
    return value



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
    for target, tables in [(None, manifest), *_mapping(manifest.get("target", {}), "target").items()]:
        tables = _mapping(tables, "target entry")
        for table, kind in KINDS.items():
            for alias, spec in _mapping(tables.get(table, {}), table).items():
                if isinstance(spec, str):
                    spec = {"version": spec}
                spec = _mapping(spec, alias)
                name = spec.get("package", alias)
                version = spec.get("version")
                if (not isinstance(name, str) or not NAME.fullmatch(name) or not isinstance(version, str) or not version
                        or set(spec) & {"git", "path", "workspace"}
                        or spec.get("registry") not in (None, "crates-io")
                        or ("registry-index" in spec and spec["registry-index"] not in REGISTRY_INDEXES)):
                    raise KitError(f"{alias}: expected a normalized crates.io registry dependency")
                if set(spec) & {"artifact", "target", "lib"}:
                    raise KitError(f"{alias}: Cargo artifact dependencies are unsupported")
                optional = spec.get("optional", False)
                default = spec.get("default-features", spec.get("default_features", True))
                if not isinstance(optional, bool) or not isinstance(default, bool):
                    raise KitError(f"{alias}: dependency flags must be booleans")
                dependency = {
                    "name": name, "version_req": _version_req(version),
                    "features": _strings(spec.get("features", []), f"{alias} features"),
                    "optional": optional, "target": _platform(target), "kind": kind,
                    "default_features": default,
                }
                # Cargo omits registry for a dependency on the destination registry.
                if "package" in spec:
                    dependency["explicit_name_in_toml"] = alias
                yield dependency


class _BoundedTarInfo(tarfile.TarInfo):
    @classmethod
    def fromtarfile(cls, archive):
        # Count extended headers too. TarFile's iterator only yields visible members.
        archive.header_count = getattr(archive, "header_count", 0) + 1
        if archive.header_count > MAX_ENTRIES:
            raise KitError("too many archive entries")
        return super().fromtarfile(archive)


def _metadata(data, name, version):
    prefix = f"{name}-{version}"
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
        tar = compressed.read(MAX_TAR + 1)
    if len(tar) > MAX_TAR:
        raise KitError(f"{prefix}: decompressed archive exceeds the size limit")
    with tarfile.open(fileobj=io.BytesIO(tar), mode="r:", tarinfo=_BoundedTarInfo) as archive:
        members = {}
        for member in archive:
            if member.name in members or member.sparse is not None:
                raise KitError(f"{prefix}: duplicate or sparse archive entry")
            members[member.name] = member

        def regular_member(path):
            relative = PurePosixPath(path)
            if relative.is_absolute() or ".." in relative.parts:
                raise KitError(f"{prefix}: invalid archive path")
            member = members.get(f"{prefix}/{relative}")
            if not member or not member.isfile():
                raise KitError(f"{prefix}: missing regular archive file {path}")
            return member

        def read(path, limit):
            member = regular_member(path)
            if not 0 <= member.size <= limit:
                raise KitError(f"{prefix}: {path} exceeds the size limit")
            with archive.extractfile(member) as file:
                return file.read().decode("utf-8")

        manifest = tomllib.loads(read("Cargo.toml", MAX_MANIFEST))
        package = _mapping(manifest.get("package"), "package")
        if (package.get("name"), package.get("version")) != (name, version):
            raise KitError(f"{prefix}: unexpected Cargo package name or version")
        publish = package.get("publish", True)
        if publish is not True and (publish is False or "crates-io" not in _strings(publish, "publish")):
            raise KitError(f"{prefix}: Cargo manifest does not allow publishing to crates.io")
        readme = package.get("readme")
        readme = None if readme is False else _text(readme, "readme")
        license_file = _text(package.get("license-file"), "license-file")
        if license_file:
            regular_member(license_file)
        features = _mapping(manifest.get("features", {}), "features")
        for key, value in features.items():
            _strings(value, f"feature {key}")
        badges = _mapping(manifest.get("badges", {}), "badges")
        if any(not isinstance(value, str) for badge in badges.values()
               for value in _mapping(badge, "badge").values()):
            raise KitError("badge fields must be strings")
        return {
            "name": name, "vers": version, "deps": list(_dependencies(manifest)),
            # The registry decides which feature entries need features2 in its index.
            "features": features, "badges": badges,
            "readme": read(readme, MAX_README) if readme else None, "readme_file": readme or None,
            "license_file": license_file,
            **{field.replace("-", "_"): _text(package.get(field), field) for field in FIELDS},
            **{field: _strings(package.get(field, []), field) for field in LISTS},
        }


def _publish_json(fields, crate):
    metadata = json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()
    if len(metadata) > crates_io.MAX_METADATA_BYTES:
        raise KitError(f"{crate}: upload metadata exceeds {crates_io.MAX_METADATA_BYTES} bytes; "
                       "shorten the readme or other Cargo metadata")
    return metadata


def file_size(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise KitError(f"expected a regular file for {path.name}")
    return info.st_size


def read_regular(path, limit, label):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise KitError(f"expected a regular file for {path.name}")
        if info.st_size > limit:
            raise KitError(f"{label} exceeds the size limit")
        data = file.read(limit + 1)
    if len(data) > limit:
        raise KitError(f"{label} exceeds the size limit")
    return data


@dataclass(frozen=True)
class Archive:
    name: str
    version: str
    path: Path
    checksum: str
    dependencies: tuple[str, ...] = ()

    @classmethod
    def load(cls, directory, name, version, checksum):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise KitError("invalid verified crate name")
        archive = cls(name, version, directory / f"{name}-{version}.crate", checksum)
        _, fields = archive.payload()
        deps = fields["deps"]
        if len(deps) > crates_io.MAX_DEPENDENCIES:
            raise KitError(f"{name}: dependencies has {len(deps)} entries; "
                           f"keep at most {crates_io.MAX_DEPENDENCIES} for crates.io")
        _publish_json(fields, name)
        return cls(name, version, archive.path, checksum, tuple(dep["name"] for dep in deps))

    def payload(self):
        data = read_regular(self.path, MAX_CRATE, f"{self.path.name} compressed archive")
        if hashlib.sha256(data).hexdigest() != self.checksum:
            raise KitError(f"{self.path.name} differs from verification")
        try:
            return data, _metadata(data, self.name, self.version)
        except (OSError, EOFError, ValueError, tarfile.TarError, RecursionError, zlib.error) as error:
            raise KitError(f"{self.path.name}: invalid Cargo archive") from error


def ordered(archives):
    remaining = {archive.name: archive for archive in archives}
    while remaining:
        ready = [archive for archive in remaining.values()
                 if not any(dep in remaining for dep in archive.dependencies)]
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


class _RetryIndex(Exception):
    def __init__(self, delay=None):
        self.delay = delay


def _retry_after(value):
    if not value:
        return None
    if value.isascii() and value.isdecimal():
        return int(value[:10])
    try:
        until = parsedate_to_datetime(value)
        return max(0, (until - dt.datetime.now(dt.timezone.utc)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return None


def _response_bytes(response, limit):
    body = response.read(limit + 1)
    if len(body) > limit or response.length not in (0, None):
        raise ValueError("registry response exceeds the size limit or is incomplete")
    return body


def _checksum(value):
    return isinstance(value, str) and SHA256.fullmatch(value)


_NETWORK_ERRORS = (TimeoutError, ConnectionError, urllib.error.URLError, http.client.HTTPException)
_TRANSIENT_ERRORS = _NETWORK_ERRORS + (ValueError, RecursionError)


def _error_details(body, token):
    errors = body.get("errors") if isinstance(body, dict) else None
    if not isinstance(errors, list):
        return ""
    details = []
    for entry in errors[:5]:
        detail = entry.get("detail") if isinstance(entry, dict) else None
        if isinstance(detail, str):
            # Keep registry text on one line, limit it, and never echo the upload token.
            detail = detail.replace(token, "[redacted]")
            detail = "".join(char if char.isprintable() else " " for char in detail)
            details.append(" ".join(detail.split())[:1000])
    return "".join(f"; {detail}" for detail in details if detail)


class Registry:
    def __init__(self, *, api="https://crates.io", index="https://index.crates.io", timeout=120):
        self.api = api
        self.index = index
        self.timeout = timeout
        self.opener = urllib.request.build_opener(NoRedirect())

    def record(self, name, version=None):
        path = f"{name}/{version}" if version else name
        request = urllib.request.Request(f"{self.api}/api/v1/crates/{path}", headers={
            "User-Agent": release_setup.USER_AGENT, "Accept": "application/json", "Cache-Control": "no-cache"})
        try:
            with self.opener.open(request, timeout=15) as response:
                record = json.loads(_response_bytes(response, MAX_RESPONSE))
            if not isinstance(record, dict):
                raise ValueError("expected a registry record")
            if version is not None:
                row = record.get("version")
                if not isinstance(row, dict) or not _checksum(row.get("checksum")) or type(row.get("yanked")) is not bool:
                    raise ValueError("invalid version record")
            elif not isinstance(record.get("crate"), dict):
                raise ValueError("invalid crate record")
            return record
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise KitError(f"crates.io record for {name}: HTTP {error.code}") from error
        except _TRANSIENT_ERRORS as error:
            raise KitError(f"could not validate the crates.io record for {name}") from error

    def _index(self, archive, timeout):
        url = f"{self.index}/{index_path(archive.name)}"
        request = urllib.request.Request(url, headers={
            "User-Agent": release_setup.USER_AGENT, "Cache-Control": "no-cache"})
        try:
            with self.opener.open(request, timeout=timeout) as response:
                body = _response_bytes(response, MAX_INDEX)
            if not body.strip():
                raise ValueError("empty index response")
            matching = None
            for line in io.BytesIO(body):
                row = json.loads(line)
                if (not isinstance(row, dict) or not isinstance(row.get("vers"), str)
                        or not _checksum(row.get("cksum")) or type(row.get("yanked")) is not bool):
                    raise ValueError("invalid index entry")
                if row["vers"] == archive.version:
                    if matching is not None:
                        raise ValueError("duplicate version in index")
                    matching = row
            if matching is not None:
                self._check(archive, matching["cksum"], matching["yanked"])
                return True
            return False
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return False
            if error.code in {429, 500, 502, 503, 504}:
                raise _RetryIndex(_retry_after(error.headers.get("Retry-After"))) from error
            raise KitError(f"crates.io index for {archive.name}: HTTP {error.code}") from error
        except _TRANSIENT_ERRORS as error:
            raise _RetryIndex() from error

    @staticmethod
    def _check(archive, checksum, yanked):
        if checksum != archive.checksum or yanked:
            raise KitError(f"crates.io has a different or yanked {archive.name}@{archive.version}")

    def indexed(self, archive, *, wait=False):
        deadline = time.monotonic() + self.timeout
        backoff = 0.25
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                found = self._index(archive, min(15, remaining))
                if found or not wait:
                    return found
                delay = backoff
            except _RetryIndex as error:
                delay = max(backoff, error.delay or 0)
            time.sleep(min(delay, max(0, deadline - time.monotonic())))
            backoff = min(backoff * 2, 8)
        raise KitError(f"crates.io index did not confirm {archive.name}@{archive.version}; retry the run")

    def published(self, archive):
        record = self.record(archive.name, archive.version)
        if record:
            version = record["version"]
            self._check(archive, version["checksum"], version["yanked"])
        return self.indexed(archive, wait=bool(record))

    def plan(self, archives, *, bootstrap=False):
        ready, blocked, new = [], set(), []
        for archive in ordered(archives):
            if self.published(archive):
                print(f"{archive.name}@{archive.version}: registry checksum matches the verified archive.")
                continue
            exists = self.record(archive.name) is not None
            if not exists:
                new.append(archive.name)
            if exists == bootstrap or any(dep in blocked for dep in archive.dependencies):
                blocked.add(archive.name)
            else:
                ready.append(archive)
        return ready, blocked, new

    def publish(self, archive, token):
        if self.published(archive):
            return
        if not token or not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", token):
            raise KitError("invalid crates.io upload token")
        data, fields = archive.payload()
        metadata = _publish_json(fields, archive.name)
        header = struct.pack("<I", len(metadata)) + metadata + struct.pack("<I", len(data))
        request = urllib.request.Request(f"{self.api}/api/v1/crates/new", method="PUT",
                                         data=(header, data), headers={
            "Authorization": token, "Content-Type": "application/octet-stream",
            "Content-Length": str(len(header) + len(data)),
            "Accept": "application/json", "User-Agent": release_setup.USER_AGENT,
        })
        try:
            with self.opener.open(request, timeout=60) as response:
                result = json.loads(_response_bytes(response, MAX_RESPONSE))
                if not isinstance(result, dict):
                    raise ValueError("expected an upload response")
                if result.get("errors"):
                    raise KitError(f"crates.io rejected {archive.name}@{archive.version}" + _error_details(result, token))
                if not isinstance(result.get("warnings"), dict):
                    raise ValueError("missing upload warnings object")
        except urllib.error.HTTPError as error:
            if error.code < 500 and error.code not in {408, 429}:
                with error:
                    try:
                        detail = _error_details(json.loads(_response_bytes(error, MAX_RESPONSE)), token)
                    except _TRANSIENT_ERRORS:
                        detail = ""
                suffix = detail or "; see registry and retry"
                raise KitError(f"crates.io upload for {archive.name}: HTTP {error.code}{suffix}") from error
            error.close()
            print(f"Upload returned HTTP {error.code}; checking the index before any retry.")
        except _TRANSIENT_ERRORS:
            print("Upload response could not be confirmed; checking the index before any retry.")
        # An absent checksum after the polling deadline is still ambiguous.
        # Fail the job rather than automatically sending another PUT.
        self.indexed(archive, wait=True)
        print(f"Published {archive.name}@{archive.version} ({archive.checksum}).")
