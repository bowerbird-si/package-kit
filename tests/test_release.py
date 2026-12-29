import contextlib
import io
import os
import shutil
import subprocess
import tomllib
import unittest
from unittest.mock import patch

from kit import ci, go_proxy, installs, release
from kit.util import KitError, git
from test_ci import GeneratedTestCase


class ReleaseTests(GeneratedTestCase):
    def test_image_versions_in_nested_docs_after_first_release(self):
        root = self.generate()
        page = root / "docs/guides/image.md"
        page.parent.mkdir(parents=True)
        image = "ghcr.io/bowerbird-si/demo:"
        other = f"{image}latest {image}0.1.0-rc {image}0.1.0@sha256:abc ghcr.io/bowerbird-si/other:0.1.0"
        page.write_text(f"`{image}0.1.0`\ndocker run {image}0.1.0 migrate\n{other}")
        self.assertEqual(installs.release_updates(root, "rust", [], "demo", "0.2.0"), {})
        self.assertEqual(installs.release_updates(root, "rust", [], "demo", "0.2.0", image=True),
                         {page: f"`{image}0.2.0`\ndocker run {image}0.2.0 migrate\n{other}"})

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
        with patch.object(go_proxy, "base_refusal", return_value=None), \
             patch.object(ci, "required_bump", return_value="minor"):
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
        (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n \t\n")
        before = manifest.read_bytes()
        with patch.object(go_proxy, "base_refusal", return_value=None), \
             patch.object(ci, "required_bump", return_value="patch"), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release.main(root, apply=True, target=None), 0)
        self.assertIn("adapter/v0.3.0", out.getvalue())
        self.assertIn("gh workflow run release.yml --ref main -f version=0.3.0", out.getvalue())
        self.assertIn("migration note", out.getvalue())
        self.assertEqual(manifest.read_bytes(), before)
        changelog = (root / "CHANGELOG.md").read_text()
        self.assertIn("## [Unreleased]\n\n## [0.3.0]", changelog)
        self.assertIn("- **Breaking:** use the new interface", changelog)
        self.assertIn("### Fixed\n\n- **Breaking:** validate input", changelog)

    def test_release_moves_handwritten_unreleased_body_verbatim(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.2.4"], root)
        self.commit_after_edit(root, "fix: an internal change")
        changelog = root / "CHANGELOG.md"
        for heading, newline in ((b"## [Unreleased]", b"\n"), (b"## Unreleased", b"\r\n")):
            with self.subTest(heading=heading), patch.object(go_proxy, "base_refusal", return_value=None), \
                 patch.object(ci, "required_bump", return_value="patch"), contextlib.redirect_stdout(io.StringIO()) as out:
                header = newline.join((b"# Changelog", b"", heading, b""))
                body = newline.join((b"", b"### Fixed", b"", b"- A user-facing fix.  ", b"", b"### Added",
                                     b"", b"- A documented feature.", b" \t", b""))
                past = newline.join((b"## [0.2.4] - 2026-12-01", b"", b"Earlier notes.", b""))
                changelog.write_bytes(header + body + past)
                self.assertEqual(release.main(root, apply=True, target=None), 0)
                final = changelog.read_bytes()
                dated = header + newline + b"## [0.2.5] - "
                self.assertTrue(final.startswith(dated))
                self.assertEqual(final[len(dated) + len(b"YYYY-MM-DD") + len(newline):], body + past)
                self.assertIn("CHANGELOG: kept the hand-written Unreleased entries", out.getvalue())

    def test_go_draft_and_semver_comparison_share_the_fallback_base(self):
        root = self.generate()
        (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n")
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.2.3"], root)
        self.commit_after_edit(root, "feat: add a helper")
        git(["tag", "v0.2.4"], root)
        manifest = root / "go.mod"
        manifest.write_text(manifest.read_text() + "\nretract v0.2.4\n")
        self.commit(root, "chore: retract v0.2.4")
        report = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(go_proxy, "base_refusal", return_value=None) as lookup, \
             patch.object(ci, "_go_tool", return_value=report) as compare, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release.main(root, apply=False, target="0.2.5"), 0)
        self.assertIn("Release v0.2.5 (from v0.2.3)", out.getvalue())
        self.assertIn("- add a helper", out.getvalue())
        self.assertEqual(lookup.call_count, 1)
        compare.assert_called_once_with(ci.GORELEASE, root, "-base=v0.2.3", capture=True)

    def test_first_release_lists_features_and_breaking_fixes_but_not_ordinary_fixes(self):
        root = self.generate()
        (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n")
        self.commit(root, "chore: scaffold")
        self.commit_after_edit(root, "fix: correct input handling")
        self.commit_after_edit(root, "feat: add a helper")
        self.commit_after_edit(root, "fix!: reject ambiguous input")
        with patch.object(ci, "required_bump", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release.main(root, apply=False, target=None), 0)
        draft = out.getvalue()
        self.assertIn("### Added", draft)
        self.assertIn("- add a helper", draft)
        self.assertIn("### Changed\n\n- **Breaking:** reject ambiguous input", draft)
        self.assertNotIn("### Fixed", draft)
        self.assertNotIn("correct input handling", draft)

    def test_changelog_skip_trailer_omits_entries_without_hiding_version_signals(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        git(["tag", "v1.0.0"], root)
        self.commit_after_edit(root, "feat!: internal migration\n\nChangelog: skip\nRefs: #1")
        self.commit_after_edit(root, "fix: document the setting\n\nChangelog: skip\nis a trailer users can add.")
        for tag in (None, "v1.0.0"):
            with self.subTest(tag=tag):
                draft, breaking, feature = release._draft(root, tag)
                self.assertTrue(breaking)
                self.assertTrue(feature)
                self.assertNotIn("Added", draft)
                self.assertEqual(draft.get("Fixed"), ["- document the setting"] if tag else None)

    def test_first_release_replaces_only_the_scaffold_row(self):
        root = self.generate()
        policy = root / "SECURITY.md"
        scaffold = policy.read_text()
        unrelated = "\n## Examples\n\n| Label | Value |\n| --- | --- |\n| unreleased | — |\n"
        for dash in ("—", "–", "-"):
            with self.subTest(dash=dash):
                placeholder = f"  |  unreleased  |{dash} |  "
                before = scaffold.replace("| unreleased | — |", placeholder) + unrelated
                policy.write_bytes(before.replace("\n", "\r\n").encode())
                changelog = root / "CHANGELOG.md"
                original_changelog = changelog.read_bytes()
                with patch.object(ci, "required_bump", return_value=None):
                    self.assertEqual(release.main(root, apply=False, target="1.2.0"), 0)
                    self.assertEqual(policy.read_bytes(), before.replace("\n", "\r\n").encode())
                    self.assertEqual(release.main(root, apply=True, target="1.2.0"), 0)
                expected = before.replace(placeholder, "| 1.2.x | until the next minor release |")
                self.assertEqual(policy.read_bytes(), expected.replace("\n", "\r\n").encode())
                changelog.write_bytes(original_changelog)

    def test_patch_does_not_change_the_policy(self):
        root = self.generate()
        policy = root / "SECURITY.md"
        policy.write_text(policy.read_text().replace("| unreleased | — |", "| 0.1.x | Current release |"))
        before = policy.read_bytes()
        # A dated release already prepared in the changelog counts even without a tag.
        (root / "CHANGELOG.md").write_text("# Changelog\n\n## [0.1.0] - 2026-12-01\n")
        with patch.object(ci, "required_bump", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release.main(root, apply=True, target="0.1.1"), 0)
        self.assertEqual(policy.read_bytes(), before)
        self.assertNotIn("SECURITY.md", out.getvalue())

    def test_release_fills_an_empty_supported_versions_table(self):
        root = self.generate()
        policy = root / "SECURITY.md"
        header = b"| Version | Supported until |\r\n| --- | --- |"
        row = b"\r\n| 1.2.x | until the next minor release |"
        changelog = root / "CHANGELOG.md"
        original_changelog = changelog.read_bytes()
        for suffix in (b"\r\n\r\n## Reporting\r\n", b""):
            with self.subTest(suffix=suffix):
                policy.write_bytes(header + suffix)
                changelog.write_bytes(original_changelog)
                with patch.object(ci, "required_bump", return_value=None), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(release.main(root, apply=True, target="1.2.0"), 0)
                self.assertEqual(policy.read_bytes(), header + row + suffix)

    def test_new_release_line_inserts_row_and_prints_reminder(self):
        root = self.generate()
        policy = root / "SECURITY.md"
        old_rows = "| 0.2.x | until the next minor release |\n| 0.1.x | 2026-12-31 |"
        before = policy.read_text().replace("| unreleased | — |", old_rows)
        policy.write_text(before)
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.2.4"], root)
        with patch.object(go_proxy, "base_refusal", return_value=None), \
             patch.object(ci, "required_bump", return_value="patch"), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release.main(root, apply=True, target="0.3.0"), 0)
        updated_rows = "| 0.3.x | until the next minor release |\n" + old_rows
        self.assertEqual(policy.read_text(), before.replace(old_rows, updated_rows))
        self.assertIn("Set the support end date for 0.2.x", out.getvalue())

    def test_no_policy_is_not_created(self):
        root = self.generate()
        policy = root / "SECURITY.md"
        policy.unlink()
        with patch.object(ci, "required_bump", return_value=None):
            self.assertEqual(release.main(root, apply=True, target=None), 0)
        self.assertFalse(policy.exists())
        self.assertIn("## [0.1.0] - ", (root / "CHANGELOG.md").read_text())

    def test_symlinked_policy_is_rejected(self):
        root = self.generate()
        policy = root / "SECURITY.md"
        outside = self.scratch / "outside.md"
        policy.rename(outside)
        before = outside.read_bytes()
        policy.symlink_to(outside)
        with patch.object(ci, "required_bump", return_value=None):
            with self.assertRaisesRegex(KitError, r"SECURITY\.md .*symlink"):
                release.main(root, apply=True, target=None)
        self.assertTrue(policy.is_symlink())
        self.assertEqual(outside.read_bytes(), before)

    def test_failed_release_rolls_back_policy_and_other_files(self):
        root = self.generate("rust")
        lock = root / "Cargo.lock"
        lock.write_text("version = 4\n")
        paths = {root / name: (root / name).read_bytes()
                 for name in ("Cargo.toml", "Cargo.lock", "CHANGELOG.md", "SECURITY.md")}

        def fail_update(*_args):
            self.assertIn("| 0.2.x | until the next minor release |", (root / "SECURITY.md").read_text())
            self.assertIn('version = "0.2.0"', (root / "Cargo.toml").read_text())
            lock.write_text("partially updated")
            raise KitError("cargo update failed")

        with patch.object(ci, "required_bump", return_value=None), patch.object(release, "run", fail_update):
            with self.assertRaisesRegex(KitError, "cargo update failed"):
                release.main(root, apply=True, target="0.2.0")
        self.assertEqual({path: path.read_bytes() for path in paths}, paths)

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
        self.assertIn(["cargo", "update", "--manifest-path", str(fuzz / "Cargo.toml"), "-p", "laravel-rust-demo@0.1.0"],
                      calls)

    def oxblade_workspaces(self):
        root = self.scratch
        git(["init", "-q"], root)
        differential = root / "differential"
        for directory in (root, differential):
            (directory / "src").mkdir(parents=True)
            (directory / "src/lib.rs").touch()
        (root / "Cargo.toml").write_text('''[package]
name = "oxblade"
version = "0.3.4"
edition = "2021"
''')
        (differential / "Cargo.toml").write_text('''[package]
name = "differential"
version = "0.0.0"
edition = "2021"
publish = false

[dependencies]
published = { package = "oxblade", version = "=0.3.3" }
oxblade = { path = ".." }

[workspace]
''')
        return root, differential

    def test_release_targets_only_the_locked_path_version(self):
        root, differential = self.oxblade_workspaces()
        manifest = root / "Cargo.toml"
        lock = differential / "Cargo.lock"
        published = '''[[package]]
name = "oxblade"
version = "0.3.3"
source = "registry+https://github.com/rust-lang/crates.io-index"
'''
        path = '''[[package]]
name = "oxblade"
version = "0.3.4"
'''
        lock.write_text(f"version = 4\n\n{published}\n{path}")
        git(["add", "--", "differential/Cargo.lock"], root)
        updated = manifest.read_text().replace("0.3.4", "0.3.5")

        with patch.object(release, "run") as run:
            release._write_release(root, {manifest: updated}, root / "CHANGELOG.md", "Release notes")
        run.assert_called_once_with(["cargo", "update", "--manifest-path", str(differential / "Cargo.toml"),
                                     "-p", "oxblade@0.3.4"], root)
        self.assertIn(published, lock.read_text())

    def test_release_rejects_non_unique_path_specs_before_writing(self):
        root, differential = self.oxblade_workspaces()
        manifest = root / "Cargo.toml"
        before = manifest.read_text()
        lock = differential / "Cargo.lock"
        path = '[[package]]\nname = "oxblade"\nversion = "0.3.4"\n'
        for extra, error in (
            (path, r"multiple path entries for oxblade@0\.3\.4"),
            (path + 'source = "registry+https://github.com/rust-lang/crates.io-index"\n',
             r"cannot uniquely select path entry oxblade@0\.3\.4"),
        ):
            with self.subTest(extra=extra):
                lock.write_text(f"version = 4\n\n{path}\n{extra}")
                git(["add", "--", "differential/Cargo.lock"], root)
                with patch.object(release, "run") as run:
                    with self.assertRaisesRegex(KitError, f"differential/Cargo.lock: {error}"):
                        release._write_release(root, {manifest: before.replace("0.3.4", "0.3.5")},
                                               root / "CHANGELOG.md", "Release notes")
                run.assert_not_called()
                self.assertEqual(manifest.read_text(), before)
                self.assertFalse((root / "CHANGELOG.md").exists())

    @unittest.skipUnless(shutil.which("cargo"), "Cargo is needed for the offline lockfile update")
    def test_release_refreshes_real_lockfile_without_moving_published_copy(self):
        root, differential = self.oxblade_workspaces()
        manifest = root / "Cargo.toml"
        vendored = root / "vendor/oxblade"
        (vendored / "src").mkdir(parents=True)
        (vendored / "src/lib.rs").touch()
        (vendored / "Cargo.toml").write_text(manifest.read_text().replace("0.3.4", "0.3.3"))
        (vendored / ".cargo-checksum.json").write_text('{"files": {}, "package": null}')
        (root / ".cargo").mkdir()
        (root / ".cargo/config.toml").write_text('''[source.crates-io]
replace-with = "vendored"

[source.vendored]
directory = "vendor"
''')
        manifest_args = ["--manifest-path", str(differential / "Cargo.toml")]
        lock = differential / "Cargo.lock"

        def oxblade_entries():
            return {p.get("source"): p for p in tomllib.loads(lock.read_text())["package"] if p["name"] == "oxblade"}

        with patch.dict(os.environ, {"CARGO_NET_OFFLINE": "true", "CARGO_HOME": str(root / "cargo-home")}):
            release.run(["cargo", "generate-lockfile", *manifest_args], root)
            git(["add", "--", "differential/Cargo.lock"], root)
            before = oxblade_entries()
            source = "registry+https://github.com/rust-lang/crates.io-index"
            self.assertEqual(before[source]["version"], "0.3.3")
            self.assertEqual(before[None]["version"], "0.3.4")

            # Cargo looks up -p in the old lockfile even after the manifest bump.
            original = manifest.read_text()
            updated = original.replace("0.3.4", "0.3.5")
            manifest.write_text(updated)
            ambiguous = release.run(["cargo", "update", *manifest_args, "-p", "oxblade"], root,
                                    capture=True, check=False)
            self.assertNotEqual(ambiguous.returncode, 0)
            self.assertRegex(ambiguous.stderr, r"specification [`']oxblade[`'] is ambiguous")
            manifest.write_text(original)

            release._write_release(root, {manifest: updated}, root / "CHANGELOG.md", "Release notes")
            after = oxblade_entries()
            self.assertEqual(after[source], before[source])
            self.assertEqual(after[None]["version"], "0.3.5")
            release.run(["cargo", "metadata", "--locked", "--format-version", "1", *manifest_args], root,
                        capture=True)
