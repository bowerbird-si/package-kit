import base64
import contextlib
import io
import os
import json
from argparse import Namespace
from unittest.mock import patch

from kit import ci, config, new, oss_check, release_setup, release_workflow as workflow
from kit.util import KitError, git
from test_ci import GeneratedTestCase


class FakeGitHub:
    repo = "bowerbird-si/laravel-go-demo"

    def __init__(self):
        self.environment = None
        self.policies = []
        self.ruleset = None
        self.main_ruleset = None
        self.classic = None
        self.head = "a" * 40
        self.writes = []

    def __call__(self, path, *, method="GET", body=None):
        if method != "GET":
            self.writes.append((path, method, body))
        if path == "":
            return {"permissions": {"admin": True}}
        if path == "immutable-releases":
            return {"enabled": True}
        if path == "branches/main/protection":
            return self.classic
        if path == release_setup.ENVIRONMENT:
            if method == "PUT":
                self.environment = body
            return self.environment
        if path == release_setup.POLICIES and method == "POST":
            self.policies.append(body)
        if path == "rulesets" and method == "POST":
            if body["target"] == "tag":
                self.ruleset = body
            else:
                self.main_ruleset = body
        if path == "rulesets/8":
            return self.main_ruleset
        if path == "rulesets/7":
            return self.ruleset
        if path == "git/ref/heads/main":
            return {"object": {"sha": self.head}}

    def pages(self, path, key=None):
        if path == release_setup.POLICIES:
            return iter(self.policies)
        if path == "rulesets?includes_parents=true":
            return iter([dict(self.ruleset, id=7)] if self.ruleset else [])
        if path == "rules/branches/main":
            return iter([dict(rule, ruleset_id=8) for rule in (self.main_ruleset or {}).get("rules", [])])
        raise AssertionError(path)


class WorkflowTests(GeneratedTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(new, "latest_go_patch", return_value="go1.27.4"))

    def test_setup_read_only_and_apply(self):
        api = FakeGitHub()
        with patch.object(release_setup, "GitHub", return_value=api), \
             patch.object(release_setup, "crate_record", side_effect=[None, {}]), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release_setup.setup(self.scratch, api.repo, ["new", "existing"], False), 1)
        self.assertIn("Missing GitHub environment", out.getvalue())
        self.assertIn("publish-new", out.getvalue())
        self.assertIn("confirm the trusted publisher", out.getvalue())
        self.assertIn("gh api --method POST repos/bowerbird-si/laravel-go-demo/rulesets", out.getvalue())
        self.assertEqual(api.writes, [])
        with patch.object(release_setup, "GitHub", return_value=api):
            self.assertEqual(release_setup.setup(self.scratch, api.repo, [], True), 0)
            self.assertEqual(release_setup.setup(self.scratch, api.repo, [], True), 0)
        self.assertEqual(api.environment, {"deployment_branch_policy": release_setup.BRANCH_POLICY})
        self.assertEqual(api.policies, [{"name": "main", "type": "branch"}])
        self.assertEqual(len(api.writes), 4)
        self.assertEqual(api.main_ruleset, release_setup.MAIN_RULESET)
        self.assertEqual(api.ruleset["bypass_actors"], [])
        self.assertEqual({rule["type"] for rule in api.ruleset["rules"]}, {"update", "deletion"})
        self.assertIn("refs/tags/**/v*", api.ruleset["conditions"]["ref_name"]["include"])

    def test_environment_rejects_tag_and_wildcard_policy(self):
        api = FakeGitHub()
        api.environment = {"deployment_branch_policy": release_setup.BRANCH_POLICY}
        for policies in (
            [{"name": "main", "type": "tag"}],
            [{"name": "*", "type": "branch"}],
            [{"name": "main", "type": "branch"}, {"name": "develop", "type": "branch"}],
        ):
            api.policies = policies
            with self.subTest(policies=policies), self.assertRaisesRegex(KitError, "allow only main"):
                release_setup.require_environment(api)

    def test_changelog_requires_one_section_and_real_date(self):
        path = self.scratch / "CHANGELOG.md"
        path.write_text("# Changelog\n\n## [0.1.0] - 2026-12-04\n\n### Added\n\n- Release.\n\n## [0.0.1]\n")
        self.assertEqual(workflow.changelog_notes(self.scratch, "0.1.0"), "### Added\n\n- Release.")
        for text in ("## [0.1.0]\n", "## [0.1.0] - 2026-02-31\n",
                     "## [0.1.0] - 2026-12-04\n\n## [0.1.0] - 2026-12-04\n"):
            path.write_text(text)
            with self.subTest(text=text), self.assertRaises(KitError):
                workflow.changelog_notes(self.scratch, "0.1.0")
        with self.assertRaisesRegex(KitError, "X.Y.Z"):
            workflow.changelog_notes(self.scratch, "v0.1.0")

    def test_rust_version_and_existing_manifest_spelling(self):
        root = self.generate("rust")
        names, excluded = workflow.crates(root, "0.1.0")
        self.assertEqual((names, excluded), (["laravel-rust-demo"], []))
        manifest = root / "Cargo.toml"
        manifest.write_text(manifest.read_text().replace('version = "0.1.0"', "version = '0.1.0'"))
        self.assertEqual(workflow.crates(root, "0.1.0")[0], names)
        with self.assertRaisesRegex(KitError, "manifest versions"):
            workflow.crates(root, "0.2.0")

    def test_required_bump_uses_prior_version_on_retry(self):
        root = self.generate()
        self.commit(root, "feat: add the package")
        git(["tag", "v0.2.4"], root)
        notes = root / "CHANGELOG.md"
        notes.write_text("## [0.2.5] - 2026-12-04\n\n- **Breaking:** change the default.\n")
        self.commit(root, "chore(release): v0.2.5")
        git(["tag", "v0.2.5"], root)
        with patch.object(ci, "required_bump", return_value="patch") as bump:
            with self.assertRaisesRegex(KitError, "below the required 0.3.0"):
                workflow._check_bump(root, "go", "0.2.5", [""], workflow.changelog_notes(root, "0.2.5"))
        bump.assert_called_once_with(root, exclude_version="0.2.5")

    def test_go_tags_and_major_version_directories(self):
        root = self.generate()
        submodule = root / "adapter" / "nested"
        submodule.mkdir(parents=True)
        base = "github.com/bowerbird-si/laravel-go-demo"
        (submodule / "go.mod").write_text(f"module {base}/adapter/nested\n")
        self.assertEqual(set(workflow.go_tags(root, "0.2.0")), {"v0.2.0", "adapter/nested/v0.2.0"})
        with self.assertRaisesRegex(KitError, "module path does not match v2"):
            workflow.go_tags(root, "2.0.0")
        (root / "go.mod").write_text(f"module {base}/v2\n")
        major = submodule / "v2"
        major.mkdir()
        (submodule / "go.mod").unlink()
        (major / "go.mod").write_text(f"module {base}/adapter/nested/v2\n")
        self.assertEqual(workflow.go_tags(root, "2.0.0")["adapter/nested/v2.0.0"],
                         (f"{base}/adapter/nested/v2", major))

    def test_publish_requires_dispatch_main_head_and_latest_commit(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        head = git(["rev-parse", "HEAD"], root)
        api = FakeGitHub()
        api.head = head
        api.environment = {"deployment_branch_policy": release_setup.BRANCH_POLICY}
        api.policies = [{"name": "main", "type": "branch"}]
        env = {
            "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": head, "GITHUB_REPOSITORY": api.repo,
            "GITHUB_WORKFLOW_REF": f"{api.repo}/.github/workflows/release.yml@refs/heads/main",
        }
        cfg = config.load(root)
        with patch.dict(os.environ, env), patch.object(workflow, "kit_commit", return_value=cfg.kit_commit), \
             patch.object(release_setup, "GitHub", return_value=api):
            self.assertEqual(workflow._candidate(root, head, publish=True)[1], head)
            with self.assertRaisesRegex(KitError, "HEAD differs"):
                workflow._candidate(root, "b" * 40, publish=True)
            with patch.dict(os.environ, GITHUB_REF="refs/heads/feature"):
                with self.assertRaisesRegex(KitError, "workflow_dispatch run on main"):
                    workflow._candidate(root, head, publish=True)
            with patch.dict(os.environ, GITHUB_EVENT_NAME="pull_request"):
                with self.assertRaisesRegex(KitError, "workflow_dispatch run on main"):
                    workflow._candidate(root, head, publish=True)
            api.head = "b" * 40
            with self.assertRaisesRegex(KitError, "main no longer points"):
                workflow._candidate(root, head, publish=True)

    def test_main_protection_reports_classic_reviews_and_bypass(self):
        api = FakeGitHub()
        api.classic = {
            "enforce_admins": {"enabled": True},
            "allow_force_pushes": {"enabled": False}, "allow_deletions": {"enabled": False},
            "required_pull_request_reviews": {"required_approving_review_count": 1,
                                              "require_last_push_approval": True},
        }
        self.assertTrue(release_setup.report_main(api, apply=False))
        api.classic["required_pull_request_reviews"]["require_last_push_approval"] = False
        self.assertFalse(release_setup.report_main(api, apply=True))
        api.classic["required_pull_request_reviews"]["dismiss_stale_reviews"] = True
        api.classic["enforce_admins"]["enabled"] = False
        self.assertFalse(release_setup.report_main(api, apply=True))
        self.assertEqual(api.writes, [])

    def test_main_protection_refuses_any_ruleset_bypass(self):
        api = FakeGitHub()
        api.main_ruleset = dict(release_setup.MAIN_RULESET, bypass_actors=[
            {"actor_type": "Team", "actor_id": 42, "bypass_mode": "always"}])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertFalse(release_setup.report_main(api, apply=True))
        self.assertIn("Team (ID 42, always)", out.getvalue())
        self.assertEqual(api.writes, [])

    def test_release_relists_draft_assets_and_refuses_an_unexpected_asset(self):
        asset = self.scratch / "source.tar.gz"
        asset.write_bytes(b"source")
        expected = {"name": asset.name, "digest": f"sha256:{workflow._sha(asset)}", "state": "uploaded"}
        draft = {"id": 7, "tag_name": "v0.1.0", "body": "notes", "draft": True}
        api = FakeGitHub()
        api.root = self.scratch
        for lists in (([], [expected]), ([], [expected, {"name": "unexpected"}])):
            assets = iter(lists)
            with patch.object(api, "pages", side_effect=lambda path: iter([draft]) if path == "releases"
                              else iter(next(assets))), patch.object(workflow, "run") as upload, \
                 patch.object(workflow, "_tag_object", return_value="b" * 40):
                if len(lists[1]) == 1:
                    workflow._github_release(api, "v0.1.0", "notes", [asset], api.head)
                    self.assertEqual(api.writes.pop(), ("releases/7", "PATCH", {"draft": False}))
                else:
                    with self.assertRaisesRegex(KitError, "unexpected asset"):
                        workflow._github_release(api, "v0.1.0", "notes", [asset], api.head)
                upload.assert_called_once()
                self.assertEqual(api.writes, [])

    def test_bootstrap_run_binds_repo_workflow_and_manifest_digest(self):
        api = FakeGitHub()
        identifier = "123"
        digest = "d" * 64
        path = oss_check.RELEASE_WORKFLOW
        run = {"id": int(identifier), "event": "workflow_dispatch", "head_branch": "main",
               "path": path, "head_sha": api.head, "repository": {"full_name": api.repo},
               "head_repository": {"full_name": api.repo}}
        template = oss_check.rendered_release("rust", workflow.kit_commit(), workflow.kit_version())
        responses = {f"actions/runs/{identifier}": run, f"contents/{path}?ref={api.head}":
                     {"content": base64.b64encode(template.encode()).decode()}}
        artifact = {"name": f"release-1-{digest}", "expired": False}
        with patch.object(FakeGitHub, "__call__", side_effect=responses.get), \
             patch.object(api, "pages", return_value=iter([artifact])):
            self.assertEqual(workflow._bootstrap_run(api, api.repo, identifier),
                             (api.head, artifact["name"], digest))
            run["head_repository"] = {"full_name": "test/fork"}
            with self.assertRaisesRegex(KitError, "dispatch on main of this repository"):
                workflow._bootstrap_run(api, api.repo, identifier)

    def test_bootstrap_checks_tag_and_manifest_before_opening_token(self):
        root = self.generate("rust")
        api = FakeGitHub()
        args = Namespace(run_id="123", artifacts=self.scratch, target="0.1.0", token_file=self.scratch / "secret")
        manifest = self.scratch / workflow.MANIFEST
        manifest.write_text(json.dumps({}))
        with patch.object(release_setup, "GitHub", return_value=api), \
             patch.object(workflow, "_bootstrap_run", return_value=(api.head, "artifact", "d" * 64)), \
             patch.object(workflow, "_read_token") as token:
            with self.assertRaisesRegex(KitError, "missing verified annotated tag"):
                workflow.bootstrap(root, args)
            with patch.object(workflow, "_tag_object", return_value="b" * 40):
                with self.assertRaisesRegex(KitError, "manifest differs from verification"):
                    workflow.bootstrap(root, args)
            token.assert_not_called()

    def test_bootstrap_token_file_mode(self):
        token = self.scratch / "token"
        token.write_text("test-token\n")
        token.chmod(0o644)
        with self.assertRaisesRegex(KitError, "mode-0600"):
            workflow._read_token(token)
        token.chmod(0o600)
        self.assertEqual(workflow._read_token(token), "test-token")

    def test_rendered_release_workflows_and_policy_checks(self):
        for language in ("rust", "go"):
            root = self.generate(language)
            cfg = config.load(root)
            path = root / oss_check.RELEASE_WORKFLOW
            original = path.read_text()
            self.assertIn(f"KIT_SHA: {cfg.kit_commit} # kit-v{cfg.kit_version}", original)
            self.assertIn("ref: ${{ needs.verify.outputs.commit }}", original)
            self.assertIn("group: release", original)
            self.assertIn("attest-build-provenance@", original)
            self.assertEqual("crates-io-auth-action@" in original, language == "rust")
            report = oss_check.Report()
            oss_check.check_workflows(root, cfg, report)
            self.assertEqual(report.errors, [])
            for replacement, finding in (
                (original.replace("  workflow_dispatch:", "  schedule:\n  workflow_dispatch:"), "differs from the pinned kit"),
                (original.replace("    environment: release", "    environment: staging"), "differs from the pinned kit"),
                (original.replace(cfg.kit_commit, "1" * 40), "differs from the pinned kit"),
            ):
                path.write_text(replacement)
                report = oss_check.Report()
                oss_check.check_workflows(root, cfg, report)
                self.assertTrue(any(finding in error.message for error in report.errors), report.errors)
