import unittest
import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import zipfile
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from kit import ci, cli, config, go_proxy, new, oss_check, release_setup, util, release_workflow as workflow
from kit.util import KitError, git
from test_ci import GeneratedTestCase
from test_crate_upload import fake_registry, make_archive


def failed_tag_steps():
    return [
        dict(name="Prepare the tag receipt", status="completed", conclusion="success"),
        dict(name="Upload the tag receipt", status="completed", conclusion="success"),
        dict(name="Claim and verify the release tags", status="completed", conclusion="failure"),
    ]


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
        self.allowed = {"github_owned_allowed": True, "patterns_allowed": ["Swatinem/rust-cache@*",
                        "rust-lang/crates-io-auth-action@" + "6" * 40]}

    def __call__(self, path, *, method="GET", body=None):
        if method != "GET":
            self.writes.append((path, method, body))
        if path == "":
            return {"permissions": {"admin": True}}
        if path == "immutable-releases":
            return {"enabled": True}
        if path == "actions/permissions":
            return {"enabled": True, "allowed_actions": "selected"}
        if path == "actions/permissions/selected-actions":
            return self.allowed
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
        self.assertIn(release_setup.BOOTSTRAP_COMMAND, out.getvalue())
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

    def image_setup(self, *replies):
        api = FakeGitHub()
        api.repo = "bowerbird-si/sample-app"
        responses = iter(replies)
        requests = []

        def open_registry(request, *, timeout):
            self.assertEqual(timeout, 30)
            self.assertEqual(request.get_method(), "GET")
            requests.append(request)
            reply = next(responses)
            if isinstance(reply, Exception):
                raise reply
            stream = io.BytesIO(json.dumps(reply).encode())
            stream.length = None
            return stream

        with patch.object(release_setup, "GitHub", return_value=api), \
             patch.dict(os.environ, {"GH_TOKEN": "unused-gh-token", "GITHUB_TOKEN": "unused-github-token"}), \
             patch.object(release_setup.urllib.request, "build_opener") as opener, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            opener.return_value.open.side_effect = open_registry
            self.assertEqual(release_setup.setup(self.scratch, api.repo, [], True), 0)
            api.writes.clear()
            code = release_setup.setup(self.scratch, api.repo, [], False, image=True)
            self.assertEqual(api.writes, [])
        self.assertEqual(len(requests), len(replies))
        return code, out.getvalue(), requests

    def test_setup_lists_public_image_tags_anonymously(self):
        code, output, requests = self.image_setup({"token": "anonymous-pull-token"}, {"tags": ["v0.1.0"]})
        token, listing = requests
        url = urlsplit(token.full_url)
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "ghcr.io", "/token"))
        self.assertEqual(parse_qs(url.query), {"scope": ["repository:bowerbird-si/sample-app:pull"],
                                              "service": ["ghcr.io"]})
        self.assertIsNone(token.get_header("Authorization"))
        self.assertEqual(listing.full_url, "https://ghcr.io/v2/bowerbird-si/sample-app/tags/list")
        self.assertEqual(listing.get_header("Authorization"), "Bearer anonymous-pull-token")
        self.assertNotIn("Authorization", listing.headers)  # Not forwarded on redirect.
        self.assertEqual(code, 0)
        self.assertIn("ghcr.io/bowerbird-si/sample-app: public (tags listed)", output)
        self.assertNotIn("anonymous-pull-token", output)

    def test_setup_flags_private_or_missing_image_only_after_release(self):
        for released in (False, True):
            changelog = "## [Unreleased]\n"
            if released:
                changelog += "\n## [0.1.0] - 2026-12-06\n"
            (self.scratch / "CHANGELOG.md").write_text(changelog)
            for status in (401, 403, 404):
                for replies in ((), ({"token": "anonymous-pull-token"},)):
                    with self.subTest(released=released, status=status, at_listing=bool(replies)):
                        error = urllib.error.HTTPError("https://ghcr.io", status, "", {}, None)
                        code, output, _ = self.image_setup(*replies, error)
                        self.assertEqual(code, int(released))
                        self.assertEqual("Release setup incomplete." in output, released)
                        self.assertIn("not public yet or not pushed yet", output)
                        self.assertIn("After the first release, an organisation owner sets "
                                      "ghcr.io/bowerbird-si/sample-app to public and links it "
                                      "to the repository in the package settings.", output)

    def test_setup_reports_unavailable_image_probe_without_failing(self):
        (self.scratch / "CHANGELOG.md").write_text("## [0.1.0] - 2026-12-06\n")
        for replies in (
            (urllib.error.URLError("offline"),),
            ({"token": "anonymous-pull-token"}, TimeoutError()),
            (urllib.error.HTTPError("https://ghcr.io", 503, "", {}, None),),
            ({},),
            ({"token": "anonymous-pull-token"}, {"unexpected": True}),
        ):
            with self.subTest(replies=replies):
                code, output, _ = self.image_setup(*replies)
                self.assertEqual(code, 0)
                self.assertIn("visibility check unavailable", output)
                self.assertNotIn("not public yet", output)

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

    def test_required_bump_uses_prior_fetchable_version_on_retry(self):
        root = self.generate()
        self.commit(root, "feat: add the package")
        git(["tag", "v0.2.3"], root)
        notes = root / "CHANGELOG.md"
        notes.write_text("## [0.2.4] - 2026-12-03\n\n- **Breaking:** change the default.\n")
        self.commit(root, "fix!: change the default")
        git(["tag", "v0.2.4"], root)
        notes.write_text("## [0.2.5] - 2026-12-04\n\n- Improve the documentation.\n")
        manifest = root / "go.mod"
        manifest.write_text(manifest.read_text() + "\nretract v0.2.4\n")
        self.commit(root, "chore(release): v0.2.5")
        git(["tag", "v0.2.5"], root)
        report = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(go_proxy, "base_refusal", return_value=None) as lookup, \
             patch.object(ci, "_go_tool", return_value=report) as compare:
            with self.assertRaisesRegex(KitError, "below the required 0.3.0"):
                workflow._check_bump(root, "go", "0.2.5", [""], workflow.changelog_notes(root, "0.2.5"))
        self.assertEqual(lookup.call_count, 1)
        compare.assert_called_once_with(ci.GORELEASE, root, "-base=v0.2.3", capture=True)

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
        api.head = head  # no environment configured: runs must not depend on reading it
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

    def test_verify_reads_no_environment(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        head = git(["rev-parse", "HEAD"], root)
        repo = "bowerbird-si/" + config.load(root).name
        env = {
            "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": head, "GITHUB_REPOSITORY": repo,
            "GITHUB_WORKFLOW_REF": f"{repo}/.github/workflows/release.yml@refs/heads/main",
        }
        cfg = config.load(root)
        with patch.dict(os.environ, env), patch.object(workflow, "kit_commit", return_value=cfg.kit_commit), \
             patch.object(release_setup, "GitHub") as github:
            self.assertEqual(workflow._candidate(root)[1], head)
        github.assert_not_called()

    def test_main_protection_reports_classic_reviews_and_bypass(self):
        api = FakeGitHub()
        api.classic = {
            "enforce_admins": {"enabled": True},
            "allow_force_pushes": {"enabled": False}, "allow_deletions": {"enabled": False},
            "required_pull_request_reviews": {"required_approving_review_count": 1,
                                              "require_last_push_approval": True},
        }
        self.assertFalse(release_setup.report_main(api, apply=False))
        for app_id in (None, 42, release_setup.GITHUB_ACTIONS_APP):
            api.classic["required_status_checks"] = {
                "contexts": [release_setup.CI_CHECK],
                "checks": [{"context": release_setup.CI_CHECK, "app_id": app_id}],
            }
            self.assertEqual(release_setup.report_main(api, apply=False), app_id == release_setup.GITHUB_ACTIONS_APP)
        api.classic["required_pull_request_reviews"]["require_last_push_approval"] = False
        self.assertFalse(release_setup.report_main(api, apply=True))
        api.classic["required_pull_request_reviews"]["dismiss_stale_reviews"] = True
        api.classic["enforce_admins"]["enabled"] = False
        self.assertFalse(release_setup.report_main(api, apply=True))
        self.assertEqual(api.writes, [])

    def test_review_ruleset_still_requires_actions_ci(self):
        api = FakeGitHub()
        review = {"type": "pull_request", "parameters": {
            "required_approving_review_count": 1, "dismiss_stale_reviews_on_push": True,
        }}
        rules = release_setup.MAIN_RULESET["rules"]
        api.main_ruleset = dict(release_setup.MAIN_RULESET, rules=[*rules[:-1], review])
        self.assertFalse(release_setup.report_main(api, apply=False))
        api.main_ruleset["rules"].append(rules[-1])
        self.assertTrue(release_setup.report_main(api, apply=False))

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
        draft = {"id": 7, "tag_name": "v0.1.0", "body": "notes", "draft": True, "prerelease": False}
        api = FakeGitHub()
        for final_assets, changes, error in (
            ([expected], {}, None),
            ([expected, {"name": "unexpected"}], {}, "unexpected asset"),
            ([], {}, "missing expected assets"),
            ([expected], {"body": "rewritten notes"}, "different notes"),
            ([expected], {"tag_name": "v0.2.0"}, "different tag"),
            ([expected], {"draft": False}, "no longer the expected draft"),
            ([expected], {"prerelease": True}, "no longer a stable draft"),
        ):
            with self.subTest(changes=changes, error=error):
                fresh = draft.copy()

                def request(path, *, method="GET", body=None):
                    self.assertEqual(path, "releases/7")
                    if method == "PATCH":
                        api.writes.append(body)
                    return fresh

                def upload(release_id, path):
                    self.assertEqual((release_id, path), (7, asset))
                    fresh.update(changes)

                with patch.object(FakeGitHub, "__call__", side_effect=request), \
                     patch.object(api, "pages", side_effect=[iter([draft]), iter([]), iter(final_assets)]), \
                     patch.object(api, "upload_release_asset", create=True, side_effect=upload) as upload_asset, \
                     patch.object(workflow, "_require_current_head"), \
                     patch.object(workflow, "_tag_object", return_value="b" * 40):
                    if error:
                        with self.assertRaisesRegex(KitError, error):
                            workflow._github_release(api, "v0.1.0", "notes", [asset], api.head)
                        self.assertEqual(api.writes, [])
                    else:
                        workflow._github_release(api, "v0.1.0", "notes", [asset], api.head)
                        self.assertEqual(api.writes.pop(), {"draft": False, "prerelease": False})
                    upload_asset.assert_called_once_with(7, asset)

    def _rust_bundle(self, repo, head, name="sample-core"):
        directory = self.scratch / "bundle"
        directory.mkdir()
        archive = make_archive(directory, name)
        manifest = directory / workflow.MANIFEST
        manifest.write_text(json.dumps({
            "repo": repo, "commit": head, "version": "0.1.0", "run_id": "123", "run_attempt": "2",
            "crates": {archive.name: archive.checksum},
        }))
        return directory, archive, workflow._sha(manifest)

    def test_bootstrap_requires_exact_successful_run_attempt_and_receipt(self):
        root = self.generate("rust")
        api = FakeGitHub()
        api.repo = f"bowerbird-si/{config.load(root).name}"
        directory, archive, digest = self._rust_bundle(api.repo, api.head)
        args = Namespace(run_id="123", artifacts=directory, target="0.1.0", token_file=self.scratch / "secret")
        path = oss_check.RELEASE_WORKFLOW
        run = {"id": 123, "run_attempt": 2, "event": "workflow_dispatch", "head_branch": "main",
               "path": path, "head_sha": api.head, "repository": {"full_name": api.repo},
               "head_repository": {"full_name": api.repo}}
        pin = config.load(root).kit_commit
        template = oss_check.rendered_release("rust", pin, workflow.kit_version())
        responses = {"actions/runs/123": run,
                     f"contents/kit.toml?ref={api.head}": {"content": base64.b64encode((root / "kit.toml").read_bytes()).decode()},
                     f"contents/{path}?ref={api.head}":
                     {"content": base64.b64encode(template.encode()).decode()},
                     "git/ref/heads/main": {"object": {"sha": api.head}}}
        jobs = [dict(name=name, run_id=123, head_sha=api.head, status="completed", conclusion="success")
                for name in ("verify", "tag")]
        receipt = workflow._receipt(api.repo, api.head, args.target, "123", "2", "7", digest, crates=[archive.name])
        run_meta = {"id": 123, "head_sha": api.head}
        bundle = {"id": 7, "expired": False, "name": f"release-2-{digest}", "workflow_run": run_meta.copy()}
        receipt_artifact = {"id": 8, "expired": False, "name": "release-receipt-2", "workflow_run": run_meta.copy()}
        tag_ref = {"object": {"type": "tag", "sha": "b" * 40}}
        tag_object = {"object": {"type": "commit", "sha": api.head}, "message": "v0.1.0"}
        responses["git/ref/tags/v0.1.0"] = tag_ref
        responses["git/tags/" + "b" * 40] = tag_object
        downloads = {}

        def zip_files(artifact_id, files):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive_zip:
                for name, data in files.items():
                    archive_zip.writestr(name, data)
            value = buffer.getvalue()
            downloads[artifact_id] = value
            return hashlib.sha256(value).hexdigest()

        def set_receipt(fields):
            checksum = zip_files("8", {workflow.RECEIPT: json.dumps(fields)})
            tag_object["message"] = f"v0.1.0\n\nKit-Release-Receipt: artifact=8 sha256={checksum}"
            receipt_artifact["digest"] = f"sha256:{checksum}"
            return tag_object["message"]

        def download(artifact_id, dest, limit):
            if artifact_id not in downloads:
                raise KitError(f"could not download GitHub artifact {artifact_id}: HTTP 404")
            dest.write(downloads[artifact_id])

        def pages(endpoint, key):
            if (endpoint, key) == ("actions/runs/123/artifacts", "artifacts"):
                return iter([receipt_artifact, bundle])
            self.assertEqual((endpoint, key), ("actions/runs/123/attempts/2/jobs", "jobs"))
            return iter(jobs)

        with patch.object(FakeGitHub, "__call__", side_effect=responses.get), \
             patch.object(api, "pages", side_effect=pages), \
             patch.object(api, "download_artifact", create=True, side_effect=download) as fetch, \
             patch.object(workflow, "_bootstrap_context", return_value={"PATH": os.defpath}), \
             patch.object(workflow, "kit_commit", return_value=pin), \
             patch.object(release_setup, "GitHub", return_value=api), \
             patch.object(workflow, "_read_token", return_value="test-token") as token:
            with self.assertRaisesRegex(KitError, "needs exactly one valid Kit-Release-Receipt"):
                workflow.bootstrap(root, args)
            message = set_receipt(receipt)
            jobs[0]["conclusion"] = "failure"
            with self.assertRaisesRegex(KitError, "successful verify in the tagged release attempt 2"):
                workflow.bootstrap(root, args)
            jobs[0]["conclusion"] = "success"
            # Every subsequent proof check, including the successful bootstrap, uses a failed tag job.
            jobs[1].update(conclusion="failure", steps=failed_tag_steps())
            tag_ref["object"]["type"] = "commit"
            with self.assertRaisesRegex(KitError, "not annotated"):
                workflow.bootstrap(root, args)
            tag_ref["object"]["type"] = "tag"
            tag_object["message"] = f"{message}\n{message.splitlines()[-1]}"
            with self.assertRaisesRegex(KitError, "needs exactly one valid Kit-Release-Receipt"):
                workflow.bootstrap(root, args)
            tag_object["message"] = message

            # A byte-for-byte replacement has a new ID and is never consulted.
            downloads["9"] = downloads.pop("8")
            with self.assertRaisesRegex(KitError, "GitHub artifact 8: HTTP 404"):
                workflow.bootstrap(root, args)
            self.assertEqual(fetch.call_args.args[0], "8")
            zip_files("8", {workflow.RECEIPT: json.dumps(dict(receipt, crates=["extra"]))})
            with self.assertRaisesRegex(KitError, "differs from its expected digest"):
                workflow.bootstrap(root, args)

            checksum = zip_files("7", {path.name: path.read_bytes() for path in directory.iterdir()})
            bundle["digest"] = f"sha256:{checksum}"
            for fields, error in (
                (dict(receipt, crates=["extra", archive.name]), "verified crate names differ"),
                (dict(receipt, run_attempt="3"), "invalid run attempt in tag receipt"),
            ):
                set_receipt(fields)
                with self.assertRaisesRegex(KitError, error):
                    workflow.bootstrap(root, args)
            set_receipt(receipt)
            bundle["workflow_run"]["id"] = 456
            with self.assertRaisesRegex(KitError, "differs from the original release run"):
                workflow.bootstrap(root, args)
            bundle["workflow_run"]["id"] = 123
            manifest = directory / workflow.MANIFEST
            verified_bytes = manifest.read_bytes()
            manifest.write_bytes(verified_bytes + b" ")
            with self.assertRaisesRegex(KitError, "manifest differs from verification"):
                workflow.bootstrap(root, args)
            manifest.write_bytes(verified_bytes)
            run["head_repository"] = {"full_name": "test/fork"}
            with self.assertRaisesRegex(KitError, "dispatch on main of this repository"):
                workflow.bootstrap(root, args)
            run["head_repository"] = run["repository"]
            del responses["git/ref/tags/v0.1.0"]
            with self.assertRaisesRegex(KitError, "missing verified annotated tag"):
                workflow.bootstrap(root, args)
            responses["git/ref/tags/v0.1.0"] = tag_ref
            token.assert_not_called()
            args.artifacts = None
            # A downstream retry advances the run counter but retains the original Verify and Tag.
            run["run_attempt"] = 3
            with fake_registry([archive]) as (registry, puts, _), \
                 patch.object(workflow.crate_upload, "Registry", return_value=registry):
                workflow.bootstrap(root, args)
                self.assertEqual(len(puts), 1)
            token.assert_called_once_with(args.token_file)

    def _recovery_fixture(self, language="rust", *, app_port=False):
        root = self.generate(language)
        if app_port:
            kit = root / "kit.toml"
            kit.write_text(kit.read_text().replace('kind = "original"', 'kind = "app-port"')
                           + '\n[app]\nbin = "laravel-rust-demo"\n')
        cfg = config.load(root)
        repo = f"bowerbird-si/{cfg.name}"
        version, tag, notes = "0.1.0", "v0.1.0", "- Release."
        changelog = root / "CHANGELOG.md"
        changelog.write_text(f"## [{version}] - 2026-12-04\n\n{notes}\n")
        kit = root / "kit.toml"
        pinned = kit.read_text()
        kit.write_text(pinned.replace(cfg.kit_commit, "1" * 40))
        if language == "go":
            (root / "adapter").mkdir()
            (root / "adapter/go.mod").write_text(f"module github.com/{repo}/adapter\n")
        self.commit(root, "chore: prepare tagged release")
        commit = git(["rev-parse", "HEAD"], root)
        kit.write_text(pinned)
        changelog.write_text(changelog.read_text().replace(notes, "- Changed after release."))
        self.commit(root, "docs: upgrade kit and update changelog")
        dispatch = git(["rev-parse", "HEAD"], root)
        env = {
            "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": dispatch, "GITHUB_REPOSITORY": repo, "GITHUB_RUN_ID": "999", "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_WORKFLOW_REF": f"{repo}/.github/workflows/release.yml@refs/heads/main",
            "KIT_SHA": cfg.kit_commit, "GITHUB_OUTPUT": str(self.scratch / "outputs"),
        }
        api = FakeGitHub()
        api.repo, api.root, api.head, api.token = repo, root, dispatch, "test-token"
        downloads, responses, records, assets = {}, {}, [], []
        artifacts = []

        def artifact_record(artifact_id, name, checksum):
            return {"id": artifact_id, "name": name, "expired": False, "digest": f"sha256:{checksum}",
                    "workflow_run": {"id": 123, "head_sha": commit}}

        def zip_files(artifact_id, files):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive_zip:
                for name, data in files.items():
                    archive_zip.writestr(name, data)
            value = buffer.getvalue()
            downloads[artifact_id] = value
            return hashlib.sha256(value).hexdigest()

        if language == "rust":
            names, _ = workflow.crates(root, version)
            directory, archive, digest = self._rust_bundle(repo, commit, names[0])
            app = app_artifacts = None
            if app_port:
                app = workflow.app_release.expected(cfg, version)
                app["archives"] = dict.fromkeys(app["archives"], "a" * 64)
                app["image"]["digest"] = "sha256:" + "b" * 64
                manifest = directory / workflow.MANIFEST
                manifest.write_text(json.dumps(dict(json.loads(manifest.read_text()), app=app)))
                digest = workflow._sha(manifest)
                app_artifacts = {
                    "binaries": {"artifact_id": "9", "zip_digest": "a" * 64},
                    "image": {"artifact_id": "10", "zip_digest": "b" * 64},
                }
            checksum = zip_files("7", {path.name: path.read_bytes() for path in directory.iterdir()})
            artifacts.append(artifact_record(7, f"release-2-{digest}", checksum))
            receipt = workflow._receipt(repo, commit, version, "123", "2", "7", digest, crates=names,
                                        app_artifacts=app_artifacts)
            tags = [tag]
        else:
            go_tags = workflow.go_tags(root, version, repo)
            receipt = workflow._receipt(repo, commit, version, "123", "2", None, workflow._module_digest(go_tags),
                                        modules=workflow._module_paths(go_tags))
            tags = list(go_tags)
            archive = None

        def set_receipt(fields):
            checksum = zip_files("8", {workflow.RECEIPT: json.dumps(fields)})
            for candidate in tags:
                responses[f"git/tags/{candidate}"] = {
                    "object": {"type": "commit", "sha": commit},
                    "message": f"{candidate}\n\nKit-Release-Receipt: artifact=8 sha256={checksum}",
                }
            return checksum

        artifacts.append(artifact_record(8, "release-receipt-2", set_receipt(receipt)))
        for candidate in tags:
            responses[f"git/ref/tags/{candidate}"] = {"object": {"type": "tag", "sha": candidate}}
        responses["actions/runs/123"] = {
            "id": 123, "run_attempt": 3, "event": "workflow_dispatch", "head_branch": "main",
            "path": oss_check.RELEASE_WORKFLOW, "head_sha": commit,
            "repository": {"full_name": repo}, "head_repository": {"full_name": repo},
        }
        jobs = [dict(name=name, run_id=123, head_sha=commit, status="completed", conclusion="success")
                for name in ("verify", "tag")]

        def request(path, *, method="GET", body=None):
            if method == "POST" and path == "releases":
                self.assertEqual(body["body"], notes)
                records.append(dict(body, id=7))
                return records[-1]
            if method == "PATCH" and path == "releases/7":
                records[-1].update(body)
                return records[-1]
            self.assertEqual(method, "GET")
            if path == "git/ref/heads/main":
                return {"object": {"sha": api.head}}
            if path == "releases/7":
                return records[-1].copy()
            return responses.get(path)

        def pages(path, key=None, *, allow_missing_first_page=False):
            if key == "attestations":
                self.assertTrue(allow_missing_first_page)
                return iter(responses.get(path, []))
            return iter({
                ("actions/runs/123/attempts/2/jobs", "jobs"): jobs,
                ("actions/runs/123/artifacts", "artifacts"): artifacts,
                ("releases", None): records, ("releases/7/assets", None): assets,
            }[(path, key)])

        def download(artifact_id, dest, limit):
            self.assertLessEqual(len(downloads[artifact_id]), limit)
            dest.write(downloads[artifact_id])

        def output():
            return dict(row.split("=", 1) for row in Path(env["GITHUB_OUTPUT"]).read_text().splitlines())

        self.enterContext(patch.dict(os.environ, env))
        self.enterContext(patch.object(workflow, "kit_commit", return_value=cfg.kit_commit))
        self.enterContext(patch.object(release_setup, "GitHub", return_value=api))
        self.enterContext(patch.object(FakeGitHub, "__call__", side_effect=request))
        self.enterContext(patch.object(api, "pages", side_effect=pages))
        fetch = self.enterContext(patch.object(api, "download_artifact", create=True, side_effect=download))
        return Namespace(root=root, commit=commit, dispatch=dispatch, archive=archive, api=api, receipt=receipt,
                         set_receipt=set_receipt, responses=responses, downloads=downloads, output=output,
                         fetch=fetch, records=records, assets=assets, artifacts=artifacts, notes=notes, jobs=jobs,
                         app=app if app_port else None)

    def test_recovers_published_rust_crate_at_ancestor(self):
        fixture = self._recovery_fixture()
        fixture.jobs[1].update(conclusion="failure", steps=failed_tag_steps())
        archive = fixture.archive
        with fake_registry([archive], indexed=[archive.name]) as (registry, puts, queries), \
             patch.object(workflow.crate_upload, "Registry", return_value=registry):
            args = cli.build_parser().parse_args(["release", "recover", "--version", "0.1.0"])
            self.assertEqual(workflow.main(fixture.root, args), 0)
        self.assertEqual(puts, [])
        self.assertEqual(queries, [archive.name])
        self.assertEqual([call.args[0] for call in fixture.fetch.call_args_list], ["8", "7"])
        self.assertEqual(fixture.output(), {
            "finalize": "true", "upload": "false", "commit": fixture.commit, "run_id": "123", "attempt": "2",
            "digest": fixture.receipt["digest"], "artifact": "7", "receipt": "8",
            "zip_digest": hashlib.sha256(fixture.downloads["7"]).hexdigest(),
            "receipt_digest": hashlib.sha256(fixture.downloads["8"]).hexdigest(),
        })

    def test_failed_tag_recovery_uploads_verified_crate_then_finalizes(self):
        fixture = self._recovery_fixture()
        fixture.jobs[1].update(conclusion="failure", steps=failed_tag_steps())
        archive = fixture.archive
        with fake_registry([archive], existing=[archive.name]) as (registry, puts, _), \
             patch.object(workflow.crate_upload, "Registry", return_value=registry):
            workflow.recover(fixture.root, "0.1.0")
            recovered = fixture.output()
            self.assertEqual((recovered["upload"], recovered["finalize"]), ("true", "true"))
            git(["checkout", "--detach", fixture.commit], fixture.root)
            args = cli.build_parser().parse_args([
                "release", "publish", "--recover", "--version", "0.1.0", "--stage", "registry-check",
                "--commit", fixture.commit, "--digest", recovered["digest"],
                "--artifacts", str(self.scratch / "recovery-upload"),
                "--receipt", str(self.scratch / "recovery-receipt" / workflow.RECEIPT),
            ])
            env = dict(VERIFIED_RUN_ID=recovered["run_id"], TAG_ATTEMPT=recovered["attempt"],
                       VERIFIED_COMMIT=fixture.commit, VERIFIED_DIGEST=recovered["digest"],
                       VERIFIED_ARTIFACT=recovered["artifact"], VERIFIED_ZIP_DIGEST=recovered["zip_digest"],
                       RECEIPT_ARTIFACT=recovered["receipt"], RECEIPT_DIGEST=recovered["receipt_digest"])
            with patch.dict(os.environ, env):
                self.assertEqual(workflow.main(fixture.root, args), 0)
                self.assertEqual(fixture.output()["upload"], "true")
                args.stage = "registry"
                for key, value in {
                    "VERIFIED_RUN_ID": "999", "TAG_ATTEMPT": "3", "VERIFIED_COMMIT": fixture.dispatch,
                    "VERIFIED_DIGEST": "a" * 64, "VERIFIED_ARTIFACT": "8", "VERIFIED_ZIP_DIGEST": "a" * 64,
                    "RECEIPT_ARTIFACT": "7", "RECEIPT_DIGEST": "a" * 64,
                    "GITHUB_WORKFLOW_REF": "unexpected workflow", "KIT_SHA": "a" * 40,
                }.items():
                    with self.subTest(key=key), patch.dict(os.environ, {key: value}), self.assertRaises(KitError):
                        workflow.main(fixture.root, args)
                    self.assertEqual(puts, [])
                with patch.dict(os.environ, CARGO_REGISTRY_TOKEN="test-token"):
                    self.assertEqual(workflow.main(fixture.root, args), 0)
                    self.assertEqual(len(puts), 1)
                    self.assertEqual(workflow.main(fixture.root, args), 0)
                    self.assertEqual(len(puts), 1)
                args.stage, args.artifacts = "artifacts", self.scratch / "recovery-finalize"
                self.assertEqual(workflow.main(fixture.root, args), 0)
                self.assertEqual(fixture.output()["finalize"], "true")
                args.stage = "release"
                def upload(_release_id, path):
                    fixture.assets.append({"name": path.name, "digest": f"sha256:{archive.checksum}",
                                           "state": "uploaded"})
                with patch.object(fixture.api, "upload_release_asset", create=True, side_effect=upload):
                    self.assertEqual(workflow.main(fixture.root, args), 0)
                self.assertFalse(fixture.records[0]["draft"])

    def test_app_recovery_uploads_missing_crate_without_refinalizing_complete_channels(self):
        fixture = self._recovery_fixture(app_port=True)
        fixture.jobs[1].update(conclusion="failure", steps=failed_tag_steps())
        archive = fixture.archive
        fixture.records.append(dict(id=7, tag_name="v0.1.0", body=fixture.notes, draft=False, prerelease=False))
        binaries = [self.scratch / name for name in fixture.app["archives"]]
        for path in binaries:
            path.write_bytes(b"binary fixture")
        for path in [archive.path, *binaries]:
            fixture.assets.append(dict(name=path.name, digest=f"sha256:{workflow._sha(path)}", state="uploaded"))
        with fake_registry([archive], existing=[archive.name]) as (registry, puts, _), \
             patch.object(workflow.crate_upload, "Registry", return_value=registry), \
             patch.object(workflow, "_download_app"), \
             patch.object(workflow, "_app_assets", return_value=(binaries, self.scratch / "index.json")), \
             patch.object(workflow.app_release, "image_present", return_value=True), \
             patch.object(workflow.app_release, "image_bundles", return_value=[]), \
             patch.object(workflow.app_release, "require_public_image") as public_image, \
             patch.object(workflow, "_matching_attestation", return_value=True):
            workflow.recover(fixture.root, "0.1.0")
            recovered = fixture.output()
            self.assertEqual((recovered["upload"], recovered["finalize"], recovered["image"]), ("true", "true", "false"))
            git(["checkout", "--detach", fixture.commit], fixture.root)
            args = Namespace(commit=fixture.commit, target="0.1.0", stage="registry-check", recover=True,
                             digest=recovered["digest"], artifacts=self.scratch / "app-upload",
                             receipt=self.scratch / "app-receipt" / workflow.RECEIPT)
            with patch.dict(os.environ, VERIFIED_RUN_ID=recovered["run_id"], TAG_ATTEMPT=recovered["attempt"],
                            VERIFIED_COMMIT=fixture.commit, VERIFIED_DIGEST=recovered["digest"],
                            VERIFIED_ARTIFACT=recovered["artifact"], VERIFIED_ZIP_DIGEST=recovered["zip_digest"],
                            RECEIPT_ARTIFACT=recovered["receipt"], RECEIPT_DIGEST=recovered["receipt_digest"],
                            CARGO_REGISTRY_TOKEN="test-token"):
                workflow.upload(args, root=fixture.root)
                args.stage = "registry"
                workflow.upload(args, root=fixture.root)
                self.assertEqual(len(puts), 1)
                args.stage, args.artifacts = "artifacts", self.scratch / "app-finalize"
                workflow.package_stage(fixture.root, args)
                self.assertEqual(fixture.output()["finalize"], "false")
                self.assertNotIn("predicate", fixture.output())
            self.assertEqual(public_image.call_count, 2)
            public_image.assert_called_with(fixture.app["image"], "0.1.0")

    def test_recovery_rejects_tag_failure_before_receipt_upload_or_claim(self):
        fixture = self._recovery_fixture()
        for index, conclusion in ((0, "failure"), (1, "skipped"), (2, "skipped")):
            steps = failed_tag_steps()
            steps[index]["conclusion"] = conclusion
            fixture.jobs[1].update(conclusion="failure", steps=steps)
            with self.subTest(step=steps[index]), self.assertRaisesRegex(KitError, steps[index]["name"]):
                workflow.recover(fixture.root, "0.1.0")

    def test_recovery_rejects_failed_tag_without_required_step_metadata(self):
        fixture = self._recovery_fixture()
        tag = fixture.jobs[1]
        tag["conclusion"] = "failure"
        with self.assertRaisesRegex(KitError, "requires step metadata"):
            workflow.recover(fixture.root, "0.1.0")
        for index, missing in enumerate(failed_tag_steps()):
            steps = failed_tag_steps()
            tag["steps"] = steps[:index] + steps[index + 1:]
            with self.subTest(step=missing["name"]), self.assertRaisesRegex(KitError, missing["name"]):
                workflow.recover(fixture.root, "0.1.0")
            for bad in (["success"], {"value": "success"}):
                steps = failed_tag_steps()
                steps[index]["conclusion"] = bad
                tag["steps"] = steps
                with self.subTest(step=missing["name"], conclusion=bad), self.assertRaisesRegex(KitError, missing["name"]):
                    workflow.recover(fixture.root, "0.1.0")

    def test_recovery_rejects_unverified_or_incomplete_attempts(self):
        fixture = self._recovery_fixture()
        verify, tag = fixture.jobs
        for jobs, name in (
            ([dict(verify, conclusion="failure"), tag], "verify"),
            ([verify], "tag"),
            ([verify, tag, dict(tag)], "tag"),
            ([verify, dict(tag, status="in_progress")], "tag"),
            ([verify, dict(tag, conclusion="skipped")], "tag"),
            ([verify, dict(tag, conclusion="cancelled")], "tag"),
            ([verify, dict(tag, run_id=456)], "tag"),
            ([verify, dict(tag, head_sha=fixture.dispatch)], "tag"),
        ):
            fixture.jobs[:] = jobs
            with self.subTest(jobs=jobs), self.assertRaisesRegex(KitError, f"{name} in the tagged release attempt 2"):
                workflow.recover(fixture.root, "0.1.0")

    def test_recovery_rejects_non_ancestor_and_invalid_receipt(self):
        fixture = self._recovery_fixture()
        tag = fixture.responses["git/tags/v0.1.0"]
        # The newer commit is not an ancestor of the old one.
        git(["checkout", "--detach", fixture.commit], fixture.root)
        tag["object"]["sha"] = fixture.dispatch
        fixture.api.head = fixture.commit
        with patch.dict(os.environ, GITHUB_SHA=fixture.commit, KIT_SHA="1" * 40), \
             patch.object(workflow, "kit_commit", return_value="1" * 40):
            with self.assertRaisesRegex(KitError, "not an ancestor"):
                workflow.recover(fixture.root, "0.1.0")
        fixture.fetch.assert_not_called()
        git(["checkout", "--detach", fixture.dispatch], fixture.root)
        fixture.api.head = fixture.dispatch
        fixture.set_receipt(fixture.receipt)
        fixture.downloads["8"] += b" "
        with self.assertRaisesRegex(KitError, "differs from its expected digest"):
            workflow.recover(fixture.root, "0.1.0")
        for field, value in (("commit", fixture.dispatch), ("version", "0.1.1")):
            fixture.set_receipt(dict(fixture.receipt, **{field: value}))
            with self.subTest(field=field), self.assertRaisesRegex(KitError, "receipt differs from"):
                workflow.recover(fixture.root, "0.1.0")

    def test_recovery_rejects_artifacts_from_another_run_with_valid_bytes(self):
        fixture = self._recovery_fixture()
        for artifact in fixture.artifacts:
            for field, value in (("id", 456), ("head_sha", fixture.dispatch)):
                run = artifact["workflow_run"]
                original = run[field]
                run[field] = value
                with self.subTest(name=artifact["name"], field=field), \
                     self.assertRaisesRegex(KitError, "differs from the original release run"):
                    workflow.recover(fixture.root, "0.1.0")
                run[field] = original
        # The receipt is parsed to find the claimed run, but no crate ZIP is downloaded.
        self.assertEqual([call.args[0] for call in fixture.fetch.call_args_list], ["8"] * 4)
        fixture.artifacts.append(fixture.artifacts[-1].copy())
        with self.assertRaisesRegex(KitError, "exactly one release-receipt-2 artifact"):
            workflow.recover(fixture.root, "0.1.0")

    def test_recovery_refuses_crate_needing_bootstrap_or_checksum_mismatch(self):
        fixture = self._recovery_fixture()
        archive = fixture.archive
        for registry_archive, indexed, message in (
            (archive, [], "new crates require bootstrap"),
            (make_archive(self.scratch, archive.name, readme="Different bytes"),
             [archive.name], "different or yanked"),
        ):
            with self.subTest(message=message), fake_registry([registry_archive], indexed=indexed) as (registry, puts, _), \
                 patch.object(workflow.crate_upload, "Registry", return_value=registry):
                with self.assertRaisesRegex(KitError, message):
                    workflow.recover(fixture.root, "0.1.0")
                self.assertEqual(puts, [])

    def test_recovery_checks_existing_release_assets_and_drafts(self):
        fixture = self._recovery_fixture()
        archive = fixture.archive
        record = {"id": 7, "tag_name": "v0.1.0", "body": fixture.notes, "draft": False, "prerelease": False}
        fixture.records.append(record)
        asset = {"name": archive.path.name, "digest": f"sha256:{archive.checksum}", "state": "uploaded"}
        fixture.assets.append(asset)
        endpoint = f"attestations/sha256:{archive.checksum}"
        main_ref = "refs/heads/main"
        repo_url = f"https://github.com/{fixture.api.repo}"
        identity = f"{repo_url}/{oss_check.RELEASE_WORKFLOW}@{main_ref}"
        slsa = workflow.SLSA_PROVENANCE
        recovery = workflow.RECOVERY_PROVENANCE
        sbom = "https://spdx.dev/Document"
        receipt_digest = fixture.set_receipt(fixture.receipt)
        run = workflow.run

        def verify(command, cwd, **kwargs):
            if command[0] != "gh":
                return run(command, cwd, **kwargs)
            self.assertEqual(command[1:3], ["attestation", "verify"])
            self.assertFalse(kwargs["inherit_env"])
            self.assertEqual(kwargs["timeout"], 120)
            self.assertTrue({"GH_TOKEN", "GITHUB_TOKEN", "KIT_GITHUB_READ_TOKEN",
                             "ACTIONS_ID_TOKEN_REQUEST_TOKEN"}.isdisjoint(kwargs["env"]))
            flags = dict(zip(command[4::2], command[5::2]))
            self.assertEqual(flags["--repo"], fixture.api.repo)
            self.assertEqual(flags["--cert-identity"], identity)
            self.assertEqual(flags["--source-ref"], main_ref)
            if flags["--predicate-type"] == slsa:
                self.assertEqual(flags["--source-digest"], fixture.commit)
                self.assertEqual(flags["--signer-digest"], fixture.commit)
            self.assertEqual(workflow._sha(Path(command[3])), archive.checksum)
            verified = []
            # Model the signed results gh returns after applying its command-line policy.
            for line in Path(flags["--bundle"]).read_text().splitlines():
                result = json.loads(line)["verificationResult"]
                cert = result["signature"]["certificate"]
                if (result["statement"]["predicateType"] == flags["--predicate-type"]
                        and cert["sourceRepositoryRef"] == flags["--source-ref"]
                        and cert["subjectAlternativeName"] == flags["--cert-identity"]
                        and cert["sourceRepositoryDigest"] == flags.get("--source-digest",
                                                                        cert["sourceRepositoryDigest"])):
                    verified.append({"verificationResult": result})
            error = f"Error: no attestations found with predicate type: {flags['--predicate-type']}"
            return subprocess.CompletedProcess(command, 0 if verified else 1, json.dumps(verified),
                                               "" if verified else error)

        def bundle(kind, *, ref=main_ref, signer=fixture.dispatch, source=fixture.commit,
                   verification=None, claimed_signer=None, identity=identity):
            if kind == slsa:
                predicate = {"buildDefinition": {"resolvedDependencies": [
                    {"uri": f"git+{repo_url}@{main_ref}", "digest": {"gitCommit": source}},
                ]}}
            elif kind == recovery:
                predicate = {
                    "tag": "v0.1.0", "source": {"repository": fixture.api.repo, "commit": source},
                    "verification": ({"run_id": "123", "run_attempt": "2",
                                      "receipt": {"artifact_id": "8", "sha256": receipt_digest}}
                                     if verification is None else verification),
                    "signer": {"commit": claimed_signer or signer, "run_id": "999", "run_attempt": "1"},
                }
            else:
                predicate = {"spdxVersion": "SPDX-2.3"}
            return {"bundle": {"verificationResult": {
                "signature": {"certificate": {
                    "subjectAlternativeName": identity, "sourceRepositoryRef": ref,
                    "sourceRepositoryDigest": signer, "buildSignerDigest": signer,
                }},
                "statement": {"predicateType": kind, "predicate": predicate,
                              "subject": [{"digest": {"sha256": archive.checksum}}]},
            }}}

        with fake_registry([archive], indexed=[archive.name]) as (registry, _, _), \
             patch.object(workflow.crate_upload, "Registry", return_value=registry), \
             patch.object(workflow, "run", side_effect=verify), \
             patch.dict(os.environ, GH_TOKEN="test-write-token", ACTIONS_ID_TOKEN_REQUEST_TOKEN="test-oidc-token"):
            for name, candidate in (
                ("no bundles", None),
                ("SBOM only", bundle(sbom, signer=fixture.commit)),
                ("empty bundle", {"bundle": {}}),
                ("wrong source ref", bundle(slsa, ref="refs/heads/other", signer=fixture.commit)),
                ("wrong certified source commit", bundle(slsa)),
                ("wrong SLSA source commit", bundle(slsa, signer=fixture.commit, source=fixture.dispatch)),
                ("wrong signer ref", bundle(recovery, identity=identity.replace("/main", "/other"))),
                ("wrong recovery source commit", bundle(recovery, source=fixture.dispatch)),
                ("wrong claimed signer", bundle(recovery, claimed_signer=fixture.commit)),
                ("signer outside known history", bundle(recovery, signer="f" * 40)),
                ("wrong receipt", bundle(recovery, verification={
                    "run_id": "123", "run_attempt": "2", "receipt": {"artifact_id": "7", "sha256": receipt_digest},
                })),
            ):
                fixture.responses[endpoint] = [candidate] if candidate else []
                with self.subTest(name=name), self.assertRaisesRegex(KitError, "missing a matching attestation"):
                    workflow.recover(fixture.root, "0.1.0")
            for candidate in (bundle(slsa, signer=fixture.commit), bundle(recovery), bundle(recovery)):
                fixture.responses[endpoint] = [candidate]
                fixture.api.pages.reset_mock()
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    workflow.recover(fixture.root, "0.1.0")
                self.assertIn("Nothing to do", out.getvalue())
                self.assertEqual(fixture.output(), {"finalize": "false", "upload": "false"})
                self.assertEqual([call.args[0] for call in fixture.api.pages.call_args_list
                                  if call.args[0].startswith("attestations/")], [endpoint])

            record["prerelease"] = True
            with self.assertRaisesRegex(KitError, "not a stable release"):
                workflow.recover(fixture.root, "0.1.0")
            record["prerelease"] = False
            self.assertEqual(fixture.api.writes, [])
            asset["digest"] = "sha256:" + "0" * 64
            with self.assertRaisesRegex(KitError, "incomplete or different asset"):
                workflow.recover(fixture.root, "0.1.0")
            record["draft"] = True
            with self.assertRaisesRegex(KitError, "is a draft"):
                workflow.recover(fixture.root, "0.1.0")

    def test_recovery_reports_attestation_verifier_timeout_and_tool_failure(self):
        path = self.scratch / "asset"
        path.write_bytes(b"asset")
        api = FakeGitHub()
        verification_errors = [
            (subprocess.TimeoutExpired("gh", 120), "timed out after 120 seconds"),
            (FileNotFoundError("gh"), "could not run gh"),
            (subprocess.CompletedProcess(["gh"], 1, "", "error creating Sigstore verifier"),
             "exited with status 1"),
        ]
        for result, message in verification_errors:
            with self.subTest(message=message), \
                 patch.object(api, "pages", return_value=[{"bundle": {"mediaType": "bundle"}}]), \
                 patch.object(workflow, "run", side_effect=[result, result]) as command, \
                 self.assertRaisesRegex(KitError, f"could not verify release provenance for asset .*{message}"):
                workflow._require_attestations(api, self.scratch, "v0.1.0", [path], {"commit": "a" * 40}, ())
            self.assertEqual(command.call_count, 2)
            self.assertTrue(all(call.kwargs["timeout"] == 120 for call in command.call_args_list))

    def test_recovery_finalize_uses_original_bundle_and_checks_dispatched_main(self):
        fixture = self._recovery_fixture()
        archive = fixture.archive
        with fake_registry([archive], indexed=[archive.name]) as (registry, puts, _), \
             patch.object(workflow.crate_upload, "Registry", return_value=registry):
            workflow.recover(fixture.root, "0.1.0")
            recovered = fixture.output()
            git(["checkout", "--detach", fixture.commit], fixture.root)
            args = Namespace(commit=fixture.commit, target="0.1.0", stage="artifacts", recover=True,
                             digest=recovered["digest"], artifacts=self.scratch / "finalize")
            with patch.dict(os.environ, VERIFIED_RUN_ID=recovered["run_id"], TAG_ATTEMPT=recovered["attempt"],
                            VERIFIED_ARTIFACT=recovered["artifact"], VERIFIED_ZIP_DIGEST=recovered["zip_digest"],
                            RECEIPT_ARTIFACT=recovered["receipt"], RECEIPT_DIGEST=recovered["receipt_digest"]):
                workflow.package_stage(fixture.root, args)
                self.assertEqual(workflow._sha(args.artifacts / archive.path.name), archive.checksum)
                self.assertEqual(json.loads(Path(fixture.output()["predicate"]).read_text()), {
                    "source": {"repository": fixture.api.repo, "commit": fixture.commit}, "tag": "v0.1.0",
                    "verification": {"run_id": "123", "run_attempt": "2",
                                     "receipt": {"artifact_id": "8", "sha256": recovered["receipt_digest"]}},
                    "signer": {"run_id": "999", "run_attempt": "1", "commit": fixture.dispatch},
                })
                fixture.records.append({"id": 7, "tag_name": "v0.1.0", "body": fixture.notes, "draft": True})
                with self.assertRaisesRegex(KitError, "is a draft"):
                    workflow.package_stage(fixture.root, args)
                fixture.records.clear()
                args.stage = "release"
                def upload(release_id, path):
                    self.assertEqual((release_id, path.name), (7, archive.path.name))
                    fixture.assets.append({"name": path.name, "digest": f"sha256:{archive.checksum}",
                                           "state": "uploaded"})

                with patch.object(fixture.api, "upload_release_asset", create=True, side_effect=upload), \
                     patch.object(workflow, "run", wraps=workflow.run) as run:
                    workflow.package_stage(fixture.root, args)
                for call in run.call_args_list:
                    self.assertEqual(call.args[0][0], "git")
                    self.assertFalse(call.kwargs["inherit_env"])
                    self.assertNotIn("GH_TOKEN", call.kwargs["env"])
                self.assertFalse(fixture.records[0]["draft"])
                fixture.api.head = "f" * 40
                with self.assertRaisesRegex(KitError, "main no longer points"):
                    workflow.package_stage(fixture.root, args)
                args.recover = False
                # A normal retry uses the original dispatch SHA and kit pin.
                fixture.api.head = fixture.dispatch
                with patch.dict(os.environ, GITHUB_SHA=fixture.commit), \
                     patch.object(workflow, "kit_commit", return_value="1" * 40):
                    with self.assertRaisesRegex(KitError, "main no longer points"):
                        workflow.package_stage(fixture.root, args)
            self.assertEqual(puts, [])

    def _go_proxy_info(self, fixture, url, *, commit=None):
        tag = "adapter/v0.1.0" if "/adapter/" in url else "v0.1.0"
        return io.BytesIO(json.dumps({
            "Version": "v0.1.0", "Origin": {"VCS": "git", "URL": f"https://github.com/{fixture.api.repo}",
                                            "Ref": f"refs/tags/{tag}", "Hash": commit or fixture.commit},
        }).encode())

    def test_recovery_checks_all_go_module_versions_and_tags(self):
        fixture = self._recovery_fixture("go")
        fixture.jobs[1].update(conclusion="failure", steps=failed_tag_steps())
        calls = []

        def proxy(url, *, timeout):
            calls.append(url)
            return self._go_proxy_info(fixture, url)

        with patch.object(go_proxy.urllib.request, "urlopen", side_effect=proxy):
            workflow.recover(fixture.root, "0.1.0")
            self.assertEqual(fixture.output()["finalize"], "true")
            module = f"github.com/{fixture.api.repo}"
            self.assertEqual(calls, [
                f"{go_proxy.PROXY}/{module}/@v/v0.1.0.info",
                f"{go_proxy.PROXY}/{module}/adapter/@v/v0.1.0.info",
            ])
            fixture.responses["git/tags/adapter/v0.1.0"]["object"]["sha"] = fixture.dispatch
            with self.assertRaisesRegex(KitError, "does not name the verified commit"):
                workflow.recover(fixture.root, "0.1.0")

    def test_recovery_rejects_go_proxy_origin_for_a_different_commit(self):
        fixture = self._recovery_fixture("go")

        def proxy(url, *, timeout):
            return self._go_proxy_info(fixture, url, commit=fixture.dispatch if "/adapter/" in url else None)

        with patch.object(go_proxy.urllib.request, "urlopen", side_effect=proxy), \
             self.assertRaisesRegex(KitError, "Go proxy origin .*adapter.*does not match"):
            workflow.recover(fixture.root, "0.1.0")

    @unittest.skipUnless(shutil.which("go"), "Go is needed to build a module ZIP")
    def test_recovery_checks_go_zip_sum_when_proxy_omits_origin(self):
        fixture = self._recovery_fixture("go")
        module = f"github.com/{fixture.api.repo}/adapter"
        prefix = f"{module}@v0.1.0"
        # The nested module inherits the repository license. The archived go.mod
        # must come from the tagged commit, even if it has changed on main.
        files = {"LICENSE": (fixture.root / "LICENSE").read_bytes(),
                 "go.mod": (fixture.root / "adapter/go.mod").read_bytes()}
        (fixture.root / "adapter/go.mod").write_text(f"module {module}\n\ngo 1.20\n")
        self.commit(fixture.root, "chore: update the module on main")
        dispatch = git(["rev-parse", "HEAD"], fixture.root)
        fixture.api.head = dispatch
        entries = "".join(f"{hashlib.sha256(data).hexdigest()}  {prefix}/{name}\n"
                          for name, data in sorted(files.items()))
        tagged_sum = "h1:" + base64.b64encode(hashlib.sha256(entries.encode()).digest()).decode()
        wrong_sum = "h1:" + "A" * 43 + "="

        for checksum in (tagged_sum, wrong_sum):
            def proxy(url, *, timeout):
                if url == f"{go_proxy.SUMDB}/lookup/{prefix}":
                    return io.BytesIO(f"1\n{module} v0.1.0 {checksum}\n"
                                      f"{module} v0.1.0/go.mod {tagged_sum}\n".encode())
                if "/adapter/" in url:
                    return io.BytesIO(b'{"Version":"v0.1.0"}')
                return self._go_proxy_info(fixture, url)

            with self.subTest(checksum=checksum), patch.dict(os.environ, GITHUB_SHA=dispatch), \
                 patch.object(go_proxy.urllib.request, "urlopen", side_effect=proxy):
                if checksum == tagged_sum:
                    workflow.recover(fixture.root, "0.1.0")
                    self.assertEqual(fixture.output()["finalize"], "true")
                else:
                    with self.assertRaisesRegex(KitError, "Go checksum database ZIP sum .*does not match"):
                        workflow.recover(fixture.root, "0.1.0")

    def test_recovery_go_consumer_fails_after_successful_proxy_info(self):
        fixture = self._recovery_fixture("go")
        with patch.object(go_proxy.urllib.request, "urlopen",
                          side_effect=lambda url, **kwargs: self._go_proxy_info(fixture, url)) as proxy:
            workflow.recover(fixture.root, "0.1.0")
        self.assertEqual(proxy.call_count, 2)
        recovered = fixture.output()
        git(["checkout", "--detach", fixture.commit], fixture.root)
        run = workflow.run

        def command(argv, cwd, **kwargs):
            if argv[0] != "go":
                return run(argv, cwd, **kwargs)
            env = kwargs["env"]
            self.assertFalse(env["GH_TOKEN"])
            self.assertFalse(env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"])
            if argv[1] == "env":
                self.assertTrue(cwd.is_relative_to(fixture.root))
                return subprocess.CompletedProcess(argv, 0, "go1.27.4", "")
            self.assertFalse(cwd.is_relative_to(fixture.root))
            if argv[1] == "build":
                return subprocess.CompletedProcess(argv, 1, "", "consumer compilation failed")
            return subprocess.CompletedProcess(argv, 0, "package", "")

        args = cli.build_parser().parse_args(["release", "publish", "--recover", "--version", "0.1.0",
                                              "--stage", "consumer", "--commit", recovered["commit"]])
        with patch.dict(os.environ, VERIFIED_RUN_ID=recovered["run_id"], TAG_ATTEMPT=recovered["attempt"],
                        RECEIPT_ARTIFACT=recovered["receipt"], RECEIPT_DIGEST=recovered["receipt_digest"]), \
             patch.object(workflow, "run", side_effect=command), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(KitError, "failed in the clean release consumer"):
                workflow.main(fixture.root, args)
        self.assertEqual(fixture.records, [])
        template = (fixture.root / oss_check.RELEASE_WORKFLOW).read_text()
        consumer = template.split("  consumer:\n")[1].split("  recover:\n")[0]
        self.assertIn("contents: read", consumer)
        self.assertNotIn("id-token:", consumer)
        self.assertNotIn("persist-credentials: true", consumer)
        self.assertIn("ref: ${{ inputs.recover && needs.recover.outputs.commit", consumer)
        self.assertIn("inputs.recover && needs.recover.result == 'success' && needs.consumer.result == 'success'",
                      template.split("  finalize:\n")[1])

    def test_bootstrap_refuses_wrapper_and_nonisolated_python(self):
        root = self.generate("rust")
        for isolated, env in (
            (True, {"BOWERBIRD_KIT_WRAPPER": "1"}), (True, {"KIT_HOME": ""}), (False, {}),
        ):
            with self.subTest(env=env, isolated=isolated), patch.dict(os.environ, env, clear=True), \
                 patch.object(sys, "flags", Namespace(isolated=isolated)), self.assertRaises(KitError) as error:
                workflow._bootstrap_context(root)
            self.assertIn(release_setup.BOOTSTRAP_COMMAND, str(error.exception))

    def test_go_read_only_stages_without_credentials_or_gh(self):
        root = self.generate()
        (root / "CHANGELOG.md").write_text("## [0.1.0] - 2026-12-04\n\n- Release.\n")
        self.commit(root, "chore: scaffold")
        head = git(["rev-parse", "HEAD"], root)
        cfg = config.load(root)
        repo = f"bowerbird-si/{cfg.name}"
        binary_dir = self.scratch / "bin"
        binary_dir.mkdir()
        (binary_dir / "git").symlink_to(shutil.which("git"))
        args = Namespace(commit=head, target="0.1.0", artifacts=self.scratch / "archive")
        def github(url, *, method, body, token, gh_fallback):
            self.assertTrue(callable(gh_fallback))
            self.assertIsNone(token)
            self.assertEqual(method, "GET")
            if url.endswith("/git/ref/tags/v0.1.0"):
                return {"object": {"type": "tag", "sha": "a" * 40}}
            if url.endswith("/git/tags/" + "a" * 40):
                return {"object": {"type": "commit", "sha": head}}
            self.fail(url)

        with patch.dict(os.environ, {"PATH": str(binary_dir)}, clear=True), \
             patch.object(workflow, "_candidate", return_value=(cfg, head, repo)), \
             patch.object(release_setup, "request_json", side_effect=github) as api, \
             patch.object(workflow, "_go_consumer") as consumer:
            args.stage = "consumer"
            workflow.package_stage(root, args)
            consumer.assert_called_once()
            args.stage = "archive"
            workflow.package_stage(root, args)
        self.assertEqual(api.call_count, 4)
        self.assertTrue((args.artifacts / "source-v0.1.0.tar.gz").is_file())

    def test_go_consumer_retries_after_proxy_and_checksum_database_misses(self):
        module = "github.com/bowerbird-si/laravel-go-demo"
        coordinate = f"{module}@v0.1.0"
        info = f"{go_proxy.PROXY}/{module}/@v/v0.1.0.info"
        archive = f"{go_proxy.PROXY}/{module}/@v/v0.1.0.zip"
        lookup = f"{go_proxy.SUMDB}/lookup/{coordinate}"
        replies = {info: iter([404, 200]), archive: iter([410, 404, 200]), lookup: iter([404, 200])}
        requests = []
        delays = []
        response = contextlib.nullcontext(Namespace(status=200))

        def fetch(url, *, timeout):
            requests.append(url)
            status = next(replies[url])
            if status != 200:
                raise urllib.error.HTTPError(url, status, "", {}, None)
            return response

        def go(argv, _, *, env, capture=False, check=True):
            self.assertEqual(env["GOPROXY"], go_proxy.PROXY)
            self.assertEqual(env["GOSUMDB"], "sum.golang.org")
            if argv[1:3] == ["env", "GOVERSION"]:
                return subprocess.CompletedProcess(argv, 0, "go1.27.4", "")
            if argv[1:] == ["list", "-m", coordinate] or argv[1] == "build":
                self.assertFalse(check)
                url = info if argv[1] == "list" else archive
                try:
                    fetch(url, timeout=1)
                except urllib.error.HTTPError as error:
                    return subprocess.CompletedProcess(argv, 1, "", f"go: reading {url}: {error.code} Not Found")
            stdout = "v0.1.0" if "-f" in argv else module
            return subprocess.CompletedProcess(argv, 0, stdout, "")

        with patch.object(workflow, "run", side_effect=go), \
             patch.object(go_proxy.urllib.request, "urlopen", side_effect=fetch), \
             patch.object(go_proxy.time, "monotonic", side_effect=lambda: sum(delays)), \
             patch.object(go_proxy.time, "sleep", side_effect=delays.append):
            workflow._go_consumer({"v0.1.0": (module, self.scratch)}, "0.1.0", local=False)

        self.assertEqual(requests, [info, lookup, info, archive, lookup, archive, archive])
        self.assertEqual(delays, [15, 30, 60])

    def test_go_proxy_retry_stops_at_deadline_and_leaves_other_errors_alone(self):
        retry = go_proxy.Retry()
        url = f"{go_proxy.PROXY}/example.test/pkg/@v/v1.2.3.mod"
        delays = []
        response = contextlib.nullcontext(Namespace(status=200))
        with patch.object(go_proxy.urllib.request, "urlopen", return_value=response) as lookup, \
             patch.object(go_proxy.time, "monotonic", side_effect=lambda: sum(delays)), \
             patch.object(go_proxy.time, "sleep", side_effect=delays.append):
            self.assertFalse(retry.wait(f"go: reading {url}: 403 Forbidden"))
            self.assertFalse(retry.wait("go: malformed module path"))
            while retry.wait(f"go: reading {url}: 404 Not Found"):
                pass
        self.assertEqual(delays[:4], [15, 30, 60, 120])
        self.assertEqual(sum(delays), 30 * 60)
        lookup.assert_called_once_with(f"{go_proxy.SUMDB}/lookup/example.test/pkg@v1.2.3", timeout=10)

    def test_tag_writes_receipt_for_the_checked_manifests(self):
        for language in ("rust", "go"):
            with self.subTest(language=language):
                root = self.generate(language)
                (root / "CHANGELOG.md").write_text("## [0.1.0] - 2026-12-04\n\n- Release.\n")
                cfg = config.load(root)
                api = FakeGitHub()
                api.repo = f"bowerbird-si/{cfg.name}"
                args = Namespace(stage="prepare-tag", commit=api.head, target="0.1.0", receipt=self.scratch / workflow.RECEIPT)
                if language == "rust":
                    names, _ = workflow.crates(root, args.target)
                    args.artifacts = self.scratch / "tag-crates"
                    source = self.scratch / "verified"
                    source.mkdir()
                    archive = make_archive(source, names[0])
                    manifest = source / workflow.MANIFEST
                    manifest.write_text(json.dumps({
                        "repo": api.repo, "commit": api.head, "version": args.target, "run_id": "123",
                        "run_attempt": "2", "crates": {archive.name: archive.checksum},
                    }))
                    args.digest = workflow._sha(manifest)
                    modules, artifact = None, "7"
                else:
                    tags = workflow.go_tags(root, args.target, api.repo)
                    args.digest = workflow._module_digest(tags)
                    modules, artifact, names = workflow._module_paths(tags), None, None
                zip_data = io.BytesIO()
                if language == "rust":
                    with zipfile.ZipFile(zip_data, "w") as archive_zip:
                        for path in source.iterdir():
                            archive_zip.write(path, path.name)
                raw = zip_data.getvalue()
                tag_ref = "git/ref/tags/v0.1.0"
                tag_object = "git/tags/" + "b" * 40
                responses = {"git/ref/heads/main": {"object": {"sha": api.head}}}
                writes = []
                delayed_ref = [True]

                def github(path, *, method="GET", body=None):
                    if method == "POST":
                        writes.append(path)
                        if path == "git/tags":
                            responses[tag_object] = {"object": {"type": body["type"], "sha": body["object"]},
                                                     "message": body["message"]}
                            return {"sha": "b" * 40}
                        self.assertEqual(path, "git/refs")
                        responses[tag_ref] = {"object": {"type": "tag", "sha": body["sha"]}}
                    if method == "GET" and path == tag_ref and writes and delayed_ref:
                        delayed_ref.pop()
                        return None
                    return responses.get(path)

                with patch.dict(os.environ, {"GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "2",
                                             "VERIFY_ATTEMPT": "2", "VERIFIED_ARTIFACT": "7",
                                             "VERIFIED_ZIP_DIGEST": hashlib.sha256(raw).hexdigest(),
                                             "RECEIPT_ARTIFACT": "8", "RECEIPT_DIGEST": "d" * 64}, clear=True), \
                     patch.object(workflow, "_candidate", return_value=(cfg, api.head, api.repo)), \
                     patch.object(release_setup, "GitHub", return_value=api), \
                     patch.object(FakeGitHub, "__call__", side_effect=github), \
                     patch.object(api, "download_artifact", create=True,
                                  side_effect=lambda artifact_id, dest, limit: dest.write(raw)) as fetch:
                    with patch.dict(os.environ, {"VERIFY_ATTEMPT": "1"}):
                        with self.assertRaisesRegex(KitError, "same run attempt"):
                            workflow.package_stage(root, args)
                    fetch.assert_not_called()
                    workflow.package_stage(root, args)
                    self.assertEqual(writes, [])
                    self.assertEqual(json.loads(args.receipt.read_text()), workflow._receipt(
                        api.repo, api.head, args.target, "123", "2", artifact, args.digest,
                        crates=names, modules=modules))
                    if language == "rust":
                        self.assertEqual(fetch.call_args.args[0::2], ("7", workflow.MAX_BUNDLE_ZIP))
                    else:
                        fetch.assert_not_called()
                    args.stage = "tag"
                    with patch.object(workflow.time, "sleep") as sleep:
                        workflow.package_stage(root, args)
                    sleep.assert_called_once_with(1)
                    self.assertEqual(writes, ["git/tags", "git/refs"])
                    self.assertEqual(responses[tag_object]["message"],
                                     f"v0.1.0\n\nKit-Release-Receipt: artifact=8 sha256={'d' * 64}")
                    workflow.package_stage(root, args)
                    self.assertEqual(writes, ["git/tags", "git/refs"])
                    with patch.dict(os.environ, {"RECEIPT_ARTIFACT": "9"}):
                        with self.assertRaisesRegex(KitError, "receipt binding differs"):
                            workflow.package_stage(root, args)
                    self.assertEqual(writes, ["git/tags", "git/refs"])

    def test_tag_readback_retries_only_missing_refs_for_thirty_seconds(self):
        tag, head = "v0.1.0", "a" * 40
        binding = ("8", "d" * 64)
        ref = {"object": {"type": "tag", "sha": "b" * 40}}
        annotated = {"object": {"type": "commit", "sha": head},
                     "message": f"Kit-Release-Receipt: artifact=8 sha256={binding[1]}"}
        delays = (1, 2, 4, 8, 15)
        for replies, error, sleeps in (
            ([None, ref, annotated], None, [1]),
            ([None] * 6, "missing verified annotated tag", list(delays)),
            ([{"object": {"type": "commit"}}], "not annotated", []),
            ([ref, dict(annotated, object={"type": "commit", "sha": "c" * 40})], "verified commit", []),
            ([ref, dict(annotated, message=annotated["message"].replace("artifact=8", "artifact=9"))],
             "receipt binding differs", []),
        ):
            with self.subTest(error=error), patch.object(workflow.time, "sleep") as sleep:
                api = Mock(side_effect=replies)
                def read_back():
                    return workflow._tag_receipt(tag, workflow._require_tag(api, tag, head, delays=delays), binding)
                if error:
                    with self.assertRaisesRegex(KitError, error):
                        read_back()
                else:
                    self.assertEqual(read_back(), binding)
                self.assertEqual([call.args[0] for call in sleep.call_args_list], sleeps)
                self.assertEqual(api.call_count, len(replies))

    def test_verified_zip_over_download_cap_is_rejected_before_parsing(self):
        directory = self.scratch / "unpacked"
        api = release_setup.GitHub("bowerbird-si/sample", self.scratch, public=True)
        api.token = "test-token"
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr(workflow.MANIFEST, bytes(300))
        data.seek(0)
        with patch.object(workflow, "MAX_BUNDLE_ZIP", 256), \
             patch.object(release_setup.urllib.request, "urlopen", return_value=data), \
             patch.object(workflow.zipfile, "ZipFile") as unzip:
            with self.assertRaisesRegex(KitError, "download size limit"):
                workflow._download_verified_bundle(api, "7", "a" * 64, directory, ["sample"], "0.1.0")
        unzip.assert_not_called()
        self.assertFalse(directory.exists())

    def test_verified_zip_bomb_is_rejected_before_opening_entries(self):
        directory = self.scratch / "unpacked"
        api = FakeGitHub()
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(workflow.MANIFEST, "{}")
            archive.writestr("sample-0.1.0.crate", bytes(workflow.crate_upload.MAX_CRATE + 1))
        raw = data.getvalue()
        self.assertLess(len(raw), workflow.MAX_BUNDLE_ZIP)
        with patch.object(api, "download_artifact", create=True,
                          side_effect=lambda artifact_id, dest, limit: dest.write(raw)), \
             patch.object(workflow.zipfile.ZipFile, "open") as unzip:
            with self.assertRaisesRegex(KitError, "oversized or non-regular file"):
                workflow._download_verified_bundle(api, "7", hashlib.sha256(raw).hexdigest(),
                                                   directory, ["sample"], "0.1.0")
        unzip.assert_not_called()
        self.assertFalse(directory.exists())

    def test_verified_zip_refuses_compression_without_bounded_reads(self):
        directory = self.scratch / "unpacked"
        api = FakeGitHub()
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_BZIP2) as archive:
            archive.writestr(workflow.MANIFEST, "{}")
            archive.writestr("sample-0.1.0.crate", b"sample")
        raw = data.getvalue()
        with patch.object(api, "download_artifact", create=True,
                          side_effect=lambda artifact_id, dest, limit: dest.write(raw)), \
             patch.object(workflow.zipfile.ZipFile, "open") as unzip:
            with self.assertRaisesRegex(KitError, "unsupported ZIP compression"):
                workflow._download_verified_bundle(api, "7", hashlib.sha256(raw).hexdigest(),
                                                   directory, ["sample"], "0.1.0")
        unzip.assert_not_called()
        self.assertFalse(directory.exists())

    def test_registry_upload_enforces_receipt_and_sanitizes_git_environment(self):
        api = FakeGitHub()
        bundle, archive, digest = self._rust_bundle(api.repo, api.head)
        receipt_path = self.scratch / workflow.RECEIPT
        args = Namespace(commit=api.head, target="0.1.0", artifacts=bundle, digest=digest,
                         receipt=receipt_path, stage="registry")
        record = workflow._receipt(api.repo, api.head, args.target, "123", "2", "7", digest, crates=[archive.name])
        pin = workflow.kit_commit()
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": api.repo, "KIT_SHA": pin, "GITHUB_RUN_ID": "123",
                                     "TAG_ATTEMPT": "2", "VERIFIED_ARTIFACT": "7", "RECEIPT_ARTIFACT": "8",
                                     "RECEIPT_DIGEST": "d" * 64, "CARGO_REGISTRY_TOKEN": "test-token"}), \
             patch.object(workflow, "_dispatch"), patch.object(workflow, "kit_commit", wraps=workflow.kit_commit) as git_pin, \
             patch.object(release_setup, "GitHub", return_value=api), \
             patch.object(workflow, "_require_tag",
                          return_value={"message": f"v0.1.0\n\nKit-Release-Receipt: artifact=8 sha256={'d' * 64}"}), \
             fake_registry([archive], existing=[archive.name]) as (registry, puts, _), \
             patch.object(workflow.crate_upload, "Registry", return_value=registry):
            with self.assertRaisesRegex(KitError, "missing tag receipt"):
                workflow.upload(args)
            receipt_path.write_text(json.dumps(dict(record, artifact_id="42")))
            with self.assertRaisesRegex(KitError, "tag receipt differs"):
                workflow.upload(args)
            self.assertEqual(puts, [])
            receipt_path.write_text(json.dumps(record))
            with patch.dict(os.environ, {"RECEIPT_DIGEST": "a" * 64}):
                with self.assertRaisesRegex(KitError, "receipt binding differs"):
                    workflow.upload(args)
            with patch.object(workflow.crate_upload, "MAX_BUNDLE", 1), \
                 patch.object(workflow.crate_upload.Archive, "load") as load:
                with self.assertRaisesRegex(KitError, "compressed size limit"):
                    workflow.upload(args)
                load.assert_not_called()
            workflow.upload(args)
            self.assertEqual(len(puts), 1)
            self.assertEqual(set(git_pin.call_args.kwargs["env"]), {"PATH"})

    def test_registry_check_downloads_only_the_verified_artifact_ids(self):
        api = FakeGitHub()
        bundle, archive, digest = self._rust_bundle(api.repo, api.head)
        record = workflow._receipt(api.repo, api.head, "0.1.0", "123", "2", "7", digest, crates=[archive.name])
        downloads = {}
        for artifact_id, files in (
            ("7", {path.name: path.read_bytes() for path in bundle.iterdir()}),
            ("8", {workflow.RECEIPT: json.dumps(record)}),
        ):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as artifact_zip:
                for name, contents in files.items():
                    artifact_zip.writestr(name, contents)
            downloads[artifact_id] = data.getvalue()
        binding = hashlib.sha256(downloads["8"]).hexdigest()
        args = Namespace(commit=api.head, target="0.1.0", artifacts=self.scratch / "verified", digest=digest,
                         receipt=self.scratch / "tag-receipt" / workflow.RECEIPT, stage="registry-check")
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": api.repo, "KIT_SHA": "a" * 40, "GITHUB_RUN_ID": "123",
                                     "TAG_ATTEMPT": "2", "VERIFIED_ARTIFACT": "7", "RECEIPT_ARTIFACT": "8",
                                     "RECEIPT_DIGEST": binding,
                                     "VERIFIED_ZIP_DIGEST": hashlib.sha256(downloads["7"]).hexdigest()}), \
             patch.object(workflow, "_dispatch"), patch.object(workflow, "kit_commit", return_value="a" * 40), \
             patch.object(release_setup, "GitHub", return_value=api), \
             patch.object(workflow, "_require_tag", return_value={
                 "message": f"v0.1.0\n\nKit-Release-Receipt: artifact=8 sha256={binding}"}), \
             patch.object(api, "download_artifact", create=True,
                          side_effect=lambda artifact_id, dest, limit: dest.write(downloads[artifact_id])) as fetch, \
             fake_registry([archive], existing=[archive.name]) as (registry, puts, _), \
             patch.object(workflow.crate_upload, "Registry", return_value=registry), \
             patch.object(workflow, "_output") as output:
            workflow.upload(args)
            self.assertEqual([call.args[0::2] for call in fetch.call_args_list],
                             [("8", 2 * workflow.MAX_RELEASE_JSON), ("7", workflow.MAX_BUNDLE_ZIP)])
            output.assert_called_once_with(upload="true")
            self.assertEqual(puts, [])

    def test_bootstrap_token_file_mode(self):
        token = self.scratch / "token"
        token.write_text("test-token\n")
        token.chmod(0o644)
        with self.assertRaisesRegex(KitError, "mode-0600"):
            workflow._read_token(token)
        token.chmod(0o600)
        self.assertEqual(workflow._read_token(token), "test-token")

    def test_actionlint_rendered_release_workflows(self):
        actionlint = shutil.which("actionlint") or Path.home() / ".local/bin/actionlint"
        if not Path(actionlint).is_file():
            self.skipTest("actionlint is unavailable")
        for language in ("rust", "go"):
            with self.subTest(language=language):
                root = self.generate(language)
                labels = Path(__file__).parents[1] / ".github/actionlint.yaml"
                result = subprocess.run([str(actionlint), "-config-file", str(labels),
                                         str(root / oss_check.RELEASE_WORKFLOW)], cwd=root,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_rendered_release_workflows_and_policy_checks(self):
        for language in ("rust", "go"):
            root = self.generate(language)
            cfg = config.load(root)
            path = root / oss_check.RELEASE_WORKFLOW
            original = path.read_text()
            self.assertIn(f"KIT_SHA: {cfg.kit_commit} # kit-v{cfg.kit_version}", original)
            self.assertIn("ref: ${{ needs.verify.outputs.commit }}", original)
            self.assertIn("group: release", original)
            self.assertIn("if: inputs.recover == false\n        uses: actions/attest-build-provenance@", original)
            self.assertIn("if: inputs.recover && steps.prepare.outputs.finalize == 'true'\n"
                          "        uses: actions/attest@", original)
            self.assertIn("predicate-type: https://github.com/bowerbird-si/package-kit/"
                          "attestations/release-recovery/v1", original)
            self.assertNotIn("actions/download-artifact@", original)
            verify_job = original.split("\n  verify:\n", 1)[1].split("\n  tag:\n", 1)[0]
            self.assertIn("    permissions:\n      contents: read\n", verify_job)
            self.assertEqual(verify_job.count("KIT_GITHUB_READ_TOKEN: ${{ github.token }}"), 1)
            self.assertNotIn("GH_TOKEN:", verify_job)
            self.assertNotIn("GITHUB_TOKEN:", verify_job)
            verify_step = verify_job.split("- name: Verify the release\n", 1)[1].split("\n      - name: ", 1)[0]
            self.assertIn("          KIT_GITHUB_READ_TOKEN: ${{ github.token }}\n", verify_step)
            for step in original.split("\n      - name: ")[1:]:
                if "kit/bin/kit" in step:
                    self.assertTrue(
                        "GH_TOKEN:" in step or "KIT_GITHUB_READ_TOKEN:" in step,
                        f"{language} kit step lacks GitHub token:\n{step}",
                    )
            tag_job = original.split("\n  tag:\n", 1)[1]
            positions = [tag_job.index(f'- name: {step["name"]}\n') for step in failed_tag_steps()]
            self.assertEqual(positions, sorted(positions))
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


class ActionsAllowlistTests(unittest.TestCase):
    def test_blocked_actions_are_reported_with_the_exact_line(self):
        import contextlib, io, tempfile
        from pathlib import Path
        from kit.util import KIT_ROOT
        head = git(["rev-parse", "HEAD"], KIT_ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/release.yml").write_text(
                "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@" + "1" * 40 + " # v7\n"
                "      - uses: rust-lang/crates-io-auth-action@" + "6" * 40 + " # v1\n"
                "  b:\n    uses: bowerbird-si/package-kit/.github/workflows/package.yml@" + head + "\n")
            api = FakeGitHub()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertTrue(release_setup.report_actions(api, root, "bowerbird-si/x"))
            api.allowed = {"github_owned_allowed": True, "patterns_allowed": ["Swatinem/rust-cache@*"]}
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertFalse(release_setup.report_actions(api, root, "bowerbird-si/x"))
            self.assertIn("rust-lang/crates-io-auth-action@" + "6" * 40, out.getvalue())
            self.assertNotIn("actions/checkout", out.getvalue())


    def test_actions_inside_the_kit_reusable_workflow_are_checked(self):
        import contextlib, io, tempfile
        from pathlib import Path
        from kit.util import KIT_ROOT
        head = git(["rev-parse", "HEAD"], KIT_ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/ci.yml").write_text(
                "jobs:\n  kit:\n    uses: bowerbird-si/package-kit/.github/workflows/package.yml@" + head + "\n")
            refs = release_setup.workflow_actions(root)
            self.assertTrue(any(ref.startswith("Swatinem/rust-cache@") for ref in refs), refs)
            api = FakeGitHub()
            api.allowed = {"github_owned_allowed": True, "patterns_allowed": []}
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertFalse(release_setup.report_actions(api, root, "bowerbird-si/x"))
            self.assertIn("Swatinem/rust-cache@", out.getvalue())

    def test_kit_workflows_are_read_at_the_pin_only(self):
        import tempfile
        from pathlib import Path
        sha = "3" * 40
        texts = {
            (sha, ".github/workflows/package.yml"):
                "jobs:\n  a:\n    steps:\n      - uses: vendor/outer@" + "4" * 40 + "\n"
                "  b:\n    uses: ./.github/workflows/child.yml\n",
            (sha, ".github/workflows/child.yml"):
                "jobs:\n  c:\n    steps:\n      - uses: vendor/inner@" + "5" * 40 + "\n"
                "  d:\n    uses: ./.github/workflows/missing.yml\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/ci.yml").write_text(
                "jobs:\n  kit:\n    uses: bowerbird-si/package-kit/.github/workflows/package.yml@" + sha + "\n"
                "  local:\n    uses: ./.github/workflows/other.yml\n")
            unverified = []
            with patch.object(release_setup, "_kit_workflow", side_effect=lambda path, at: texts.get((at, path))):
                refs = release_setup.workflow_actions(root, unverified)
            self.assertIn("vendor/outer@" + "4" * 40, refs)
            self.assertIn("vendor/inner@" + "5" * 40, refs)
            self.assertEqual(unverified, ["bowerbird-si/package-kit/.github/workflows/missing.yml@" + sha])

    def test_unreadable_pin_is_unchecked_not_guessed(self):
        import contextlib, io, tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/ci.yml").write_text(
                "jobs:\n  kit:\n    uses: bowerbird-si/package-kit/.github/workflows/package.yml@" + "f" * 40 + "\n")
            unverified = []
            refs = release_setup.workflow_actions(root, unverified)
            self.assertFalse(any(ref.startswith("Swatinem/") for ref in refs), refs)
            self.assertEqual(len(unverified), 1)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertFalse(release_setup.report_actions(FakeGitHub(), root, "bowerbird-si/x"))
            self.assertIn("unchecked", out.getvalue())

class GitHubArtifactDownloadTests(unittest.TestCase):
    URL = "https://api.github.com/repos/example/demo/actions/artifacts/7/zip"

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}))
        self.api = release_setup.GitHub("example/demo", None)
        self.destination = self.enterContext(io.BytesIO())
        self.open_url = self.enterContext(patch.object(release_setup.urllib.request, "urlopen"))
        self.sleep = self.enterContext(patch.object(release_setup, "_sleep"))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def http_error(self, code):
        return urllib.error.HTTPError(self.URL, code, "", {}, io.BytesIO())

    def test_artifact_download_retries_404_and_discards_partial_bytes(self):
        self.destination.write(b"previous contents")
        partial = Mock()
        partial.read.side_effect = [b"incomplete download", self.http_error(404)]
        replies = iter([self.http_error(404), contextlib.nullcontext(partial), io.BytesIO(b"archive")])

        def fetch(request, *, timeout):
            self.assertEqual(self.destination.getvalue(), b"")
            self.assertEqual(self.destination.tell(), 0)
            self.assertEqual(request.full_url, self.URL)
            self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
            redirected = release_setup.urllib.request.HTTPRedirectHandler().redirect_request(
                request, None, 303, "See Other", {}, "https://storage.example/zip")
            self.assertFalse(redirected.has_header("Authorization"))
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        self.open_url.side_effect = fetch
        self.api.download_artifact(7, self.destination, 32)
        self.assertEqual(self.destination.getvalue(), b"archive")
        self.assertEqual(self.open_url.call_count, 3)
        self.assertEqual([call.args for call in self.sleep.call_args_list], [(1,), (2,)])
        self.assertEqual(self.output.getvalue().splitlines(), [
            "could not download GitHub artifact 7: HTTP 404; retrying in 1s",
            "could not download GitHub artifact 7: HTTP 404; retrying in 2s",
        ])

    def test_artifact_download_stops_after_six_404s(self):
        self.open_url.side_effect = [self.http_error(404) for _ in range(6)]
        with self.assertRaisesRegex(KitError, "^could not download GitHub artifact 7: HTTP 404$"):
            self.api.download_artifact(7, self.destination, 32)
        self.assertEqual(self.open_url.call_count, 6)
        self.assertEqual([call.args for call in self.sleep.call_args_list], [(1,), (2,), (4,), (8,), (15,)])

    def test_artifact_download_does_not_retry_500(self):
        self.open_url.side_effect = self.http_error(500)
        with self.assertRaisesRegex(KitError, "^could not download GitHub artifact 7: HTTP 500$"):
            self.api.download_artifact(7, self.destination, 32)
        self.open_url.assert_called_once()
        self.sleep.assert_not_called()

    def test_artifact_download_enforces_size_limit_after_retry(self):
        self.open_url.side_effect = [self.http_error(404), io.BytesIO(b"archive")]
        with self.assertRaisesRegex(KitError, "GitHub release artifact exceeds the download size limit"):
            self.api.download_artifact(7, self.destination, 6)
        self.assertEqual(self.open_url.call_count, 2)
        self.sleep.assert_called_once_with(1)
        self.assertEqual(self.destination.getvalue(), b"")


class GitHubReadTests(unittest.TestCase):
    URL = "https://api.github.com/repos/bowerbird-si/x/environments/release"

    def setUp(self):
        patcher = patch.object(util, "_read_token", "")
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def http_error(code, message, **headers):
        body = io.BytesIO(json.dumps({"message": message}).encode())
        return urllib.error.HTTPError(GitHubReadTests.URL, code, "", headers, body)

    def test_read_token_leaves_the_environment(self):
        with patch.dict(os.environ, {util.READ_TOKEN_ENV: "read-token"}):
            self.assertEqual(util.claim_read_token(), "read-token")
            self.assertNotIn(util.READ_TOKEN_ENV, os.environ)
            self.assertEqual(release_setup.GitHub("bowerbird-si/x", None, public=True).read_token, "read-token")
            child = subprocess.run([sys.executable, "-c",
                                    "import os, sys; sys.exit(sys.argv[1] in os.environ)", util.READ_TOKEN_ENV])
            self.assertEqual(child.returncode, 0)

    def test_release_asset_upload_uses_in_process_api_by_release_id(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "asset with space.tar.gz"
            path.write_bytes(b"archive")

            def upload(request, *, timeout):
                self.assertEqual(request.full_url, "https://uploads.github.com/repos/example/demo/"
                                                   "releases/7/assets?name=asset%20with%20space.tar.gz")
                self.assertEqual(request.get_method(), "POST")
                self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
                self.assertNotIn("Authorization", request.headers)
                self.assertEqual(request.get_header("Content-length"), "7")
                self.assertEqual(request.data.read(), b"archive")
                return contextlib.nullcontext()

            with patch.dict(os.environ, {"GH_TOKEN": "test-token", "GITHUB_TOKEN": ""}), \
                 patch.object(release_setup.urllib.request, "urlopen", side_effect=upload) as request, \
                 patch.object(release_setup.subprocess, "run") as process:
                release_setup.GitHub("example/demo", None).upload_release_asset(7, path)
                request.assert_called_once()
                process.assert_not_called()

    def test_rate_limited_read_retries_then_succeeds(self):
        replies = [self.http_error(403, "API rate limit exceeded", **{"x-ratelimit-remaining": "0",
                                                                       "x-ratelimit-reset": "0"}),
                   b'{"name": "release"}']

        def fetch(request, timeout):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            stream = io.BytesIO(reply)
            stream.status = 200
            return contextlib.nullcontext(stream)

        delays = []
        with patch.object(release_setup.urllib.request, "urlopen", side_effect=fetch), \
             patch.object(release_setup, "_sleep", side_effect=delays.append), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(release_setup.request_json(self.URL), {"name": "release"})
        self.assertEqual(delays, [1])
        self.assertIn("API rate limit exceeded (rate limit remaining 0)", out.getvalue())

    def test_rate_limit_error_names_the_cause_after_retries(self):
        error = lambda request, timeout: (_ for _ in ()).throw(
            self.http_error(403, "API rate limit exceeded", **{"retry-after": "5"}))
        with patch.object(release_setup.urllib.request, "urlopen", side_effect=error), \
             patch.object(release_setup, "_sleep") as sleep, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(KitError, "HTTP 403: API rate limit exceeded"):
                release_setup.request_json(self.URL)
        self.assertEqual(sleep.call_count, release_setup.RATE_LIMIT_RETRIES)

    def test_writes_are_never_retried(self):
        error = lambda request, timeout: (_ for _ in ()).throw(
            self.http_error(403, "API rate limit exceeded", **{"x-ratelimit-remaining": "0"}))
        with patch.object(release_setup.urllib.request, "urlopen", side_effect=error), \
             patch.object(release_setup, "_sleep") as sleep:
            with self.assertRaises(release_setup.HTTPStatusError):
                release_setup.request_json(self.URL, method="PUT", body={}, token="t")
        sleep.assert_not_called()

    def test_attestation_list_treats_only_first_page_404_as_empty(self):
        api = release_setup.GitHub("bowerbird-si/sample", None, public=True)
        endpoint = "attestations/sha256:" + "a" * 64
        with patch.object(release_setup.urllib.request, "urlopen",
                          side_effect=self.http_error(404, "Not Found")):
            self.assertEqual(list(api.pages(endpoint, "attestations", allow_missing_first_page=True)), [])
            with self.assertRaisesRegex(KitError, "could not list releases"):
                list(api.pages("releases"))
        with patch.object(release_setup, "request_json", side_effect=[{"attestations": [{}] * 100}, None]):
            with self.assertRaisesRegex(KitError, "could not list attestations"):
                list(api.pages(endpoint, "attestations", allow_missing_first_page=True))
        with patch.object(release_setup.urllib.request, "urlopen",
                          side_effect=self.http_error(403, "Forbidden")):
            with self.assertRaisesRegex(KitError, "HTTP 403"):
                list(api.pages(endpoint, "attestations", allow_missing_first_page=True))

    def test_public_read_uses_anonymous_api_when_available(self):
        stream = io.BytesIO(b'{"name": "release"}')
        stream.status = 200
        with patch.dict(os.environ, {}, clear=True), \
             patch.object(release_setup.urllib.request, "urlopen", return_value=stream) as fetch, \
             patch.object(release_setup, "run") as run:
            self.assertEqual(release_setup.GitHub("bowerbird-si/x", None, public=True)("environments/release"),
                             {"name": "release"})
        self.assertIsNone(fetch.call_args.args[0].get_header("Authorization"))
        run.assert_not_called()

    def test_public_read_tries_gh_before_sleeping_on_anonymous_rate_limit(self):
        env = {"PATH": "/usr/bin:/bin"}
        for code in (403, 429):
            with self.subTest(code=code), patch.dict(os.environ, {}, clear=True), \
                 patch.object(release_setup.urllib.request, "urlopen",
                              side_effect=self.http_error(code, "API rate limit exceeded")) as fetch, \
                 patch.object(release_setup, "_sleep") as sleep, \
                 patch.object(release_setup, "run", return_value=subprocess.CompletedProcess(
                     [], 0, '{"name": "release"}', "")) as run:
                api = release_setup.GitHub("bowerbird-si/x", None, public=True, child_env=env)
                self.assertEqual(api("environments/release"), {"name": "release"})
                fetch.assert_called_once()
                self.assertIsNone(fetch.call_args.args[0].get_header("Authorization"))
                run.assert_called_once_with(
                    ["gh", "api", "repos/bowerbird-si/x/environments/release", "--method", "GET",
                     "--hostname", "github.com"], None, env=env, capture=True, check=False, inherit_env=False)
                sleep.assert_not_called()

    def test_public_read_keeps_anonymous_retries_when_gh_is_unavailable(self):
        def rate_limited(request, timeout):
            raise self.http_error(403, "API rate limit exceeded", **{"retry-after": "5"})

        for gh_error in (FileNotFoundError("gh"), None):
            with self.subTest(gh_missing=gh_error is not None), patch.dict(os.environ, {}, clear=True), \
                 patch.object(release_setup.urllib.request, "urlopen", side_effect=rate_limited), \
                 patch.object(release_setup, "_sleep") as sleep, contextlib.redirect_stdout(io.StringIO()), \
                 patch.object(release_setup, "run", side_effect=gh_error, return_value=subprocess.CompletedProcess(
                     [], 4, "", "not logged in")) as run:
                with self.assertRaisesRegex(release_setup.HTTPStatusError,
                                            r"HTTP 403: API rate limit exceeded.*gh auth login") as caught:
                    release_setup.GitHub("bowerbird-si/x", None, public=True)("environments/release")
                self.assertTrue(caught.exception.rate_limited)
                run.assert_called_once()
                self.assertEqual(sleep.call_count, release_setup.RATE_LIMIT_RETRIES)

    def test_public_read_uses_configured_token_without_gh(self):
        for name in (util.READ_TOKEN_ENV, "GITHUB_TOKEN", "GH_TOKEN"):
            stream = io.BytesIO(b'{"name": "release"}')
            stream.status = 200
            with self.subTest(name=name), patch.dict(os.environ, {name: "test-token"}, clear=True), \
                 patch.object(util, "_read_token", ""), \
                 patch.object(release_setup.urllib.request, "urlopen", return_value=stream) as fetch, \
                 patch.object(release_setup, "run") as run:
                self.assertEqual(release_setup.GitHub("bowerbird-si/x", None, public=True)("environments/release"),
                                 {"name": "release"})
                fetch.assert_called_once()
                self.assertEqual(fetch.call_args.args[0].get_header("Authorization"), "Bearer test-token")
                run.assert_not_called()

    def test_public_read_falls_back_to_anonymous_when_the_token_lacks_access(self):
        calls = []

        def github(url, *, method, body, token):
            calls.append(token)
            if token:
                raise release_setup.HTTPStatusError(f"GET {url}: HTTP 403", 403, False)
            return {"name": "release"}

        with patch.dict(os.environ, {util.READ_TOKEN_ENV: "read-token"}), \
             patch.object(release_setup, "request_json", side_effect=github):
            api = release_setup.GitHub("bowerbird-si/x", None, public=True)
            self.assertEqual(api("environments/release"), {"name": "release"})
            self.assertIsNone(api.token)
        self.assertEqual(calls, ["read-token", None])

    def test_public_read_does_not_retry_anonymously_when_rate_limited(self):
        def github(url, *, method, body, token):
            raise release_setup.HTTPStatusError(f"GET {url}: HTTP 403", 403, True)

        with patch.dict(os.environ, {util.READ_TOKEN_ENV: "read-token"}), \
             patch.object(release_setup, "request_json", side_effect=github) as api_call:
            with self.assertRaisesRegex(KitError, "HTTP 403"):
                release_setup.GitHub("bowerbird-si/x", None, public=True)("environments/release")
        api_call.assert_called_once()


class TaggedGoToolchainTests(unittest.TestCase):
    def test_hashes_with_a_toolchain_new_enough_for_the_tag(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        real_run = go_proxy.run
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            git(["init", "-q"], root)
            (root / "go.mod").write_text("module example.com/demo\n\ngo 1.24\n")
            (root / "sub").mkdir()
            (root / "sub" / "go.mod").write_text("module example.com/demo/sub\n\ngo 1.27\n\ntoolchain go1.27.4\n")
            git(["add", "-A"], root)
            git(["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "init"], root)
            commit = git(["rev-parse", "HEAD"], root)
            goroot = Path(tmp) / "go1.27.4"
            (goroot / "bin").mkdir(parents=True)
            (goroot / "bin" / "go").write_text("")
            calls = []

            def fake_run(cmd, cwd, env=None, **kwargs):
                if cmd[0] != "go":
                    return real_run(cmd, cwd, env=env, **kwargs)
                calls.append((cmd, (env or {}).get("GOTOOLCHAIN")))
                if cmd[1:] == ["env", "GOVERSION"]:
                    return SimpleNamespace(stdout="go1.24.4\n", returncode=0)
                return SimpleNamespace(stdout=f"{goroot}\n", returncode=0)

            with patch.object(go_proxy, "run", side_effect=fake_run), contextlib.redirect_stdout(io.StringIO()):
                binary = go_proxy._tagged_go(root, commit, Path(tmp), {"GOTOOLCHAIN": "local"})
            self.assertEqual(binary, str(goroot / "bin" / "go"))
            self.assertIn((["go", "env", "GOROOT"], "go1.27.4"), calls)
            with patch.object(go_proxy, "run", side_effect=lambda cmd, cwd, env=None, **kw: (
                    SimpleNamespace(stdout="go1.28.0\n", returncode=0) if cmd[0] == "go"
                    else real_run(cmd, cwd, env=env, **kw))):
                self.assertEqual(go_proxy._tagged_go(root, commit, Path(tmp), {"GOTOOLCHAIN": "local"}), "go")
