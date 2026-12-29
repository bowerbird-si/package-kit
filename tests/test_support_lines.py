import contextlib
import io
import os
import subprocess
from unittest.mock import Mock, patch

from kit import ci, go_proxy, release, release_setup, release_workflow as workflow
from kit.util import KitError, git
from test_ci import GeneratedTestCase
from test_release_workflow import FakeGitHub


class SupportLineTests(GeneratedTestCase):
    def setUp(self):
        super().setUp()
        self.api = FakeGitHub()
        self.branch = "release/0.2"
        self.ref = "refs/heads/" + self.branch
        self.enterContext(patch.dict(os.environ, GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="workflow_dispatch",
                                     GITHUB_REF=self.ref, GITHUB_REF_PROTECTED="true", GITHUB_SHA=self.api.head,
                                     GITHUB_REPOSITORY=self.api.repo,
                                     GITHUB_WORKFLOW_REF=f"{self.api.repo}/.github/workflows/release.yml@{self.ref}"))

    def history(self, language):
        root = self.generate(language)
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.2.3"], root)
        (root / "CHANGELOG.md").write_text("New line")
        self.commit(root, "feat!: new line")
        git(["tag", "v0.3.0"], root)
        git(["checkout", "-qb", "fix/backport", "v0.2.3"], root)
        (root / "CHANGELOG.md").write_text("## [Unreleased]\n\n- Fix a bug.\n")
        self.commit(root, "fix: backport")
        return root

    def test_patch_compares_with_the_last_tag_on_each_line(self):
        for language in ("rust", "go"):
            root = self.history(language)
            report = subprocess.CompletedProcess([], 1, "# summary\nCannot suggest a release version.\n"
                "Can only suggest a release version when compared against the most recent version of this major: v0.3.0.\n", "")
            with patch.object(go_proxy, "base_refusal", return_value=None), \
                 patch.object(ci, "_go_tool", return_value=report) as go, \
                 patch.object(ci, "_rust_compare", return_value="patch") as rust:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(release.main(root, False, None, line="0.2"), 0)
                self.assertIn("--ref release/0.2 -f version=0.2.4", out.getvalue())
                workflow._check_bump(root, language, "0.2.4", [""], "fix")
                if language == "rust":
                    rust.assert_called_with(root, "0.2.3", ["--workspace", "--baseline-rev", "v0.2.3"])
                else:
                    go.assert_called_with(ci.GORELEASE, root, "-base=v0.2.3", capture=True)
                    report.stdout = "# diagnostics\n" + report.stdout
                    with self.assertRaisesRegex(KitError, "could not complete"):
                        workflow._check_bump(root, language, "0.2.4", [""], "fix")
                    with patch.object(go_proxy, "base_refusal", return_value="unavailable"):
                        with self.assertRaisesRegex(KitError, "requires the support line base"):
                            workflow._check_bump(root, language, "0.2.4", [""], "fix")

    def test_refuse_minor_other_line_skipped_patch_or_breaking_change(self):
        root = self.history("rust")
        for version in ("0.3.0", "0.1.1", "0.2.5"):
            with self.subTest(version=version), self.assertRaises(KitError):
                workflow._check_bump(root, "rust", version, [""], "fix")
        with patch.object(ci, "_rust_compare", return_value="minor"):
            with self.assertRaisesRegex(KitError, "below the required"):
                workflow._check_bump(root, "rust", "0.2.4", [""], "fix")
        for line in ("0.1", "0.3", "00.2"):
            with self.subTest(line=line), self.assertRaises(KitError):
                release.main(root, False, None, line=line)
        git(["tag", "v0.2.4", "v0.3.0"], root)
        with self.assertRaisesRegex(KitError, "last tag"):
            workflow._check_bump(root, "rust", "0.2.5", [""], "fix")

    def test_dispatch_requires_exact_protected_branch_and_current_head(self):
        workflow._dispatch(self.api.repo, self.api.head)
        for override in (dict(GITHUB_REF_PROTECTED="false"), dict(GITHUB_REF="refs/tags/release/0.2"),
                         dict(GITHUB_REF=self.ref + "/other"), dict(GITHUB_WORKFLOW_REF="other")):
            with patch.dict(os.environ, override), self.assertRaises(KitError):
                workflow._dispatch(self.api.repo, self.api.head)
        info = dict(name=self.branch, protected=True, commit=dict(sha=self.api.head))
        api = Mock(return_value=info)
        workflow._require_current_head(api, self.api.head)
        api.assert_called_with("branches/release%2F0.2")
        with self.assertRaisesRegex(KitError, "no longer points"):
            workflow._require_current_head(api, "b" * 40)
        info["protected"] = False
        with self.assertRaisesRegex(KitError, "must be protected"):
            workflow._require_current_head(api, self.api.head)

    def test_recovery_requires_the_original_run_on_this_branch(self):
        repo = {"full_name": self.api.repo}
        run = dict(id=1, event="workflow_dispatch", head_branch=self.branch, head_sha=self.api.head,
                   path=".github/workflows/release.yml", repository=repo, head_repository=repo, run_attempt=1)
        api = Mock(return_value=run)
        self.assertEqual(workflow._release_run(api, self.api.repo, "1", "recovery"), (self.api.head, "1"))
        with self.assertRaisesRegex(KitError, "dispatch on main"):
            workflow._release_run(api, self.api.repo, "1", "bootstrap")
        run["head_branch"] = "main"
        with self.assertRaisesRegex(KitError, "dispatch on release/0.2"):
            workflow._release_run(api, self.api.repo, "1", "recovery")

    def test_setup_requires_exact_policy_admin_writes_and_ci_without_bypass(self):
        policies = [{"name": "main", "type": "branch"}, {"name": self.branch, "type": "branch"}]
        admin = {"actor_type": "RepositoryRole", "actor_id": 5, "bypass_mode": "always"}
        settings = {"branches/release%2F0.2": dict(name=self.branch, protected=True),
                    "rulesets/1": dict(enforcement="active", bypass_actors=[]),
                    "rulesets/2": dict(enforcement="active", bypass_actors=[admin])}
        api = Mock(side_effect=settings.get)
        api.pages.return_value = [dict(rule, ruleset_id=1) for rule in release_setup.MAIN_RULESET["rules"]] + [
            dict(type=kind, ruleset_id=2) for kind in ("creation", "update")]
        self.assertTrue(release_setup._allowed_policies(api, policies))
        admin["actor_id"] = 4
        self.assertFalse(release_setup._allowed_policies(api, policies))
        policies[1]["name"] = "release/*"
        self.assertFalse(release_setup._allowed_policies(api, policies))

    def test_publication_keeps_latest_and_provenance_on_the_dispatched_line(self):
        draft = dict(id=1, draft=True, prerelease=False)
        api = Mock(return_value=draft, repo=self.api.repo)
        with patch.object(workflow, "_find_github_release", return_value=draft), \
             patch.object(workflow, "_release_assets", return_value=set()), \
             patch.object(workflow, "_require_current_head"), patch.object(workflow, "_require_tag"):
            workflow._github_release(api, "v0.2.4", "fix", [], self.api.head)
        api.assert_called_with("releases/1", method="PATCH",
                               body={"draft": False, "prerelease": False, "make_latest": "false"})
        with patch.object(workflow, "run", return_value=subprocess.CompletedProcess([], 0, "[]", "")) as run:
            workflow._verified_provenance(api, self.scratch, self.scratch, workflow.SLSA_PROVENANCE)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--source-ref") + 1], self.ref)
        self.assertEqual(command[command.index("--cert-identity") + 1],
                         f"https://github.com/{api.repo}/.github/workflows/release.yml@{self.ref}")
        dependency = {"uri": f"git+https://github.com/{api.repo}@{self.ref}", "digest": {"gitCommit": self.api.head}}
        statement = {"predicateType": workflow.SLSA_PROVENANCE,
                     "predicate": {"buildDefinition": {"resolvedDependencies": [dependency]}}}
        args = ({"verificationResult": {"statement": statement}}, self.scratch, "v0.2.4",
                {"repo": api.repo, "commit": self.api.head}, None)
        self.assertTrue(workflow._matches_release_provenance(*args))
        dependency["uri"] = dependency["uri"].replace("release/0.2", "main")
        self.assertFalse(workflow._matches_release_provenance(*args))
