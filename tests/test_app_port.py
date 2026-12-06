import hashlib
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path
from unittest.mock import Mock, patch

from helpers import PackageTestCase, UPSTREAM, commit, put, replace
from kit import app_release, ci, config, docs_validator, new, oss_check, parity, readme, release_setup
from kit import release_workflow as workflow
from kit.util import KitError
from test_crate_upload import make_archive

NAME = "sample-app"
REPO = f"bowerbird-si/{NAME}"
VERSION = "0.1.0"
HEAD = "a" * 40


class AppPortTests(PackageTestCase):
    def generate(self):
        root = self.scratch / NAME
        with patch.object(parity, "github_commit", return_value=HEAD), \
             patch.object(release_setup, "GitHub", return_value=lambda _: {"license": {"spdx_id": "MIT"}}), \
             patch.object(new, "licence_text", return_value=UPSTREAM["license_text"]):
            code, _, error = self.cli("new", NAME, "--lang", "rust", "--kind", "app-port", "--dir", str(root),
                                      "--upstream", "github.com/example/wiki@v2.0", "--description", "A sample app")
        self.assertEqual(code, 0, error)
        return root

    def test_scaffold_and_generated_workflows(self):
        app = self.generate()
        commit(app)
        with patch.object(docs_validator, "validate", return_value=[]):
            report = oss_check.run_checks(app)
        self.assertEqual(report.errors, [], "\n".join(map(str, report.findings)))
        self.assertTrue((app / "Cargo.lock").is_file())
        self.assertTrue((app / f"crates/{NAME}/src/main.rs").is_file())
        self.assertTrue((app / f"crates/{NAME}-core/src/lib.rs").is_file())
        self.assertFalse((app / "conformance/php/composer.json").exists())
        self.assertEqual(parity.load(app).commit, HEAD)
        release = (app / oss_check.RELEASE_WORKFLOW).read_text()
        verify, finalize = release.split("  finalize:", 1)
        self.assertNotIn("packages: write", verify)
        self.assertIn("packages: write", finalize)
        self.assertIn("create-storage-record: false", finalize)
        self.assertIn("cargo install --locked sample-app", (app / "README.md").read_text())

    def test_actionlint_for_app_and_library_workflows(self):
        tool = Path(shutil.which("actionlint") or Path.home() / ".local/bin/actionlint")
        if not tool.is_file():
            self.skipTest("actionlint is unavailable")
        with patch.object(new, "latest_go_patch", return_value="go1.27.4"):
            projects = (self.generate(), self.package("rust", "original")[0], self.package("go", "original")[0])
        for root in projects:
            with self.subTest(root=root.name):
                result = subprocess.run([str(tool), str(root / oss_check.RELEASE_WORKFLOW)], cwd=root,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_config_defaults_and_opt_outs(self):
        root = self.generate()
        path = root / "kit.toml"
        full = path.read_text()
        path.write_text("\n".join(row for row in full.splitlines()
                                  if not row.startswith(("targets =", "binaries =", "image ="))))
        cfg = config.load(root)
        self.assertTrue(cfg.is_port)
        self.assertEqual(cfg.app, config.App(NAME))
        path.write_text(full.replace("binaries = true", "binaries = false").replace("image = true", "image = false"))
        cfg = config.load(root)
        self.assertEqual(app_release.expected(cfg, VERSION)["channels"], ["crates.io"])
        self.assertEqual(readme.install(root, cfg), f"- Install from crates.io with `cargo install --locked {NAME}`.")
        for invalid, match in (('language = "go"', "requires Rust"), ('kind = "port"', "requires kind"),
                               ('targets = [""]', "distinct targets"), ('binaries = 1', "must be a bool"),
                               ('image = "no"', "must be a bool"), ('bin = ""', "crate name")):
            key = invalid.split(" = ")[0]
            text = "\n".join(invalid if line.startswith(f"{key} = ") else line for line in full.splitlines())
            path.write_text(text)
            with self.subTest(invalid=invalid), self.assertRaisesRegex(KitError, match):
                config.load(root)
        path.write_text(full + "\n[app.extra]\ncrates = false\n")
        with self.assertRaisesRegex(KitError, "unknown keys"):
            config.load(root)

    def test_binary_keeps_safety_and_mixed_crate_keeps_library_checks(self):
        root = self.generate()
        cfg = config.load(root)
        binary_dir = f"crates/{NAME}"
        put(root, f"{binary_dir}/src/main.rs", "pub fn undocumented() {}\nfn main() {}\n")
        report = oss_check.Report()
        oss_check.check_rust_code(root, cfg, report)
        self.assertEqual(report.errors, [])
        replace(root, f"{binary_dir}/Cargo.toml", 'unsafe_code = "forbid"', 'unsafe_code = "warn"')
        report = oss_check.Report()
        oss_check.check_rust_code(root, cfg, report)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("unsafe_code", report.errors[0].message)
        put(root, f"{binary_dir}/src/lib.rs", "pub fn undocumented() {}\n")
        report = oss_check.Report()
        oss_check.check_rust_code(root, cfg, report)
        self.assertEqual(sum("missing_docs" in e.message for e in report.errors), 1)

    def test_semver_checks_library_targets_including_in_a_binary_crate(self):
        root = self.generate()
        with patch.object(ci, "latest_tag", return_value="v0.1.0"), \
             patch.object(ci, "_rust_compare", return_value="minor") as compare:
            self.assertEqual(ci.required_bump(root), "minor")
            self.assertEqual({call.args[2][1] for call in compare.call_args_list}, {f"{NAME}-core"})
            compare.reset_mock()
            put(root, f"crates/{NAME}/src/lib.rs", "pub fn new_library() {}\n")
            self.assertEqual(ci.required_bump(root), "minor")
            self.assertEqual({call.args[2][1] for call in compare.call_args_list}, {NAME, f"{NAME}-core"})

    def test_requires_committed_lock_and_crates_io(self):
        root = self.generate()
        cfg = config.load(root)
        report = oss_check.Report()
        oss_check.check_app(root, cfg, report)
        self.assertTrue(any("commit a regular Cargo.lock" in e.message for e in report.errors))
        commit(root)
        report = oss_check.Report()
        oss_check.check_app(root, cfg, report)
        self.assertEqual(report.errors, [])
        replace(root, f"crates/{NAME}/Cargo.toml", "[package]", "[package]\npublish = false")
        with self.assertRaisesRegex(KitError, "publish to crates.io"):
            workflow.crates(root, VERSION)

    def test_pin_peels_annotated_tag_and_fails_if_it_moved(self):
        root = self.generate()
        tag_sha = "b" * 40
        ref = {"ref": "refs/tags/v2.0", "object": {"type": "tag", "sha": tag_sha}}
        with patch.object(release_setup, "GitHub", return_value=Mock(side_effect=[
            ref, {"object": {"type": "commit", "sha": HEAD}},
            ref, {"object": {"type": "commit", "sha": "c" * 40}},
        ])) as github:
            parity.check_pin(parity.load(root))
            report = oss_check.Report()
            oss_check.check_parity(root, config.load(root), report, network=False)
            self.assertEqual(report.errors, [])
            oss_check.check_parity(root, config.load(root), report, network=True)
            self.assertIn("resolves to", report.errors[0].message)
            self.assertEqual(github.return_value.call_args_list[1].args, (f"git/tags/{tag_sha}",))


class AppReleaseTests(PackageTestCase):
    def setUp(self):
        super().setUp()
        self.target = config.APP_TARGETS[0]
        self.image = {"name": f"ghcr.io/{REPO}", "digest": "sha256:" + "e" * 64}
        self.archive_name = app_release.archive_name(NAME, VERSION, self.target)
        self.archive = put(self.scratch, self.archive_name, "archive bytes")
        self.app = {"bin": NAME, "targets": [self.target], "channels": ["crates.io", "binaries", "image"],
                    "archives": {self.archive_name: app_release.sha(self.archive)}, "image": self.image}
        self.api = Mock(repo=REPO, token="test-token")
        self.receipt = {"repo": REPO, "commit": HEAD, "version": VERSION, "run_id": "42", "run_attempt": "1"}
        self.binding = ("12", "d" * 64)

    def test_manifest_digest_in_receipt_binds_archive_index_and_destination(self):
        path = make_archive(self.scratch, NAME).path
        manifest = self.scratch / workflow.MANIFEST
        data = dict(self.receipt, crates={NAME: app_release.sha(path)}, app=self.app)
        manifest.write_text(json.dumps(data))
        self.archive.unlink()
        digest = app_release.sha(manifest)
        artifacts = {channel: {"artifact_id": str(i), "zip_digest": "f" * 64}
                     for i, channel in enumerate(("binaries", "image"), 2)}
        receipt = workflow._receipt(REPO, HEAD, VERSION, "42", "1", "99", digest,
                                    crates=[NAME], app_artifacts=artifacts)
        self.assertEqual(workflow._validate_rust_receipt(receipt, REPO, HEAD, VERSION, "42", "1", "99", digest), [NAME])
        self.assertEqual(workflow._match_app_artifacts(receipt, self.app), artifacts)
        workflow._bundle(self.scratch, REPO, HEAD, VERSION, digest, "42", "1")
        for record in (
            dict(self.app, archives={self.archive_name: "a" * 64}),
            dict(self.app, image=dict(self.image, digest="sha256:" + "a" * 64)),
            dict(self.app, image=dict(self.image, name="ghcr.io/example/conflict")),
        ):
            manifest.write_text(json.dumps(dict(data, app=record)))
            with self.assertRaisesRegex(KitError, "manifest differs from verification"):
                workflow._bundle(self.scratch, REPO, HEAD, VERSION, receipt["digest"], "42", "1")

    def test_finalize_rejects_changed_archive_and_index(self):
        directory = self.scratch / "release-artifacts"
        binaries = app_release.artifact_dir(directory, "binaries")
        put(binaries, self.archive_name, "wrong archive")
        with self.assertRaisesRegex(KitError, "differs from the verified digest"):
            workflow._app_assets(self.app, directory, extract=True)
        (binaries / self.archive_name).write_bytes(self.archive.read_bytes())
        image_dir = app_release.artifact_dir(directory, "image")
        layout = self.scratch / "source-layout"
        self.layout(layout)
        digest = app_release.canonical_index(layout, (self.target,))
        self.assertTrue(app_release.check_layout(layout, (self.target,), digest).is_file())
        image_dir.mkdir()
        with tarfile.open(image_dir / app_release.LAYOUT, "w") as archive:
            for path in layout.rglob("*"):
                if path.is_file():
                    archive.add(path, arcname=path.relative_to(layout))
        with self.assertRaisesRegex(KitError, "index differs from the verified digest"):
            workflow._app_assets(self.app, directory, extract=True)

    def layout(self, root):
        put(root, "oci-layout", '{"imageLayoutVersion":"1.0.0"}')

        def blob(data, media_type):
            raw = json.dumps(data)
            digest = hashlib.sha256(raw.encode()).hexdigest()
            put(root, f"blobs/sha256/{digest}", raw)
            return {"digest": f"sha256:{digest}", "size": len(raw), "mediaType": media_type}

        cfg = blob({"os": "linux", "architecture": "amd64"}, "application/vnd.oci.image.config.v1+json")
        manifest = blob({"schemaVersion": 2, "config": cfg, "layers": []}, app_release.MANIFEST)
        put(root, "index.json", json.dumps({"schemaVersion": 2, "manifests": [manifest]}))

    def test_recovery_missing_push_conflict_and_missing_attestation(self):
        index = put(self.scratch, "index", "{}")
        release = {"draft": False}
        args = (self.api, self.scratch, "v0.1.0", release, "notes", [self.archive], index, self.app,
                self.receipt, self.binding)
        with patch.object(workflow, "_release_assets", return_value={self.archive_name}), \
             patch.object(app_release, "registry_index") as lookup, \
             patch.object(workflow, "_matching_attestation") as attest:
            lookup.return_value = None
            self.assertTrue(workflow._app_recovery_needed(*args))
            attest.assert_not_called()
            lookup.return_value = "sha256:" + "f" * 64
            with self.assertRaisesRegex(KitError, "different digest"):
                workflow._app_recovery_needed(*args)
            attest.assert_not_called()
            lookup.return_value = self.image["digest"]
            attest.side_effect = [True, False]
            self.assertTrue(workflow._app_recovery_needed(*args))
            self.assertEqual(attest.call_args.kwargs["subject"], self.image["name"])
            attest.side_effect = [True, True]
            self.assertFalse(workflow._app_recovery_needed(*args))

    def test_reads_matching_oci_bundle_from_fallback_referrers_tag(self):
        def raw(doc):
            data = json.dumps(doc).encode()
            return data, f"sha256:{hashlib.sha256(data).hexdigest()}"

        bundle, bundle_digest = raw({"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json"})
        manifest, manifest_digest = raw({
            "subject": {"digest": self.image["digest"]},
            "layers": [{"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json", "digest": bundle_digest}],
        })
        referrers, _ = raw({"manifests": [{"mediaType": app_release.MANIFEST, "digest": manifest_digest}]})
        with patch.object(app_release, "_registry_token", return_value="Bearer scoped"), \
             patch.object(app_release, "_registry_read", side_effect=[None, referrers, manifest, bundle]) as fetch:
            self.assertEqual(list(app_release.image_bundles(self.api, self.image)), [json.loads(bundle)])
        self.assertEqual(fetch.call_args_list[1].args[1], f"manifests/{self.image['digest'].replace(':', '-')}")
        self.assertTrue(fetch.call_args.kwargs["redirect"])

    def test_registry_mismatch_after_push_fails_and_removes_credentials(self):
        auth = self.scratch / "auth"
        with patch.dict(os.environ, {"GITHUB_ACTOR": "github-actions"}), \
             patch.object(app_release, "registry_index", side_effect=[None, None, "sha256:" + "f" * 64]), \
             patch.object(app_release, "_oras", return_value=self.scratch / "oras"), patch.object(app_release, "run"):
            with self.assertRaisesRegex(KitError, "points at a different digest"):
                app_release.push_image(self.api, self.image, VERSION, self.scratch / "layout", auth, Mock())
        self.assertFalse((auth / "config.json").exists())

    def test_missing_image_copies_verified_index_and_rechecks_before_tagging(self):
        layout = self.scratch / "layout"
        guard = Mock()
        tool = self.scratch / "oras"
        with patch.dict(os.environ, {"GITHUB_ACTOR": "github-actions"}), \
             patch.object(app_release, "registry_index", side_effect=[None, None, self.image["digest"]]), \
             patch.object(app_release, "_oras", return_value=tool), patch.object(app_release, "run") as run:
            app_release.push_image(self.api, self.image, VERSION, layout, self.scratch / "auth", guard)
        guard.assert_called_once()
        self.assertEqual([call.args[0][:2] for call in run.call_args_list], [[str(tool), "cp"], [str(tool), "tag"]])
        self.assertEqual(run.call_args.args[0][-2:], [f"{self.image['name']}@{self.image['digest']}", VERSION])
