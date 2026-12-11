import json
from unittest.mock import patch
from urllib.error import URLError

from kit import config, docs_validator, framework, new, oss_check, readme

from helpers import PackageTestCase, commit, put


class OutdatedTests(PackageTestCase):
    def setUp(self):
        super().setUp()
        lookup = patch.object(new, "latest_go_patch", return_value="")
        lookup.start()
        self.addCleanup(lookup.stop)

    def invoke(self, root, *options):
        return self.cli("--root", str(root), "outdated", *options)

    def test_rust_checks_workspace_aliases_targets_and_companion_crates(self):
        root, _ = self.package("rust", "original")
        workspace = root / "Cargo.toml"
        workspace.write_text(workspace.read_text().replace(
            "[workspace.dependencies]", '[workspace.dependencies]\nframework = { package = "laravel-rust", version = "0.2" }'
        ))
        manifest = root / "crates/laravel-rust-demo/Cargo.toml"
        manifest.write_text(manifest.read_text().replace("[dependencies]", "[dependencies]\nframework.workspace = true"))
        put(root, "crates/adapter/Cargo.toml", """[package]
name = "adapter"

[target.'cfg(unix)'.dev-dependencies]
laravel-rust-http = "=0.3.0"
laravel-rust-format = "0.1"
""")
        with patch.object(framework, "rust_releases", return_value=["0.3.0", "0.2.9", "0.3.1"]):
            code, out, err = self.invoke(root, "--json")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out), {
                "package": "laravel-rust-demo", "language": "rust", "latest": "0.3.1", "behind": True,
                "requirements": [
                    {"manifest": "crates/adapter/Cargo.toml", "dependency": "laravel-rust-http", "version": "=0.3.0"},
                    {"manifest": "crates/laravel-rust-demo/Cargo.toml", "dependency": "laravel-rust", "version": "0.2"},
                ],
            })
            code, out, _ = self.invoke(root, "--strict")
            self.assertEqual(code, 1)
            self.assertIn("Latest Laravel for Rust: 0.3.1 (behind)", out)

            workspace.write_text(workspace.read_text().replace('version = "0.2"', 'version = "0.3"'))
            code, out, _ = self.invoke(root, "--json", "--strict")
            self.assertEqual(code, 0)
            self.assertIs(json.loads(out)["behind"], False)

    def test_go_checks_each_module_by_minor(self):
        root, _ = self.package("go", "original")
        mod = root / "go.mod"
        mod.write_text(mod.read_text() + "\nrequire go.laravel.com v0.3.0\n")
        put(root, "adapter/go.mod", "module example.test/adapter\n\n"
             "require (\n\tgo.laravel.com v0.2.7 // indirect\n)\n")
        put(root, "vendor/ignored/go.mod", "require go.laravel.com v0.1.0\n")
        with patch.object(framework, "go_latest", return_value="v0.3.5"):
            code, out, err = self.invoke(root, "--json")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out), {
                "package": "laravel-go-demo", "language": "go", "latest": "0.3.5", "behind": True,
                "requirements": [
                    {"manifest": "go.mod", "dependency": "go.laravel.com", "version": "v0.3.0"},
                    {"manifest": "adapter/go.mod", "dependency": "go.laravel.com", "version": "v0.2.7"},
                ],
            })
            self.assertEqual(self.invoke(root, "--json", "--strict")[0], 1)
            put(root, "adapter/go.mod", "require go.laravel.com v0.3.1\n")
            code, out, _ = self.invoke(root, "--json", "--strict")
            self.assertEqual(code, 0)
            self.assertIs(json.loads(out)["behind"], False)

    def test_no_framework_dependency_has_no_lookup(self):
        for language in ("rust", "go"):
            with self.subTest(language=language), patch.object(framework, "_registry_json") as lookup:
                root, cfg = self.package(language, "original")
                code, out, err = self.invoke(root, "--json", "--strict")
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(json.loads(out), {"package": cfg.name, "language": language,
                                                   "requirements": [], "latest": None, "behind": None})
                self.assertIn("no framework dependency", self.invoke(root)[1])
                lookup.assert_not_called()

    def test_registry_failure_keeps_requirements_and_exits_zero(self):
        root, _ = self.package("go", "original")
        put(root, "go.mod", "module example.test/demo\nrequire go.laravel.com v0.2.0\n")
        with patch.object(framework, "_registry_json", side_effect=URLError("offline")):
            code, out, err = self.invoke(root, "--strict")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("go.laravel.com v0.2.0", out)
            self.assertIn("unavailable", out)
            code, out, err = self.invoke(root, "--json", "--strict")
            self.assertEqual((code, err), (0, ""))
            data = json.loads(out)
            self.assertIsNone(data["latest"])
            self.assertIsNone(data["behind"])
            self.assertEqual(data["requirements"][0]["version"], "v0.2.0")

    def test_oss_check_only_warns_when_network_is_enabled(self):
        root, _ = self.package("rust", "original")
        manifest = root / "crates/laravel-rust-demo/Cargo.toml"
        manifest.write_text(manifest.read_text().replace("[dependencies]", '[dependencies]\nlaravel-rust = "0.2"'))
        readme.write(root, config.load(root))
        commit(root)
        cli = ("--root", str(root), "oss-check")
        with patch.object(docs_validator, "validate", return_value=[]), \
             patch.object(oss_check, "check_listing"), patch.object(oss_check, "check_github"), \
             patch.object(framework, "rust_releases", return_value=["0.3.0"]) as lookup:
            code, out, err = self.cli(*cli)
            self.assertEqual((code, err), (0, ""))
            self.assertNotIn("[framework]", out)
            lookup.assert_not_called()

            code, out, err = self.cli(*cli, "--network")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("! [framework] crates/laravel-rust-demo/Cargo.toml: framework requirement 0.2 is behind "
                          "the latest Laravel for Rust 0.3.0; see `kit outdated`", out)
            lookup.assert_called_once()

            lookup.side_effect = URLError("offline")
            code, out, err = self.cli(*cli, "--network")
            self.assertEqual((code, err), (0, ""))
            self.assertNotIn("[framework]", out)
