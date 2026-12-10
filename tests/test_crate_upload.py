import hashlib
import io
import json
import socket
import struct
import tarfile
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

from kit import crate_upload
from kit.util import KitError

VERSION = "0.1.0"
GOLDEN = Path(__file__).parent / "fixtures/crate-publish-metadata.json"


def make_archive(directory, name, extra="", readme="Release package.\n"):
    stem = f"{name}-{VERSION}"
    manifest = f'''
[package]
name = "{name}"
version = "{VERSION}"
authors = ["Bowerbird SI"]
description = "Fixture"
documentation = "https://docs.example.test"
homepage = "https://home.example.test"
repository = "https://source.example.test"
license = "MIT"
license-file = "LICENSE"
readme = "README.md"
keywords = ["example"]
categories = ["development-tools"]
rust-version = "1.99"
{extra}
'''
    path = directory / f"{stem}.crate"
    with tarfile.open(path, "w:gz") as archive:
        for name, content in {"Cargo.toml": manifest, "README.md": readme, "LICENSE": "MIT\n"}.items():
            data = content.encode()
            entry = tarfile.TarInfo(f"{stem}/{name}")
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    return crate_upload.Archive.load(directory, stem.removesuffix(f"-{VERSION}"), VERSION,
                                    hashlib.sha256(path.read_bytes()).hexdigest())


@contextmanager
def fake_registry(archives, *, existing=(), indexed=(), delayed=False, lost=False, retry_after=None, rejection=None):
    by_index = {crate_upload.index_path(archive.name): archive for archive in archives}
    by_name = {archive.name: archive for archive in archives}
    known_names = set(existing)
    uploaded = set(indexed)
    confirmed = set(indexed)
    puts = []
    queries = []
    counts = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, status, value):
            body = json.dumps(value).encode() + b"\n"
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.startswith("/api/v1/crates/"):
                parts = self.path.removeprefix("/api/v1/crates/").split("/")
                name = parts[0]
                if (len(parts) == 2 and name in uploaded):
                    self.respond(200, {"version": {"checksum": by_name[name].checksum, "yanked": False}})
                elif len(parts) == 1 and (name in known_names or name in uploaded):
                    self.respond(200, {"crate": {"name": name}})
                else:
                    self.respond(404, {})
                return
            archive = by_index[self.path.lstrip("/")]
            queries.append(archive.name)
            if archive.name in uploaded and retry_after is not None and counts.get(archive.name) is None:
                counts[archive.name] = 0
                self.send_response(429)
                self.send_header("Retry-After", str(retry_after))
                self.end_headers()
                return
            if archive.name in uploaded:
                counts[archive.name] = counts.get(archive.name, 0) + 1
                if not delayed or counts[archive.name] > 1:
                    confirmed.add(archive.name)
                    self.respond(200, {"vers": VERSION, "cksum": archive.checksum, "yanked": False})
                    return
            self.respond(404, {})

        def do_PUT(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            metadata_len, = struct.unpack_from("<I", body)
            metadata = json.loads(body[4:4 + metadata_len])
            name = metadata["name"]
            puts.append((self.path, self.headers["Authorization"], self.headers["Content-Type"], body))
            if any(dep["name"] in by_name and dep["name"] not in confirmed for dep in metadata["deps"]):
                self.respond(409, {})
                return
            if rejection is not None:
                self.respond(*rejection)
                return
            uploaded.add(name)
            if lost:
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            self.respond(200, {"warnings": {}})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            yield crate_upload.Registry(api=url, index=url, timeout=5), puts, queries
        finally:
            server.shutdown()
            thread.join()


class UploadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.core = make_archive(self.directory, "sample-core", '''
[features]
feature-a = []
''')
        self.adapter = make_archive(self.directory, "sample-adapter", '''
[dependencies]
renamed = { package = "sample-core", version = "0.1.0", features = ["feature-a"], optional = true, default-features = false }

[target.'cfg(all(unix,target_arch="x86_64"))'.build-dependencies]
example-build = ">= 1.2,< 2"

[dev-dependencies]
example-dev = "1"

[features]
default = ["dep:renamed"]
extra = ["renamed?/feature-a"]
''', readme="Adapter example. π\n")

    def test_wire_body_metadata_and_index_polling(self):
        golden = json.loads(GOLDEN.read_text())
        archives = [self.adapter, self.core]
        with fake_registry(archives, existing=[a.name for a in archives], delayed=True) as (registry, puts, queries):
            ready, blocked, new = registry.plan(archives)
            self.assertEqual((ready, blocked, new), ([self.core, self.adapter], set(), []))
            with patch.object(crate_upload.time, "sleep"):
                for archive in ready:
                    registry.publish(archive, "test-token")
        self.assertEqual(queries[-2:], [self.adapter.name] * 2)
        for actual, archive in zip(puts, [self.core, self.adapter], strict=True):
            metadata = golden[archive.name]
            data, actual_metadata = archive.payload()
            self.assertEqual(json.loads(json.dumps(actual_metadata)), metadata)
            # Compare the entire request, including both little-endian lengths and the exact tar bytes.
            encoded = json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode()
            expected = (len(encoded).to_bytes(4, "little") + encoded
                        + len(data).to_bytes(4, "little") + data)
            self.assertEqual(actual, ("/api/v1/crates/new", "test-token", "application/octet-stream", expected))

    def test_resume_and_bootstrap_only_new_crates(self):
        archives = [self.adapter, self.core]
        with fake_registry(archives, indexed=[self.core.name]) as (registry, puts, _):
            self.assertEqual(registry.plan(archives), ([], {self.adapter.name}, [self.adapter.name]))
            ready, blocked, _ = registry.plan(archives, bootstrap=True)
            self.assertEqual((ready, blocked), ([self.adapter], set()))
            registry.publish(self.core, "test-token")
            registry.publish(self.adapter, "test-token")
            self.assertEqual(registry.plan(archives, bootstrap=True), ([], set(), []))
            self.assertEqual(len(puts), 1)
            with self.assertRaisesRegex(KitError, "different or yanked"):
                registry.published(crate_upload.Archive(self.core.name, VERSION, self.core.path, "wrong"))

    def test_lost_upload_response_is_reconciled_without_another_put(self):
        with fake_registry([self.core], lost=True, delayed=True) as (registry, puts, queries):
            with patch.object(crate_upload.time, "sleep"):
                registry.publish(self.core, "test-token")
            self.assertEqual(len(puts), 1)
            self.assertGreaterEqual(queries.count(self.core.name), 3)

    def test_registry_rejection_reports_details_without_echoing_token(self):
        token = "test-token"
        body = {"errors": [{"detail": "expected at most 5 keywords per crate"},
                           {"detail": f"\n::warning:: token {token}"}]}
        for status in (400, 200):
            with self.subTest(status=status), fake_registry([self.core], rejection=(status, body)) as (registry, puts, _):
                with self.assertRaisesRegex(KitError, "expected at most 5 keywords") as rejected:
                    registry.publish(self.core, token)
                self.assertNotIn(token, str(rejected.exception))
                self.assertNotIn("\n", str(rejected.exception))
                self.assertEqual(len(puts), 1)
        with fake_registry([self.core], rejection=(400, {"errors": {"detail": "wrong shape"}})) as (registry, _, _):
            with self.assertRaisesRegex(KitError, "HTTP 400; see registry and retry"):
                registry.publish(self.core, token)

    def test_archive_load_checks_full_upload_metadata_budget(self):
        # The README's escaped JSON value fits alone. The upload header does not.
        with self.assertRaisesRegex(KitError, "sample-large: upload metadata exceeds 1048576 bytes"):
            make_archive(self.directory, "sample-large", readme="\n" * (524288 - 8))

    def test_archive_load_checks_normalized_dependency_count(self):
        deps = "\n".join(f'dep-{index} = "1"' for index in range(501))
        with self.assertRaisesRegex(KitError, "sample-large: dependencies.*keep at most 500"):
            make_archive(self.directory, "sample-large", f"[dependencies]\n{deps}\n")

    def test_index_honors_retry_after(self):
        with fake_registry([self.core], retry_after=2) as (registry, puts, _):
            with patch.object(crate_upload.time, "sleep") as sleep:
                registry.publish(self.core, "test-token")
            sleep.assert_called_once_with(2)
            self.assertEqual(len(puts), 1)

    def test_index_retries_malformed_responses_and_transport_errors(self):
        with fake_registry([self.core], indexed=[self.core.name]) as (registry, _, _):
            original = registry.opener.open
            url = f"{registry.index}/{crate_upload.index_path(self.core.name)}"
            broken = MagicMock()
            broken.__enter__.return_value = broken
            broken.read.return_value = b'{"vers": []}'
            broken.length = 0
            with original(url) as response, patch.object(registry.opener, "open", side_effect=[
                ConnectionResetError(), TimeoutError(), broken, response,
            ]) as open_request, patch.object(crate_upload.time, "sleep") as sleep:
                self.assertTrue(registry.indexed(self.core))
            self.assertEqual(open_request.call_count, 4)
            self.assertEqual([call.args for call in sleep.call_args_list], [(0.25,), (0.5,), (1,)])
            with patch.object(crate_upload, "MAX_INDEX", 1), patch.object(crate_upload.time, "sleep"), \
                 patch.object(crate_upload.time, "monotonic", side_effect=[0, 0, 0, 6]):
                with self.assertRaisesRegex(KitError, "index did not confirm"):
                    registry.indexed(self.core)

    def test_archive_limits_and_metadata_types(self):
        for limit, value, message in (
            ("MAX_CRATE", 1, "compressed archive exceeds"),
            ("MAX_TAR", 512, "decompressed archive"),
            ("MAX_ENTRIES", 1, "too many archive entries"),
            ("MAX_MANIFEST", 1, "Cargo.toml exceeds"),
            ("MAX_README", 1, "README.md exceeds"),
        ):
            with self.subTest(limit=limit), patch.object(crate_upload, limit, value):
                with self.assertRaisesRegex(KitError, message):
                    self.core.payload()
        for extra, message in (
            ("links = 42", "links must be a string"),
            ("[features]\nfeature = true", "array of strings"),
            ("[dependencies]\nsome = { version = '1', optional = 'true' }", "flags must be booleans"),
        ):
            with self.subTest(extra=extra), self.assertRaisesRegex(KitError, message):
                make_archive(self.directory, "bad-metadata", extra)

    def test_cargo_requirement_display(self):
        for source, expected in {
            "1": "^1", "1.2.X": "1.2.*", "1.x.*": "1.*", "^1.*": "^1",
            "= 1.2.3-beta+build": "=1.2.3-beta", "*": "*",
        }.items():
            self.assertEqual(crate_upload._version_req(source), expected)

    def test_rejects_alternate_registry_and_unverified_bytes(self):
        with self.assertRaisesRegex(KitError, "normalized crates.io"):
            make_archive(self.directory, "alternate", '[dependencies]\nsome = { version = "1", registry = "other" }')
        with self.assertRaisesRegex(KitError, "differs from verification"):
            crate_upload.Archive.load(self.directory, self.core.name, VERSION, "wrong")
