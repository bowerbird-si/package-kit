"""The crate selected in a release must stay fixed from preparation to publication."""

import contextlib
import io
import os
import tomllib
from argparse import Namespace
from unittest.mock import patch

from kit import ci, config, docs_validator, readme, release, release_target, release_workflow as workflow
from kit.util import KitError, git
from helpers import PackageTestCase, commit, put, replace

FIRST = "laravel-rust-demo"
SECOND = "demo-icons"
TAG = FIRST + "/v0.1.0"


class IndependentRelease(PackageTestCase):
    def setUp(self):
        super().setUp()
        self.root, _ = self.package("rust", "original")
        replace(self.root, "kit.toml", 'kind = "original"',
                'kind = "original"\nindependent_crates = true')
        self.first = self.root / "crates" / FIRST
        self.second = self.root / "crates" / SECOND
        replace(self.first, "Cargo.toml", "version.workspace = true", 'version = "0.1.0"')
        put(self.second, "Cargo.toml",
            f'[package]\nname = "{SECOND}"\nversion = "0.3.2"\nrust-version.workspace = true\n')
        put(self.second, "src/lib.rs", "")
        for directory in (self.first, self.second):
            put(directory, "CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n")

    def test_selection_is_required_and_only_the_selected_crate_is_packaged(self):
        with self.assertRaisesRegex(KitError, "requires --crate"):
            workflow.crates(self.root, "0.1.0")
        with self.assertRaisesRegex(KitError, "not a unique publishable workspace member"):
            workflow.crates(self.root, "0.1.0", "does-not-exist")
        self.assertEqual(workflow.crates(self.root, "0.1.0", FIRST), ([FIRST], [SECOND]))
        self.assertEqual(workflow.crates(self.root, "0.3.2", SECOND), ([SECOND], [FIRST]))
        self.assertEqual(workflow.crates(self.root)[0], [SECOND, FIRST])  # setup protects both
        self.assertEqual(release_target.tag("0.1.0", FIRST), TAG)
        with self.assertRaisesRegex(KitError, "valid Cargo package name"):
            release_target.tag("0.1.0", "../not-a-crate")

    def test_independent_release_does_not_change_other_versions_or_changelogs(self):
        second_before = (self.second / "Cargo.toml").read_bytes()
        crate_policy = put(self.first, "SECURITY.md", "Crate-local notes.\n")
        root_before = (self.root / "Cargo.toml").read_bytes()
        with patch.object(ci, "required_bump", return_value=None), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(release.main(self.root, True, "0.1.1", FIRST), 0)
        self.assertIn('version = "0.1.1"', (self.first / "Cargo.toml").read_text())
        self.assertIn("## [0.1.1]", (self.first / "CHANGELOG.md").read_text())
        self.assertNotIn("## [0.1.1]", (self.second / "CHANGELOG.md").read_text())
        self.assertNotIn("## [0.1.1]", (self.root / "CHANGELOG.md").read_text())
        self.assertEqual((self.second / "Cargo.toml").read_bytes(), second_before)
        self.assertEqual((self.root / "Cargo.toml").read_bytes(), root_before)
        self.assertIn("| 0.1.x | until the next minor release |", (self.root / "SECURITY.md").read_text())
        self.assertEqual(crate_policy.read_text(), "Crate-local notes.\n")

        policy = self.root / "SECURITY.md"
        policy_before = policy.read_bytes()
        with patch.object(ci, "required_bump", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release.main(self.root, True, "0.4.0", SECOND), 0)
        self.assertIn("## [0.4.0]", (self.second / "CHANGELOG.md").read_text())
        self.assertEqual(policy.read_bytes(), policy_before)
        self.assertIn(
            f"SECURITY.md lists supported lines for the package; update it by hand if {SECOND} 0.4.x changes support.",
            out.getvalue().splitlines(),
        )

    def test_siblings_tag_does_not_make_a_crates_first_release_include_fixes(self):
        commit(self.root)
        git(["tag", TAG], self.root)
        (self.second / "src/lib.rs").write_text("// A fix before the first release.\n")
        commit(self.root, "fix: correct the icon names")
        (self.second / "src/lib.rs").write_text("// A feature for the first release.\n")
        commit(self.root, "feat: add new icons")
        with patch.object(ci, "required_bump", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release.main(self.root, False, None, SECOND), 0)
        self.assertIn("### Added\n\n- add new icons", out.getvalue())
        self.assertNotIn("correct the icon names", out.getvalue())

    def test_inherited_member_version_is_refused(self):
        replace(self.first, "Cargo.toml", 'version = "0.1.0"', "version.workspace = true")
        with self.assertRaisesRegex(KitError, "explicit independent version"):
            workflow.crates(self.root, "0.1.0", FIRST)

    def test_selected_baseline_is_not_siblings_version(self):
        with patch.object(ci, "latest_tag", return_value=FIRST + "/v0.1.0") as tag, \
             patch.object(ci, "_rust_compare", return_value="patch") as compare:
            self.assertEqual(ci.required_bump(self.root, crate_name=FIRST), "patch")
        tag.assert_called_once_with(self.root, FIRST + "/", exclude_version=None)
        compare.assert_called_once_with(self.root, "0.1.0", ["-p", FIRST, "--baseline-rev", TAG])

    def test_docs_entry_carries_the_declared_artifact_licence(self):
        manifest = self.second / "Cargo.toml"
        with manifest.open("a") as out:
            out.write('license = "MIT AND ISC"\n[package.metadata.kit-icon-data]\nlicenses = ["ISC"]\n')
        pkg = tomllib.loads(docs_validator.entry(self.root, config.load(self.root)))["package"][0]
        self.assertEqual(pkg["license"], "MIT")
        self.assertEqual(pkg["artifact_licenses"], {SECOND: "MIT AND ISC"})

    def test_registry_gate_uses_each_members_own_tag(self):
        replace(self.second, "Cargo.toml", 'version = "0.3.2"', 'version = "0.1.0"')
        for directory in (self.first, self.second):
            put(directory, "CHANGELOG.md", "## [0.1.0] - 2026-12-05\n")
        commit(self.root)
        git(["tag", TAG], self.root)
        self.assertEqual(docs_validator.released_crates(self.root), [FIRST])
        git(["tag", f"{SECOND}/v0.1.0"], self.root)
        self.assertEqual(set(docs_validator.released_crates(self.root)), {FIRST, SECOND})

    def test_historical_changelog_uses_tagged_mode_and_member_path(self):
        put(self.root, f"fixtures/example/crates/{FIRST}/Cargo.toml",
            f'[package]\nname = "{FIRST}"\nversion = "0.1.0"\n')
        commit(self.root)
        head = git(["rev-parse", "HEAD"], self.root)
        self.assertEqual(release_target.historical_changelog(self.root, head, FIRST),
                         f"crates/{FIRST}/CHANGELOG.md")
        self.first.rename(self.first.with_name("moved-member"))
        commit(self.root)
        self.assertEqual(release_target.historical_changelog(self.root, head, FIRST),
                         f"crates/{FIRST}/CHANGELOG.md")
        replace(self.root, "kit.toml", "independent_crates = true", "")
        commit(self.root)
        legacy = git(["rev-parse", "HEAD"], self.root)
        replace(self.root, "kit.toml", 'kind = "original"',
                'kind = "original"\nindependent_crates = true')
        commit(self.root)
        self.assertEqual(release_target.historical_changelog(self.root, legacy, None), "CHANGELOG.md")

    def test_historical_lookup_accepts_explicit_hidden_workspace_member(self):
        target = self.root / ".selected"
        self.first.rename(target)
        replace(self.root, "Cargo.toml", 'members = ["crates/*"]', 'members = ["crates/*", ".selected"]')
        commit(self.root)
        head = git(["rev-parse", "HEAD"], self.root)
        self.assertEqual(workflow.crates(self.root, "0.1.0", FIRST)[0], [FIRST])
        self.assertEqual(release_target.historical_changelog(self.root, head, FIRST), ".selected/CHANGELOG.md")

    def test_badges_point_to_the_dated_member(self):
        put(self.second, "CHANGELOG.md", "## [0.3.2] - 2026-12-05\n")
        urls = [link for kind, _, _, link in readme.badge_list(self.root, config.load(self.root))
                if kind in {"registry", "docs"}]
        self.assertEqual(urls, [f"https://crates.io/crates/{SECOND}", f"https://docs.rs/{SECOND}"])

    def test_crate_name_check_matches_the_uploader(self):
        self.assertEqual(release_target.tag("0.1.0", "demo_icons"), "demo_icons/v0.1.0")
        self.assertEqual(release_target.tag("0.1.0", "a"), "a/v0.1.0")

    def test_tag_claim_refuses_a_receipt_for_a_different_crate(self):
        put(self.first, "CHANGELOG.md", "## [0.1.0] - 2026-12-05\n")
        repo, head = "bowerbird-si/laravel-rust-demo", "a" * 40
        digest = "b" * 64
        args = Namespace(stage="tag", crate_name=FIRST, target="0.1.0", commit=head)
        receipt = workflow._receipt(repo, head, "0.1.0", "11", "1", "12", digest, crates=[SECOND])
        env = dict(GITHUB_RUN_ID="11", GITHUB_RUN_ATTEMPT="1", VERIFY_ATTEMPT="1",
                   VERIFIED_ARTIFACT="12", VERIFIED_DIGEST=digest, RECEIPT_ARTIFACT="13", RECEIPT_DIGEST=digest)
        with patch.dict(os.environ, env), \
             patch.object(workflow, "_candidate", return_value=(config.load(self.root), head, repo)), \
             patch.object(workflow.release_setup, "GitHub"), \
             patch.object(workflow, "_download_receipt", return_value=receipt), \
             patch.object(workflow, "_tag") as create_tag:
            with self.assertRaisesRegex(KitError, "different crate"):
                workflow.package_stage(self.root, args)
        create_tag.assert_not_called()
