import os
import tomllib
import unittest
from unittest.mock import patch

from kit import ci, config, docs_validator, names, new, oss_check, parity
from kit.util import KitError, git

from helpers import UPSTREAM, PackageTestCase, commit, put, replace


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
    def test_go_quick_start_builds_without_a_version_api(self):
        for kind in ("original", "port"):
            with self.subTest(kind=kind), patch.object(new, "latest_go_patch", return_value=""):
                root, _ = self.package("go", kind)
                example = (root / "example_test.go").read_text()
                self.assertIn(example.rstrip(), (root / "README.md").read_text())
                self.assertIn('_ "github.com/bowerbird-si/laravel-go-demo"', example)
                self.assertIn("// Output: demo", example)
                for source in root.glob("*.go"):
                    self.assertNotIn("Version", source.read_text(), source.name)

    def test_prefixed_port_descriptions_are_rendered_once(self):
        for lang, description in (
            ("go", "Go port of mews/captcha: Generate demo values"),
            ("rust", "rUST PORT OF MEWS/CAPTCHA Generate demo values"),
        ):
            with self.subTest(lang=lang), patch.object(new, "latest_go_patch", return_value=""):
                root, cfg = self.package(lang, "port", "--description", description)
                self.assertEqual(cfg.description, f"{lang.title()} port of mews/captcha: generate demo values.")
                lead = f"{lang.title()} port of [`mews/captcha`]({UPSTREAM['url']}): generate demo values."
                for rel in ("README.md", "docs/index.md"):
                    self.assertIn(lead, (root / rel).read_text().splitlines())
                if lang == "rust":
                    manifest = tomllib.loads((root / "crates/laravel-rust-demo/Cargo.toml").read_text())
                    self.assertEqual(manifest["package"]["description"],
                                     cfg.description + " Community package, not affiliated with Laravel.")
                else:
                    self.assertEqual((root / "doc.go").read_text().splitlines()[0],
                                     "// Package demo is a Go port of mews/captcha: generate demo values.")
                report = oss_check.Report()
                oss_check.check_findability(root, cfg, report)
                self.assertEqual(report.findings, [])

    def test_port_scaffold_strips_leading_v_from_upstream_version(self):
        for label, args_version, info in (
            ("packagist", "13.39.0", {**UPSTREAM, "version": "v13.39.0"}),
            ("offline", "v13.39.0", {}),
        ):
            with self.subTest(label=label), patch.object(new, "packagist", return_value=info):
                dest = self.scratch / label
                code, _, error = self.cli("new", "laravel-rust-demo", "--lang", "rust", "--kind", "port",
                                          "--dir", str(dest), "--upstream", f"mews/captcha@{args_version}")
                self.assertEqual(code, 0, error)
                self.assertEqual(parity.load(dest).version, "13.39.0")

    def test_independent_port_descriptions(self):
        for lang, description in (
            ("rust", "rUST PORT OF CODELICIOUS/PHP-CODA-PARSER: Parse bank statements"),
            ("go", "independent GO implementation of the behaviour of "
                   "[`codelicious/php-coda-parser`](https://example.com/parser): Parse bank statements"),
        ):
            package = "codelicious/php-coda-parser"
            info = {**UPSTREAM, "license": "GPL-2.0", "url": "https://example.com/parser"}
            dest = self.scratch / f"demo-{lang}"
            name = f"laravel-{lang}-demo"
            with self.subTest(lang=lang), patch.object(new, "packagist", return_value=info), \
                    patch.object(new, "latest_go_patch", return_value=""):
                code, _, error = self.cli("new", name, "--lang", lang, "--kind", "port", "--dir", str(dest),
                                          "--upstream", f"{package}@3.5.1", "--description", description)
                self.assertEqual(code, 0, error)
                prefix = f"Independent {lang.title()} implementation of the behaviour of"
                cfg = config.load(dest)
                self.assertEqual(cfg.description, f"{prefix} {package}: parse bank statements.")
                lead = f"{prefix} [`{package}`]({info['url']}): parse bank statements."
                for rel in ("README.md", "docs/index.md"):
                    self.assertIn(lead, (dest / rel).read_text().splitlines())
                if lang == "rust":
                    manifest = tomllib.loads((dest / f"crates/{name}/Cargo.toml").read_text())
                    self.assertEqual(manifest["package"]["description"], f"{cfg.description} {oss_check.DISCLAIMER}")
                else:
                    self.assertEqual((dest / "doc.go").read_text().splitlines()[0],
                                     "// Package demo is an independent Go implementation of the behaviour of "
                                     f"{package}: parse bank statements.")
                report = oss_check.Report()
                oss_check.check_findability(dest, cfg, report)
                self.assertEqual(report.findings, [])

    def test_adopting_an_unknown_licence_with_an_independent_decision(self):
        with patch.dict(UPSTREAM, license="NOASSERTION"):
            pending, cfg = self.package()
        self.assertTrue(cfg.description.startswith("Rust port of mews/captcha: "))
        root = self.scratch / "laravel-rust-demo"
        pin = (pending / "parity.toml").read_text().replace('license = "NOASSERTION"',
                                                            'license = "NOASSERTION"\nporting = "independent"')
        put(root, "parity.toml", pin)
        code, _, error = self.cli("--root", str(root), "upgrade", "--adopt", "--lang", "rust", "--kind", "port")
        self.assertEqual(code, 0, error)
        prefix = "Independent Rust implementation of the behaviour of"
        self.assertTrue(config.load(root).description.startswith(f"{prefix} mews/captcha: "))
        self.assertIn(f"{prefix} [`mews/captcha`]({UPSTREAM['url']}): ", (root / "docs/index.md").read_text())

    def test_bundled_licence_scaffold(self):
        expression = "MIT AND Unicode-3.0 AND BSD-3-Clause"
        for lang in ("go", "rust"):
            name = f"laravel-{lang}-demo"
            dest = self.scratch / name
            with self.subTest(lang=lang), patch.object(new, "latest_go_patch", return_value=""):
                code, output, error = self.cli("new", name, "--lang", lang, "--kind", "original",
                                               "--dir", str(dest), "--license", expression)
            self.assertEqual(code, 0, error)
            self.assertIn("If you bundle third-party data or code, add its licence text under LICENSES/ and list it in "
                          "the licence expression (STANDARDS.md section 2).", output)
            cfg = config.load(dest)
            if lang == "rust":
                directory = dest / "crates" / name
                manifest = tomllib.loads((directory / "Cargo.toml").read_text())["package"]
                self.assertIn("LICENSES/**", manifest["include"])
                self.assertIn("NOTICE", manifest["include"])
                self.assertEqual(oss_check._field(
                    {"package": manifest}, tomllib.loads((dest / "Cargo.toml").read_text()), "license"), expression)
            else:
                directory = dest
                self.assertEqual(set(cfg.license.split(" AND ")), set(expression.split(" AND ")))
            for identifier in ("Unicode-3.0", "BSD-3-Clause"):
                path = directory / "LICENSES" / f"{identifier}.txt"
                self.assertEqual(path.read_text(), "")
                path.write_text(f"Example {identifier} text")
            report = oss_check.Report()
            oss_check.check_licence(dest, cfg, report, network=False)
            self.assertEqual(report.errors, [])
            readme = (dest / "README.md").read_text()
            generated = cfg.license if lang == "go" else expression
            self.assertIn(f"Licence: `{generated}`.", readme)
            self.assertIn(f"[![Licence: {generated}]", readme)

    def test_invalid_bundled_licence_scaffold_does_not_create_a_package(self):
        dest = self.scratch / "invalid"
        for lang in ("go", "rust"):
            for expression in ("MIT AND", "BSD-3-Clause", "MIT AND Made-Up-Licence"):
                with self.subTest(lang=lang, expression=expression):
                    code, _, error = self.cli("new", f"laravel-{lang}-demo", "--lang", lang, "--kind", "original",
                                               "--dir", str(dest), "--license", expression)
                    self.assertEqual(code, 1)
                    self.assertIn("--license", error)
                    self.assertFalse(dest.exists())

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

    def test_enabling_laravel_checks_and_syncs_disclaimers(self):
        root, cfg = self.package("rust", "original", "--no-laravel")
        manifest = "crates/laravel-rust-demo/Cargo.toml"
        disclaimer = oss_check.DISCLAIMER
        paths = {"README.md", "docs/index.md", manifest}

        def missing():
            with patch.object(docs_validator, "validate", return_value=[]):
                findings = oss_check.run_checks(root).errors
            return {f.where for f in findings if f.rule == "wording" and disclaimer in f.message}

        self.assertFalse(cfg.laravel)
        self.assertEqual(missing(), set())
        replace(root, "kit.toml", "laravel = false", "laravel = true")
        self.assertTrue(config.load(root).laravel)
        self.assertEqual(missing(), paths)

        original = (root / manifest).read_text()
        code, out, error = self.cli("--root", str(root), "readme")
        self.assertEqual(code, 0, error)
        self.assertIn(f'{manifest} [package]: set description = "Generate demo values. {disclaimer}"', out)
        self.assertEqual((root / manifest).read_text(), original)
        self.assertIn(f"Generate demo values.\n\n{disclaimer}", (root / "README.md").read_text())
        self.assertIn(f"Generate demo values.\n\n{disclaimer}", (root / "docs/index.md").read_text())
        self.assertEqual(missing(), {manifest})
        self.assertIn("README.md is up to date", self.cli("--root", str(root), "readme")[1])
        for rel in ("README.md", "docs/index.md"):
            self.assertEqual((root / rel).read_text().count(disclaimer), 1)
        replace(root, manifest, "Generate demo values.", f"Generate demo values. {disclaimer}")
        self.assertEqual(missing(), set())

    def test_framework_scaffolds_show_opt_in_requirements(self):
        for lang, manifest, requirement in (
            ("rust", "Cargo.toml", '# laravel-rust = { version = "0.4", default-features = false }'),
            ("go", "go.mod", "// require go.laravel.com v0.4.0"),
        ):
            with self.subTest(lang=lang), patch.object(new, "latest_go_patch", return_value=""):
                root, _ = self.package(lang, "original")
                self.assertIn(requirement, (root / manifest).read_text().splitlines())
                standalone, _ = self.package(lang, "port", "--no-laravel")
                self.assertNotIn(requirement, (standalone / manifest).read_text().splitlines())

    def test_scaffolds_pass_offline_checks_after_initial_commit(self):
        for lang, kind in (("rust", "port"), ("go", "original")):
            with self.subTest(lang=lang, kind=kind):
                root, cfg = self.package(lang, kind)
                commit(root)
                self.assertEqual(git(["status", "--porcelain"], root), "")
                with patch.object(docs_validator, "validate", return_value=[]) as docs, \
                     patch.object(names, "blocked", return_value=frozenset()), \
                     patch.object(ci, "in_ci", return_value=False):
                    code, output, error = self.cli("--root", str(root), "ci", "oss-check", "readme")
                docs.assert_called_once_with(root, cfg, oss_check.DOCS_REPO, oss_check.DOCS_PIN, network=False)
                self.assertEqual(code, 0, output + error)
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


class BladeCompanionNameTests(PackageTestCase):
    def test_oxblade_companion_is_a_laravel_package_with_its_own_slug(self):
        root = self.scratch / "oxblade-demo"
        code, _, error = self.cli("new", "oxblade-demo", "--lang", "rust", "--kind", "original", "--dir", str(root),
                                  "--description", "Generate demo values")
        self.assertEqual(code, 0, error)
        cfg = config.load(root)
        self.assertTrue(cfg.laravel)
        self.assertEqual(cfg.slug, "oxblade-demo")
        self.assertIn("Community package, not affiliated with Laravel.", (root / "README.md").read_text())
