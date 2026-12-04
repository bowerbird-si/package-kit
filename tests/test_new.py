import os
import unittest
from unittest.mock import patch

from kit import docs_validator, names, new, oss_check
from kit.util import KitError, git

from helpers import PackageTestCase, commit, put


class RenderTests(unittest.TestCase):
    def test_regular_and_inverted_sections_remove_standalone_tag_lines(self):
        template = "start\n  {{#port}}\nport {{name}}\n  {{/port}}\n{{^port}}\noriginal\n{{/port}}\nend\n"
        self.assertEqual(new.render(template, {"port": True, "name": "demo"}), "start\nport demo\nend\n")
        self.assertEqual(new.render(template, {"port": False}), "start\noriginal\nend\n")

    def test_github_expressions_are_untouched(self):
        template = "${{ github.ref }} ${{github}} {{name}}"
        self.assertEqual(new.render(template, {"name": "demo"}), "${{ github.ref }} ${{github}} demo")

    def test_unknown_variable_is_an_error(self):
        with self.assertRaisesRegex(KitError, r"template variable \{\{missing\}\} is not defined"):
            new.render("{{missing}}", {})


class GenerateTests(PackageTestCase):
    def test_rejects_bad_names_and_missing_or_invalid_upstream(self):
        dest = self.scratch / "invalid"
        for name, kind, opts, error in (
            ("other-demo", "original", [], r"laravel-rust-<thing>"),
            ("laravel-rust-Demo", "original", [], "lowercase letters"),
            ("laravel-rust-demo-", "original", [], "lowercase letters"),
            ("laravel-rust-demo", "port", [], "port needs --upstream"),
            ("laravel-rust-demo", "port", ["--upstream", "mews/captcha"], "--upstream is vendor/package@version"),
        ):
            with self.subTest(name=name, error=error), patch.object(new, "packagist") as lookup:
                code, _, stderr = self.cli("new", name, "--lang", "rust", "--kind", kind, "--dir", str(dest), *opts)
                self.assertEqual(code, 1)
                self.assertRegex(stderr, error)
                self.assertFalse(dest.exists())
                lookup.assert_not_called()

    def test_refuses_nonempty_destination_without_overwriting(self):
        dest = self.scratch / "existing"
        file = put(dest, "README.md", "Keep this.\n")
        code, _, error = self.cli("new", "laravel-go-demo", "--lang", "go", "--kind", "original",
                                  "--dir", str(dest))
        self.assertEqual(code, 1)
        self.assertIn("is not empty", error)
        self.assertEqual(list(dest.iterdir()), [file])
        self.assertEqual(file.read_text(), "Keep this.\n")

    def test_scaffolds_pass_offline_checks_after_initial_commit(self):
        for lang, kind in (("rust", "port"), ("go", "original")):
            with self.subTest(lang=lang, kind=kind):
                root, cfg = self.package(lang, kind)
                commit(root)
                self.assertEqual(git(["status", "--porcelain"], root), "")
                with patch.object(docs_validator, "validate", return_value=[]) as docs, \
                     patch.object(names, "blocked", return_value=frozenset()):
                    report = oss_check.run_checks(root, network=False)
                docs.assert_called_once_with(root, cfg, oss_check.DOCS_REPO, oss_check.DOCS_PIN, network=False)
                self.assertEqual(report.errors, [], "\n".join(map(str, report.findings)))
                self.assertEqual(os.readlink(root / ".claude/skills"), "../.agents/skills")
                self.assertTrue((root / ".claude/skills").is_dir())
                if lang == "rust":
                    crate = root / "crates/laravel-rust-demo"
                    for filename in ("README.md", "LICENSE", "NOTICE"):
                        self.assertEqual(os.readlink(crate / filename), f"../../{filename}")
                        self.assertTrue((crate / filename).samefile(root / filename))
                else:
                    self.assertTrue((root / "design/SPEC.md").is_file())
                    self.assertFalse((root / "parity.toml").exists())


class FollowerTests(PackageTestCase):
    def test_a_follower_port_has_no_oracle_of_its_own(self):
        from kit import parity
        source = "github.com/bowerbird-si/laravel-rust-demo@" + "c" * 40 + ":conformance/fixtures"
        with patch.object(parity, "sync", side_effect=KitError("offline")):
            root, cfg = self.package("go", "port", "--fixtures-from", source)
        text = (root / "parity.toml").read_text()
        self.assertIn(f'source = "{source}"', text)
        self.assertIn('path = "testdata/conformance"', text)
        self.assertNotIn("[environment]", text)
        self.assertNotIn("[regenerate]", text)
        self.assertFalse((root / "conformance").exists())
        self.assertTrue((root / "testdata/conformance").is_dir())
        p = parity.load(root)
        self.assertEqual(p.fixture_source, source)
        self.assertIn("never edit them", (root / "AGENTS.md").read_text())

    def test_fixtures_from_needs_a_port_and_a_pinned_source(self):
        code, _, error = self.cli("new", "laravel-go-x", "--lang", "go", "--kind", "original", "--dir",
                                  str(self.scratch / "x"), "--fixtures-from",
                                  "github.com/bowerbird-si/a@" + "c" * 40 + ":f")
        self.assertEqual(code, 1)
        self.assertIn("for ports", error)


class SlugTests(PackageTestCase):
    def test_slug_rule(self):
        _, rust = self.package("rust", "original")
        _, go = self.package("go", "original")
        self.assertEqual((rust.slug, go.slug), ("demo", "go-demo"))
