import contextlib
import io
import tomllib
from unittest.mock import patch

from kit import ci, release
from kit.util import KitError, git
from test_ci import GeneratedTestCase


class ReleaseTests(GeneratedTestCase):
    def test_bump_arithmetic_table(self):
        for base, breaking, feature, want in [
            ("0.2.4", True, False, "0.3.0"),
            ("0.2.4", False, True, "0.2.5"),
            ("0.2.4", False, False, "0.2.5"),
            ("1.2.4", True, False, "2.0.0"),
            ("1.2.4", False, True, "1.3.0"),
            ("1.2.4", False, False, "1.2.5"),
        ]:
            with self.subTest(base=base, breaking=breaking, feature=feature):
                self.assertEqual(release.bump_version(base, release._commit_bump(base, breaking, feature)), want)

    def test_semver_bump_enforced_before_touching_files(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.2.4"], root)
        self.commit_after_edit(root, "feat: add a helper")
        changelog = root / "CHANGELOG.md"
        original = changelog.read_bytes()
        with patch.object(ci, "required_bump", return_value="minor"):
            with self.assertRaisesRegex(KitError, "0.2.5 is below the required 0.3.0"):
                release.main(root, apply=True, target="0.2.5")
        self.assertEqual(changelog.read_bytes(), original)
        self.assertEqual(git(["tag", "--list"], root), "v0.2.4")

    def commit_after_edit(self, root, message):
        with (root / "design/README.md").open("a") as file:
            file.write("\nA change for the release.\n")
        self.commit(root, message)

    def test_go_release_moves_changelog_and_lists_submodule_tags(self):
        root = self.generate()
        submodule = root / "adapter"
        submodule.mkdir()
        manifest = submodule / "go.mod"
        manifest.write_text("module github.com/bowerbird-si/laravel-go-demo/adapter\n\ngo 1.27\n")
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.2.4"], root)
        git(["tag", "adapter/v0.2.4"], root)
        self.commit_after_edit(root, "feat(api)!: use the new interface")
        self.commit_after_edit(root, "fix: validate input\n\nBREAKING CHANGE: the old input is rejected")
        before = manifest.read_bytes()
        with patch.object(ci, "required_bump", return_value="patch"), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release.main(root, apply=True, target=None), 0)
        self.assertIn("adapter/v0.3.0", out.getvalue())
        self.assertIn("gh workflow run release.yml --ref main -f version=0.3.0", out.getvalue())
        self.assertIn("migration note", out.getvalue())
        self.assertEqual(manifest.read_bytes(), before)
        changelog = (root / "CHANGELOG.md").read_text()
        self.assertIn("## [Unreleased]\n\n## [0.3.0]", changelog)
        self.assertIn("- The package scaffold.", changelog)
        self.assertIn("- **Breaking:** use the new interface", changelog)
        self.assertIn("### Fixed\n\n- **Breaking:** validate input", changelog)

    def test_rust_release_updates_workspace_and_local_requirements(self):
        root = self.generate("rust")
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.1.0"], root)
        manifest = root / "Cargo.toml"
        text = manifest.read_text().replace("[workspace.dependencies]", '''[workspace.dependencies]
demo = { package = "laravel-rust-demo", path = "crates/laravel-rust-demo" } # local crate
external = "1.2.3" # leave this requirement as written''')
        manifest.write_text(text)
        adapter = root / "crates" / "adapter"
        adapter.mkdir()
        child = adapter / "Cargo.toml"
        child.write_text('''[package]
name = "adapter"
version.workspace = true
description = """
An adapter for the package.
"""

[dependencies]
demo.workspace = true

[target.'cfg(unix)'.dev-dependencies."demo"]
package = "laravel-rust-demo"
path = "../laravel-rust-demo"
version = '0.1.0' # existing requirement
''')
        self.commit(root, "feat: add an adapter")
        with patch.object(ci, "required_bump", return_value="patch"):
            self.assertEqual(release.main(root, apply=True, target=None), 0)
        data = tomllib.loads(manifest.read_text())
        self.assertEqual(data["workspace"]["package"]["version"], "0.1.1")
        self.assertEqual(data["workspace"]["dependencies"]["demo"]["version"], "0.1.1")
        self.assertIn('external = "1.2.3" # leave this requirement as written', manifest.read_text())
        self.assertIn('version = "0.1.1" # existing requirement', child.read_text())
        self.assertIn("version.workspace = true", child.read_text())


    def test_path_only_dev_dependency_cycle_stays_unversioned(self):
        root = self.generate("rust")
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.1.0"], root)
        macros = root / "crates" / "macros"
        macros.mkdir()
        (macros / "Cargo.toml").write_text('''[package]
name = "demo-macros"
version.workspace = true
description = "Macros for the package."

[dev-dependencies]
laravel-rust-demo = { path = "../laravel-rust-demo" }
''')
        core = root / "crates" / "laravel-rust-demo" / "Cargo.toml"
        core.write_text(core.read_text().replace("[dependencies]", '[dependencies]\ndemo-macros = { path = "../macros" }', 1)
                        if "[dependencies]" in core.read_text()
                        else core.read_text() + '\n[dependencies]\ndemo-macros = { path = "../macros" }\n')
        self.commit(root, "feat: add macros")
        with patch.object(ci, "required_bump", return_value="patch"):
            self.assertEqual(release.main(root, apply=True, target=None), 0)
        macros_manifest = tomllib.loads((macros / "Cargo.toml").read_text())
        self.assertNotIn("version", macros_manifest["dev-dependencies"]["laravel-rust-demo"])
        core_manifest = tomllib.loads(core.read_text())
        self.assertEqual(core_manifest["dependencies"]["demo-macros"]["version"], "0.1.1")
        self.assertEqual(release._rust_files(root, "0.1.1"), {})


    def test_release_refreshes_other_lockfiles_that_pin_workspace_crates(self):
        root = self.generate("rust")
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.1.0"], root)
        fuzz = root / "fuzz"
        fuzz.mkdir()
        (fuzz / "Cargo.toml").write_text('''[package]
name = "demo-fuzz"
version = "0.0.0"
publish = false

[dependencies]
laravel-rust-demo = { path = "../crates/laravel-rust-demo" }

[workspace]
''')
        (fuzz / "Cargo.lock").write_text('''version = 4

[[package]]
name = "demo-fuzz"
version = "0.0.0"

[[package]]
name = "laravel-rust-demo"
version = "0.1.0"

[[package]]
name = "serde"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
''')
        self.commit(root, "test: add a fuzz workspace")
        calls = []
        real_run = release.run

        def record(cmd, cwd, *args, **kwargs):
            if cmd[:2] == ["cargo", "update"]:
                calls.append(cmd)
                return None
            return real_run(cmd, cwd, *args, **kwargs)

        with patch.object(ci, "required_bump", return_value="patch"), patch.object(release, "run", side_effect=record):
            self.assertEqual(release.main(root, apply=True, target=None), 0)
        self.assertIn(["cargo", "update", "--manifest-path", str(fuzz / "Cargo.toml"), "-p", "laravel-rust-demo"],
                      calls)
