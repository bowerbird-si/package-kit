import contextlib
import io
import json
import tomllib
from pathlib import Path
from unittest.mock import patch

from kit import ci, config, go_proxy, oss_check, release
from kit.util import KitError, git
from helpers import PackageTestCase, commit, put, replace

CRATE = "laravel-rust-demo"
MODULE = "github.com/bowerbird-si/laravel-go-demo"
REPO = f"https://github.com/bowerbird-si/{CRATE}"
GIT_INSTALL = f"cargo add {CRATE} --git {REPO}"
DATED = "## [0.2.3] - 2026-12-01\n"


def home(root, install):
    return put(root, "docs/home.toml", f"install = {json.dumps(install)}\n")


class InstallTests(PackageTestCase):
    def apply(self, root, version=None, crate=None):
        with patch.object(ci, "required_bump", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release.main(root, True, version, crate), 0)
        return out.getvalue()

    def test_first_rust_release_rewrites_own_installs_only(self):
        root, _ = self.package("rust", "original")
        internal = root / "crates/internal"
        put(internal, "Cargo.toml", '[package]\nname = "internal"\nversion.workspace = true\npublish = false\n')
        unchanged = (
            f"cargo add other --git {REPO}\n"
            f"cargo add internal --git {REPO}\n"
            f"cargo add {CRATE} --path ../demo\n"
            f"cargo add {CRATE} --git {REPO}2\n"
            f"cargo add {CRATE} --git {REPO}#example\n"
            f"cargo add {CRATE} --git {REPO} --branch preview\n"
            f'{CRATE} = {{ git = "{REPO}", features = ["example"] }}\n'
        )
        readme = put(root, "README.md", f"{GIT_INSTALL}.git --branch main\n{unchanged}")
        page = put(root, "docs/guide/example.md", f'{CRATE} = {{ git = "{REPO}.git", branch = "main" }}\n')
        metadata = home(root, f'{CRATE} = {{ branch = "main", git = "{REPO}" }}')
        contributor = put(root, "CONTRIBUTING.md", unchanged + GIT_INSTALL)
        settings = root / "kit.toml"
        before = settings.read_bytes().replace(b"\n", b"\r\n")
        settings.write_bytes(before)
        plan = self.apply(root, "0.3.4")
        self.assertIn("kit.toml ([readme] listed = true)", plan)
        self.assertEqual(settings.read_bytes(), before.replace(b"listed = false", b"listed = true", 1))
        self.assertEqual(readme.read_text(), f"cargo add {CRATE}\n{unchanged}")
        self.assertEqual(page.read_text(), f'{CRATE} = "0.3"\n')
        self.assertEqual(tomllib.loads(metadata.read_text())["install"], f'{CRATE} = "0.3"')
        self.assertEqual(contributor.read_text(), unchanged + GIT_INSTALL)
        for path in (readme, page, metadata):
            self.assertIn(f"{path.relative_to(root)} (registry installs)", plan)

    def test_first_go_release_rewrites_main_and_commit_but_not_other_versions(self):
        root, _ = self.package("go", "original")
        other = MODULE + "-other"
        submodule = MODULE + "/adapter"
        put(root, "adapter/go.mod", f'module "{submodule}"\n')
        put(root, "example/go.mod", f"module {other}\n")
        readme = put(root, "README.md", f"go get {MODULE}@main\n"
                     f"go get {other}@main\ngo get {MODULE}@latest\ngo get {MODULE}\n")
        page = put(root, "docs/guide/example.md", f"go get {submodule}@83f17ca424ab\n")
        metadata = home(root, f"go get {MODULE}@main")
        self.apply(root)
        self.assertEqual(readme.read_text(), f"go get {MODULE}\n"
                         f"go get {other}@main\ngo get {MODULE}@latest\ngo get {MODULE}\n")
        self.assertEqual(page.read_text(), f"go get {submodule}\n")
        self.assertEqual(tomllib.loads(metadata.read_text())["install"], f"go get {MODULE}")

    def test_first_release_adds_missing_listing_key(self):
        for table_present in (True, False):
            with self.subTest(table_present=table_present):
                root, _ = self.package("go" if table_present else "rust", "original")
                settings = root / "kit.toml"
                original = settings.read_text()
                if table_present:
                    before = original.replace(next(line for line in original.splitlines(keepends=True)
                                                   if line.startswith("listed = ")), "")
                    after = before.replace("[readme]\n", "[readme]\nlisted = true\n")
                else:
                    start, end = original.index("[readme]"), original.index("[ci]")
                    before = original[:start] + original[end:]
                    after = before.replace("[ci]\n", "[readme]\nlisted = true\n\n[ci]\n")
                settings.write_text(before)
                self.assertIn("kit.toml ([readme] listed = true)", self.apply(root))
                self.assertEqual(settings.read_text(), after)

    def test_later_release_does_not_change_any_install_files(self):
        root, _ = self.package("rust", "original")
        readme = put(root, "README.md", GIT_INSTALL)
        page = put(root, "docs/guide/example.md", GIT_INSTALL)
        metadata = home(root, GIT_INSTALL)
        put(root, "CHANGELOG.md", DATED)
        before = {path: path.read_bytes() for path in (readme, page, metadata, root / "kit.toml")}
        for tag in (None, "v0.2.3"):
            with self.subTest(tag=tag):
                if tag:
                    commit(root)
                    git(["tag", tag], root)
                plan = self.apply(root, "0.2.4" if not tag else "0.2.5")
                self.assertNotIn("(registry installs)", plan)
                self.assertNotIn("kit.toml ([readme] listed = true)", plan)
                self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_new_go_module_in_a_released_package_rewrites_only_its_install(self):
        root, _ = self.package("go", "original")
        put(root, "CHANGELOG.md", DATED)
        commit(root)
        git(["tag", "v0.2.3"], root)
        submodule = MODULE + "/adapter"
        put(root, "adapter/go.mod", f"module {submodule}\n")
        readme = put(root, "README.md", f"go get {MODULE}@main\ngo get {submodule}@main\n")
        with patch.object(go_proxy, "base_refusal", return_value=None):
            self.apply(root)
        self.assertEqual(readme.read_text(), f"go get {MODULE}@main\ngo get {submodule}\n")

    def test_independent_release_only_rewrites_and_checks_the_selected_crate(self):
        root, _ = self.package("rust", "original")
        replace(root, "kit.toml", 'kind = "original"',
                'kind = "original"\nindependent_crates = true')
        replace(root, f"crates/{CRATE}/Cargo.toml", "version.workspace = true", 'version = "0.1.0"')
        put(root, "crates/sibling/Cargo.toml", '[package]\nname = "sibling"\nversion = "0.1.0"\n')
        sibling_install = f"cargo add sibling --git {REPO}"
        readme = put(root, "README.md", f"{GIT_INSTALL}\n{sibling_install}\n")
        metadata = home(root, sibling_install)
        self.assertIn("kit.toml ([readme] listed = true)", self.apply(root, crate=CRATE))
        settings = root / "kit.toml"
        self.assertIs(tomllib.loads(settings.read_text())["readme"]["listed"], True)
        self.assertEqual(readme.read_text(), f"cargo add {CRATE}\n{sibling_install}\n")
        self.assertEqual(tomllib.loads(metadata.read_text())["install"], sibling_install)
        self.assertEqual(self.findings(root), [])
        home(root, GIT_INSTALL)
        self.assertEqual([f.message for f in self.findings(root)],
                         [f"{CRATE} is released, use `cargo add {CRATE}`"])

        replace(root, "kit.toml", "listed = true", "listed = false")
        before = settings.read_bytes()
        plan = self.apply(root, crate="sibling")
        self.assertNotIn("kit.toml ([readme] listed = true)", plan)
        self.assertEqual(settings.read_bytes(), before)
        self.assertIn("cargo add sibling\n", readme.read_text())

    def test_release_refuses_symlinked_kit_toml_before_any_write(self):
        root, _ = self.package("rust", "original")
        changelog = root / "CHANGELOG.md"
        before = changelog.read_bytes()
        settings = root / "kit.toml"
        contents = settings.read_bytes()
        outside = settings.rename(self.scratch / "kit.toml")
        settings.symlink_to(outside)
        with self.assertRaisesRegex(KitError, "kit.toml must not be a symlink"):
            self.apply(root)
        self.assertEqual(changelog.read_bytes(), before)
        self.assertTrue(settings.is_symlink())
        self.assertEqual(outside.read_bytes(), contents)

    def test_first_release_refuses_symlinked_home_before_any_write(self):
        root, _ = self.package("rust", "original")
        readme = put(root, "README.md", GIT_INSTALL)
        outside = put(self.scratch, "home.toml", f'install = "{GIT_INSTALL}"\n')
        link = root / "docs/home.toml"
        link.symlink_to(outside)
        before = (root / "CHANGELOG.md").read_bytes()
        with self.assertRaisesRegex(KitError, r"docs/home.toml must not be a symlink"):
            self.apply(root, "0.3.4")
        self.assertEqual((root / "CHANGELOG.md").read_bytes(), before)
        self.assertEqual(readme.read_text(), GIT_INSTALL)
        self.assertIn(GIT_INSTALL, outside.read_text())

    def test_changelog_write_failure_rolls_back_documentation_policy_and_listing(self):
        root, _ = self.package("rust", "original")
        readme = put(root, "README.md", GIT_INSTALL)
        metadata = home(root, GIT_INSTALL)
        changelog = root / "CHANGELOG.md"
        policy = root / "SECURITY.md"
        settings = root / "kit.toml"
        before = {path: path.read_bytes() for path in (readme, metadata, changelog, policy, settings)}
        write_text = Path.write_text

        def fail_changelog(path, *args, **kwargs):
            if path == changelog:
                self.assertIs(tomllib.loads(settings.read_text())["readme"]["listed"], True)
                raise OSError("test changelog write failure")
            return write_text(path, *args, **kwargs)

        with patch.object(Path, "write_text", fail_changelog):
            with self.assertRaisesRegex(KitError, "test changelog write failure"):
                self.apply(root, "0.3.4")
        self.assertEqual({path: path.read_bytes() for path in before}, before)

    def findings(self, root):
        report = oss_check.Report()
        oss_check.check_installs(root, config.load(root), report)
        return report.findings

    def test_home_and_readme_only_flag_released_artifacts(self):
        root, _ = self.package("rust", "original")
        replace(root, "README.md", f'{CRATE} = {{ git = "{REPO}" }}', GIT_INSTALL)
        home(root, GIT_INSTALL)
        self.assertFalse([f for f in oss_check.run_checks(root).findings if f.rule == "install"])
        put(root, "CHANGELOG.md", DATED)
        findings = [f for f in oss_check.run_checks(root).findings if f.rule == "install"]
        self.assertEqual([(f.where, f.warning) for f in findings],
                         [("docs/home.toml", False), ("README.md", True)])
        self.assertTrue(all(f.message.endswith(f"`cargo add {CRATE}`") for f in findings))

    def test_home_registry_suggestions_for_rust_path_and_git_table(self):
        root, _ = self.package("rust", "original")
        put(root, "CHANGELOG.md", DATED)
        for snippet, registry in ((f"cargo add {CRATE} --path ../demo", f"cargo add {CRATE}"),
                                  (f"cargo add --git {REPO} {CRATE}", f"cargo add {CRATE}"),
                                  (f'{CRATE} = {{ git = "{REPO}" }}', f'{CRATE} = "0.2"')):
            with self.subTest(snippet=snippet):
                home(root, snippet)
                errors = [f for f in self.findings(root) if not f.warning]
                self.assertEqual(len(errors), 1)
                self.assertIn(registry, errors[0].message)

    def test_go_check_rejects_main_and_commit_not_latest_or_tags(self):
        root, _ = self.package("go", "original")
        put(root, "CHANGELOG.md", DATED)
        for suffix, error in (("@main", True), ("@83f17ca424ab", True), ("@latest", False),
                              ("@v0.2.3", False), ("", False)):
            with self.subTest(suffix=suffix):
                home(root, f"go get {MODULE}{suffix}")
                errors = [f for f in self.findings(root) if not f.warning]
                self.assertEqual(bool(errors), error)
                if error:
                    self.assertIn(f"go get {MODULE}", errors[0].message)
