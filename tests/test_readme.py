import re
import tomllib

from kit import config, docs_validator, oss_check, readme
from kit.util import KitError

from helpers import PackageTestCase, put, replace


RUST_MANIFEST = "crates/laravel-rust-demo/Cargo.toml"
RUST_LIB = "crates/laravel-rust-demo/src/lib.rs"
RUST_REPO = "https://github.com/bowerbird-si/laravel-rust-demo"
RUST_BLOB = f"{RUST_REPO}/blob/main"
RUST_TREE = f"{RUST_REPO}/tree/main"
FORBID_UNSAFE = "#![forbid(unsafe_code)]"


class UnsafeBadgeTests(PackageTestCase):
    def unsafe_links(self, root, cfg):
        return [link for _, alt, _, link in readme.badge_list(root, cfg) if alt == "unsafe forbidden"]

    def test_scaffold_links_to_the_crate_root(self):
        root, cfg = self.package("rust", "original")
        self.assertEqual(self.unsafe_links(root, cfg), [f"{RUST_BLOB}/{RUST_LIB}"])
        self.assertIn(f"]({RUST_BLOB}/{RUST_LIB})", (root / "README.md").read_text())

    def test_workspace_prefers_the_main_source_then_the_first_other_source(self):
        root, cfg = self.package("rust", "original")
        for crate in ("aaa-helper", "bbb-helper"):
            put(root, f"crates/{crate}/Cargo.toml", f'[package]\nname = "{crate}"\n')
            put(root, f"crates/{crate}/src/lib.rs", "#![ forbid ( unsafe_code ) ]\n")
        self.assertEqual(self.unsafe_links(root, cfg), [f"{RUST_BLOB}/{RUST_LIB}"])
        # The main crate still inherits the workspace lint, but source evidence comes first.
        replace(root, RUST_LIB, FORBID_UNSAFE, f"// {FORBID_UNSAFE}")
        self.assertEqual(self.unsafe_links(root, cfg), [f"{RUST_BLOB}/crates/aaa-helper/src/lib.rs"])
        replace(root, "crates/aaa-helper/Cargo.toml", "[package]", "[package]\npublish = false")
        self.assertEqual(self.unsafe_links(root, cfg), [f"{RUST_BLOB}/crates/bbb-helper/src/lib.rs"])

    def test_workspace_lint_links_to_the_root_manifest(self):
        root, cfg = self.package("rust", "original")
        replace(root, RUST_LIB, FORBID_UNSAFE, "")
        self.assertEqual(self.unsafe_links(root, cfg), [f"{RUST_BLOB}/Cargo.toml"])

    def test_crate_lint_links_to_the_crate_manifest(self):
        root, cfg = self.package("rust", "original")
        replace(root, RUST_LIB, FORBID_UNSAFE, "")
        replace(root, "Cargo.toml", 'unsafe_code = "forbid"', "")
        replace(root, RUST_MANIFEST, "[lints]\nworkspace = true",
                '[lints.rust]\nunsafe_code = { level = "forbid", priority = 1 }')
        self.assertEqual(self.unsafe_links(root, cfg), [f"{RUST_BLOB}/{RUST_MANIFEST}"])

    def test_security_sensitive_package_omits_the_badge(self):
        root, _ = self.package("rust", "original")
        replace(root, "kit.toml", "security_sensitive = false", "security_sensitive = true")
        self.assertEqual(self.unsafe_links(root, config.load(root)), [])

    def test_manifest_without_a_checked_target_omits_the_badge(self):
        root, cfg = self.package("rust", "original")
        (root / RUST_LIB).unlink()
        self.assertEqual(self.unsafe_links(root, cfg), [])

    def test_binary_root_is_evidence_only_for_an_app(self):
        root, cfg = self.package("rust", "original")
        main = "crates/laravel-rust-demo/src/main.rs"
        (root / RUST_LIB).rename(root / main)
        self.assertEqual(self.unsafe_links(root, cfg), [])
        cfg.app = config.App(bin=cfg.name)
        self.assertEqual(self.unsafe_links(root, cfg), [f"{RUST_BLOB}/{main}"])

    def test_a_workspace_with_an_unprotected_target_omits_the_badge(self):
        root, cfg = self.package("rust", "original")
        put(root, "crates/helper/Cargo.toml", '[package]\nname = "helper"\n')
        put(root, "crates/helper/src/lib.rs", "")
        self.assertEqual(self.unsafe_links(root, cfg), [])

    def test_custom_source_path_is_url_encoded(self):
        root, cfg = self.package("rust", "original")
        (root / RUST_LIB).rename(root / "crates/laravel-rust-demo/src/lib (custom).rs")
        replace(root, RUST_MANIFEST, "[dependencies]", '[lib]\npath = "src/lib (custom).rs"\n\n[dependencies]')
        self.assertEqual(self.unsafe_links(root, cfg),
                         [f"{RUST_BLOB}/crates/laravel-rust-demo/src/lib%20%28custom%29.rs"])


class ReadmeTests(PackageTestCase):
    def test_docs_badge_for_unlisted_and_listed_packages(self):
        for language in ("rust", "go"):
            with self.subTest(language=language):
                root, cfg = self.package(language, "original")
                row = readme.badge_list(root, cfg)
                self.assertEqual([link for kind, _, _, link in row if kind == "docs"],
                                 [f"https://github.com/bowerbird-si/{cfg.name}/blob/main/docs/index.md"])
                self.assertIn(("Licence: MIT", "LICENSE"),
                              [(alt, link) for kind, alt, _, link in row if kind == "licence"])
                replace(root, "kit.toml", "listed = false", "listed = true")
                row = readme.badge_list(root, cfg)
                self.assertEqual([link for kind, _, _, link in row if kind == "docs"],
                                 [f"https://oss.bowerbird.si/{cfg.slug}/"])

    def test_workspace_port_readme_has_no_relative_repository_links(self):
        root, cfg = self.package()
        replace(root, "Cargo.toml", 'license = "MIT"', 'license = "MIT AND ODbL-1.0"')
        replace(root, RUST_LIB, FORBID_UNSAFE, "")
        readme.write(root, cfg)
        text = (root / "README.md").read_text()
        self.assertIn(f"[`parity.toml`]({RUST_BLOB}/parity.toml)", text)
        for marker in readme.MARKER_RE.finditer(text):
            with self.subTest(block=marker["name"]):
                links = re.findall(r"\]\(([^)]+)\)", marker["body"])
                self.assertFalse([link for link in links if link.startswith(
                    ("docs/", "parity.toml", "Cargo.toml", "crates/"))])

    def test_mixed_licence_member_removes_the_mit_badge(self):
        root, cfg = self.package("rust", "original")
        self.assertIn("Licence: MIT", readme.badges(root, cfg))
        put(root, "crates/extra-icons/Cargo.toml",
            '[package]\nname = "extra-icons"\nrust-version.workspace = true\nlicense = "MIT AND ISC"\n'
            '[package.metadata.kit-icon-data]\nlicenses = ["ISC"]\n')
        self.assertNotIn("Licence: MIT", readme.badges(root, cfg))
        self.assertNotIn("licence", readme.generate(root, cfg))
        replace(root, "crates/extra-icons/Cargo.toml", 'license = "MIT AND ISC"', 'license = "MIT"')
        replace(root, "crates/extra-icons/Cargo.toml", 'licenses = ["ISC"]', 'licenses = ["MIT"]')
        self.assertIn("Licence: MIT", readme.badges(root, cfg))

    def test_go_bundled_licence_updates_badge_line_and_catalogue(self):
        root, cfg = self.package("go", "original")
        self.assertEqual(cfg.license, "MIT")
        self.assertIn("Licence: [MIT](LICENSE).", (root / "README.md").read_text())
        expression = "MIT AND ODbL-1.0 AND DBCL-1.0"
        replace(root, "kit.toml", "[package]", f'[package]\nlicense = "{expression}"')
        cfg = config.load(root)
        self.assertCountEqual(readme.stale_sections(root, cfg), ["badges", "licence"])
        self.assertCountEqual(readme.write(root, cfg), ["badges", "licence"])
        readme_text = (root / "README.md").read_text()
        self.assertIn(f"Licence: {expression}", readme_text)
        self.assertIn("licence-MIT%20AND%20ODbL--1.0%20AND%20DBCL--1.0-blue", readme_text)
        self.assertIn(f"Licence: `{expression}`.", readme_text)
        [entry] = tomllib.loads(docs_validator.entry(root, cfg))["package"]
        self.assertEqual(entry["license"], expression)
        self.assertEqual(readme.write(root, cfg), [])

    def test_go_translated_code_licence(self):
        root, _ = self.package("go", "original")
        replace(root, "kit.toml", "[package]", '[package]\nlicense = "MIT AND BSD-3-Clause"')
        line = readme.generate(root, config.load(root))["licence"]
        self.assertIn("[NOTICE](NOTICE) and [LICENSES/](LICENSES/) for third-party licences.", line)
        self.assertNotIn("bundled data", line)

    def test_go_bundled_licence_migrates_an_old_scaffold(self):
        root, _ = self.package("go", "original")
        replace(root, "README.md",
                "Maintenance status: active.\n\n<!-- kit:licence -->\nLicence: [MIT](LICENSE).\n<!-- /kit:licence -->",
                "Maintenance status: active. MIT licensed, see [LICENSE](LICENSE).")
        replace(root, "kit.toml", "[package]", '[package]\nlicense = "MIT AND ODbL-1.0"')
        cfg = config.load(root)
        self.assertIn("licence", readme.stale_sections(root, cfg))
        readme.write(root, cfg)
        text = (root / "README.md").read_text()
        self.assertIn("Maintenance status: active.", text)
        self.assertNotIn("MIT licensed, see [LICENSE]", text)
        self.assertIn("Licence: `MIT AND ODbL-1.0`.", text)
        self.assertEqual(readme.write(root, cfg), [])

    def test_rust_bundled_licence_updates_badge_and_migrates_scaffold(self):
        root, cfg = self.package("rust", "original")
        expression = "MIT AND ODbL-1.0"
        replace(root, "Cargo.toml", 'license = "MIT"', f'license = "{expression}"')
        self.assertCountEqual(readme.stale_sections(root, cfg), ["badges", "licence"])
        self.assertCountEqual(readme.write(root, cfg), ["badges", "licence"])
        text = (root / "README.md").read_text()
        self.assertIn(f"[![Licence: {expression}]", text)
        self.assertIn("licence-MIT%20AND%20ODbL--1.0-blue?style=flat)](#status-and-licence)", text)
        self.assertIn(f"Licence: `{expression}`.", text)
        self.assertIn(f"[NOTICE]({RUST_BLOB}/crates/laravel-rust-demo/NOTICE)", text)
        self.assertIn(f"[LICENSES/]({RUST_TREE}/crates/laravel-rust-demo/LICENSES/)", text)
        self.assertIn("Maintenance status: active.", text)
        self.assertNotIn("MIT licensed, see [LICENSE]", text)
        self.assertNotIn("[![Licence: MIT]", text)
        self.assertEqual(readme.write(root, cfg), [])
        replace(root, "Cargo.toml", f'license = "{expression}"', 'license = "MIT"')
        self.assertCountEqual(readme.write(root, cfg), ["badges", "licence"])
        self.assertIn("Licence: [MIT](LICENSE).", (root / "README.md").read_text())

    def test_rust_workspace_reports_combined_terms_and_each_published_crate(self):
        root, cfg = self.package()
        put(root, "crates/another/Cargo.toml",
            '[package]\nname = "another"\nlicense = "MIT AND ODbL-1.0 AND CC0-1.0"\n')
        put(root, "crates/more/Cargo.toml",
            '[package]\nname = "more"\nlicense = "MIT AND CC0-1.0"\n')
        put(root, "crates/internal/Cargo.toml",
            '[package]\nname = "internal"\npublish = false\nlicense = "MIT AND ISC"\n')
        # A published port has eight badge candidates. Keep the combined licence visible.
        put(root, "CHANGELOG.md", "## [1.0.0] - 2026-01-01\n")
        row = readme.badge_list(root, cfg)
        self.assertEqual(len(row), readme.BADGE_LIMIT + 1)
        self.assertIn(("Licence: MIT AND ODbL-1.0 AND CC0-1.0", "#status-and-licence"),
                      [(alt, link) for kind, alt, _, link in row if kind == "licence"])
        readme.write(root, cfg)
        text = (root / "README.md").read_text()
        self.assertIn("Licence: `MIT AND ODbL-1.0 AND CC0-1.0`.", text)
        self.assertIn("- `laravel-rust-demo`: `MIT`.", text)
        self.assertIn(f"- `more`: `MIT AND CC0-1.0`. See [NOTICE]({RUST_BLOB}/crates/more/NOTICE)", text)
        self.assertIn(f"[LICENSES/]({RUST_TREE}/crates/more/LICENSES/)", text)
        self.assertNotIn("`internal`", text)

    def test_disclaimer_edits_point_to_the_inherited_description(self):
        root, cfg = self.package("rust", "original")
        for crate in ("laravel-rust-demo", "demo-helper"):
            put(root, f"crates/{crate}/Cargo.toml",
                f'[package]\nname = "{crate}"\ndescription.workspace = true\nrust-version.workspace = true\n')
        replace(root, "Cargo.toml", "[workspace.package]", '[workspace.package]\ndescription = "Shared intro."')
        self.assertEqual(readme.crate_disclaimer_edits(root, cfg), [
            f'Cargo.toml [workspace.package]: set description = "Shared intro. {oss_check.DISCLAIMER}"',
        ])

    def test_missing_docs_index_is_not_skipped(self):
        root, cfg = self.package("go", "original")
        (root / "docs/index.md").unlink()
        report = oss_check.Report()
        oss_check.check_wording(root, cfg, report)
        self.assertTrue(any(f.where == "docs/index.md" and oss_check.DISCLAIMER in f.message
                            for f in report.errors))

    def test_write_refills_markers_and_is_idempotent(self):
        root, cfg = self.package()
        original = (root / "README.md").read_text()
        replace(root, "README.md", "| partial |", "| stale |")
        replace(root, "README.md", "1 tests", "99 tests")
        self.assertEqual(readme.stale_sections(root, cfg), ["counts", "parity"])
        self.assertCountEqual(readme.write(root, cfg), ["counts", "parity"])
        self.assertEqual((root / "README.md").read_text(), original)
        self.assertEqual(readme.write(root, cfg), [])
        self.assertEqual(readme.stale_sections(root, cfg), [])

    def test_missing_required_markers_are_reported_without_rewriting(self):
        root, cfg = self.package()
        path = replace(root, "README.md", "<!-- /kit:parity -->", "")
        replace(root, "README.md", "<!-- kit:compatibility -->", "")
        content = path.read_text()
        self.assertEqual(readme.stale_sections(root, cfg), ["compatibility", "parity"])
        with self.assertRaisesRegex(KitError, "lacks the markers for compatibility, parity"):
            readme.write(root, cfg)
        self.assertEqual(path.read_text(), content)

    def test_rust_counts_tests_fuzz_and_parity_fixtures(self):
        root, cfg = self.package()
        tests = "#[test]\nfn sync_test() {}\n#[tokio::test]\nasync fn async_test() {}\n"
        put(root, "tests/demo.rs", tests)
        put(root, "fuzz/fuzz_targets/demo.rs", "fn main() {}\n")
        replace(root, "parity.toml", "count = 0", "count = 1204")
        for path in (".agents/demo.rs", "vendor/demo.rs", "extra/vendor/demo.rs"):
            put(root, path, tests)
        self.assertEqual(readme.counts(root, cfg),
                         "3 tests · 1,204 PHP fixtures · 1 fuzz target (counted by `kit readme`)")

    def test_go_counts_tests_examples_and_fuzz_functions(self):
        root, cfg = self.package("go", "original")
        tests = "func TestAnother() {}\nfunc ExampleAnother() {}\nfunc FuzzAnother() {}\n"
        put(root, "extra_test.go", tests)
        for path in (".agents/demo_test.go", "vendor/demo_test.go", "extra/vendor/demo_test.go"):
            put(root, path, tests)
        self.assertEqual(readme.counts(root, cfg), "4 tests · 1 fuzz target (counted by `kit readme`)")


class CompatibilityTests(PackageTestCase):
    def rust_framework(self, root, requirement):
        replace(root, RUST_MANIFEST, "[dependencies]\n",
                f'[dependencies]\nlaravel-rust = "{requirement}"\n')

    def lock_framework(self, root, *versions):
        put(root, "Cargo.lock", "version = 4\n" + "".join(
            f'\n[[package]]\nname = "laravel-rust"\nversion = "{v}"\n' for v in versions))

    def test_framework_per_crate(self):
        root, cfg = self.package("rust", "original")
        put(root, "crates/laravel-rust-demo-core/Cargo.toml",
            '[package]\nname = "laravel-rust-demo-core"\nversion.workspace = true\nrust-version.workspace = true\n')
        put(root, "crates/laravel-rust-demo-core/src/lib.rs", "")
        replace(root, "Cargo.toml", "# laravel-rust = { version", "laravel-rust = { version")
        replace(root, RUST_MANIFEST, "[dependencies]\n", "[dependencies]\nlaravel-rust.workspace = true\n")
        self.lock_framework(root, "0.4.0")
        self.assertEqual(readme.compatibility(root, cfg).splitlines(), [
            "| Crate | Framework | Lowest supported | Latest tested | MSRV |",
            "| --- | --- | --- | --- | --- |",
            "| `laravel-rust-demo` | `laravel-rust` 0.4 | 0.4.0 | 0.4.0 | 1.99 |",
            "| `laravel-rust-demo-core` | none | — | — | 1.99 |",
        ])
        self.assertEqual(readme.compatibility_values(root, cfg), {
            "framework": "laravel-rust 0.4",
            "frameworks": {"laravel-rust-demo": "laravel-rust 0.4", "laravel-rust-demo-core": None},
            "toolchain": {"rust": "1.99"},
            "artifacts": ["laravel-rust-demo", "laravel-rust-demo-core"],
        })

    def test_requirements_supply_the_lowest_release_without_a_lockfile(self):
        root, cfg = self.package("rust", "original")
        manifest = (root / RUST_MANIFEST).read_text()
        for requirement, lowest in [
            ("0.2", "0.2.0"), ("^0.2", "0.2.0"), ("~0.2", "0.2.0"),
            ("0.2.1", "0.2.1"), ("^0.2.1", "0.2.1"), ("=0.2.0", "0.2.0"),
            (">=0.2.2, <0.3", "0.2.2"), (">=0.2.2, >=0.2.10, <0.3", "0.2.10"),
            ("~0.2.3", "0.2.3"), ("1", "1.0.0"), ("^1", "1.0.0"),
            (">0.2.3, <0.3", "0.2.4"), (">0.2", "0.3.0"),
            (">=0.2.0-beta.2, >=0.2.0-beta.10", "0.2.0-beta.10"),
            (">0.2.0-beta.2", "0.2.0-beta.2.0"),
            ("0.2.*", "0.2.0"), ("*", "—"), ("<0.3", "—"),
        ]:
            with self.subTest(requirement=requirement):
                put(root, RUST_MANIFEST, manifest)
                self.rust_framework(root, requirement)
                self.assertIn(f"| `laravel-rust` {requirement} | {lowest} | — |",
                              readme.compatibility(root, cfg))

    def test_chooses_highest_matching_locked_release_before_falling_back(self):
        root, cfg = self.package("rust", "original")
        self.rust_framework(root, ">=0.2.2, <0.3")
        self.lock_framework(root, "0.3.0", "0.2.9", "0.2.10", "0.2.11-rc.2")
        self.assertIn("| 0.2.2 | 0.2.10 |", readme.compatibility(root, cfg))
        self.lock_framework(root, "0.2.1", "0.3.0-rc.10", "0.3.0-rc.2")
        self.assertIn("| 0.2.2 | 0.3.0-rc.10 |", readme.compatibility(root, cfg))
        put(root, "Cargo.lock", 'version = 4\n\n[[package]]\nname = "other"\nversion = "1.0.0"\n')
        self.assertIn("| 0.2.2 | — |", readme.compatibility(root, cfg))

    def test_go_requirement_supplies_both_releases(self):
        root, cfg = self.package("go", "original")
        path = root / "go.mod"
        manifest = path.read_text()
        info = readme.compatibility_values(root, cfg)
        module, go = info["artifacts"][0], info["toolchain"]["go"]
        for directives, expected in [
            ("", "none | — | —"),
            ("exclude (\n\tgo.laravel.com v0.2.0\n)\n", "none | — | —"),
            ("require go.laravel.com v0.2.0\n", "`go.laravel.com` v0.2.0 | v0.2.0 | v0.2.0"),
            ("require (\n\tgo.laravel.com v0.2.0 // indirect\n)\n", "`go.laravel.com` v0.2.0 | v0.2.0 | v0.2.0"),
        ]:
            with self.subTest(directives=directives):
                path.write_text(manifest + "\n" + directives)
                self.assertEqual(readme.compatibility(root, cfg).splitlines(), [
                    "| Module | Framework | Lowest supported | Latest tested | Go |",
                    "| --- | --- | --- | --- | --- |",
                    f"| `{module}` | {expected} | {go} |",
                ])
        self.assertEqual(readme.compatibility_values(root, cfg), {**info, "framework": "go.laravel.com v0.2.0"})

    def test_check_and_write_after_lockfile_update(self):
        root, cfg = self.package("rust", "original")
        self.rust_framework(root, "0.2")
        self.lock_framework(root, "0.2.3")
        self.assertEqual(readme.write(root, cfg), ["compatibility"])
        self.lock_framework(root, "0.2.4")
        check = ("--root", str(root), "readme", "--check")
        path = root / "README.md"
        before = path.read_text()
        code, out, error = self.cli(*check)
        self.assertNotEqual(code, 0)
        self.assertIn("compatibility", out + error)
        self.assertEqual(path.read_text(), before)
        self.assertEqual(readme.write(root, cfg), ["compatibility"])
        after = path.read_text()
        self.assertIn("| 0.2.0 | 0.2.4 |", after)
        self.assertEqual(self.cli(*check)[0], 0)
        self.assertEqual(readme.write(root, cfg), [])
        self.assertEqual(path.read_text(), after)
