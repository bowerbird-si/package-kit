import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from argparse import Namespace
from pathlib import Path
from unittest.mock import call, patch

from kit import ci, config, go_proxy, new
from kit.util import KIT_ROOT, KitError, git


class GeneratedTestCase(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        quiet = contextlib.redirect_stdout(io.StringIO())
        self.enterContext(quiet)
        self.enterContext(patch.dict(os.environ, {"CI": "", "GITHUB_EVENT_NAME": "", "GITHUB_ACTIONS": ""}))

    def generate(self, language="go", kind="original"):
        root = self.scratch / language
        args = Namespace(
            name=f"laravel-{language}-demo", lang=language, kind=kind,
            upstream="mews/captcha@3.5.1" if kind == "port" else None,
            slug=None, description="A sample package.", dir=str(root),
            security_sensitive=False, no_laravel=False,
        )
        with patch.object(new, "packagist", return_value={"commit": "a" * 40, "license": "MIT",
                                                             "license_text": "MIT License\n\nCopyright (c) Upstream Authors\n\nPermission is hereby granted, free of charge, to any person obtaining a copy of this software, to deal in the Software without restriction."}):
            self.assertEqual(new.main(args), 0)
        return root

    def commit(self, root, message):
        git(["add", "-A"], root)
        with patch.dict(os.environ, {
            "GIT_AUTHOR_NAME": "Bowerbird SI", "GIT_COMMITTER_NAME": "Bowerbird SI",
            "GIT_AUTHOR_EMAIL": "unused", "GIT_COMMITTER_EMAIL": "unused",
        }):
            git(["commit", "-qm", message], root)


class CITests(GeneratedTestCase):
    def test_test_process_does_not_inherit_the_read_token(self):
        root = self.generate("rust")
        # Exercise the real CLI and subprocess path without requiring a Rust toolchain.
        cargo = self.scratch / "cargo"
        cargo.write_text(
            "#!/bin/sh\n"
            '[ "$1" = test ] || exit 1\n'
            '[ -z "${KIT_GITHUB_READ_TOKEN+x}${GH_TOKEN+x}${GITHUB_TOKEN+x}" ] || exit 1\n'
            'printf "package test ran without a GitHub token\\n"\n'
        )
        cargo.chmod(0o755)
        env = {key: value for key, value in os.environ.items() if key not in {"GH_TOKEN", "GITHUB_TOKEN"}}
        env.update(PATH=f"{self.scratch}{os.pathsep}{os.defpath}", KIT_GITHUB_READ_TOKEN="test-read-token")
        result = subprocess.run([sys.executable, "-I", str(KIT_ROOT / "bin/kit"),
                                 "--root", str(root), "ci", "test"],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("package test ran without a GitHub token\n", result.stdout)

    def exclude_386(self, root, value):
        path = root / "kit.toml"
        path.write_text(path.read_text().replace("[ci]\n", f"[ci]\ntest_386_exclude = {value}\n", 1))

    def test_list_rust_port_and_go_original(self):
        for language, kind, expected, absent in [
            ("rust", "port", ["clippy", "msrv", "deny", "parity"], ["gofmt", "minimum", "modzip", "test-386"]),
            ("go", "original", ["gofmt", "minimum", "modzip", "staticcheck", "test-386"], ["clippy", "parity"]),
        ]:
            with self.subTest(language=language):
                root = self.generate(language, kind)
                with patch.object(ci, "run") as run, contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(ci.main(root, [], list_only=True), 0)
                names = [line.split()[0] for line in output.getvalue().splitlines()]
                self.assertTrue(set(expected + ["readme", "oss-check"]) <= set(names))
                self.assertTrue(set(absent).isdisjoint(names))
                run.assert_not_called()

    def test_modzip_accepts_configured_skip(self):
        root = self.generate()
        with (root / "kit.toml").open("a") as file:
            file.write('modzip = "This test covers explicit project skips."\n')
        with patch.object(ci, "_go_modzip") as check, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(ci.main(root, ["modzip"], list_only=False), 0)
        check.assert_not_called()
        self.assertIn("SKIP  modzip", output.getvalue())

    def test_go_test_386_runs_on_x86(self):
        root = self.generate()
        for arch in ("amd64", "386"):
            with self.subTest(arch=arch), patch.object(ci, "run") as run:
                run.return_value.stdout = f"{arch}\n"
                self.assertEqual(ci.main(root, ["test-386"], list_only=False), 0)
                self.assertEqual(run.call_args_list, [
                    call(["go", "env", "GOHOSTARCH"], root, capture=True),
                    call(["go", "test", "./..."], root, env={"GOARCH": "386", "CGO_ENABLED": "0"}),
                ])

    def test_go_test_386_vets_on_arm64_without_running_tests(self):
        root = self.generate()
        with patch.object(ci, "run") as run, contextlib.redirect_stdout(io.StringIO()) as output:
            run.return_value.stdout = "arm64\n"
            self.assertEqual(ci.main(root, ["test-386"], list_only=False), 0)
        self.assertEqual(run.call_args_list, [
            call(["go", "env", "GOHOSTARCH"], root, capture=True),
            call(["go", "vet", "./..."], root, env={"GOARCH": "386", "CGO_ENABLED": "0"}),
        ])
        self.assertIn("SKIP  test-386", output.getvalue())
        self.assertIn("The 386 tests run on x86 hosts and in CI.", output.getvalue())

    def test_test_386_exclude_validates_go_patterns(self):
        root = self.generate()
        settings = (root / "kit.toml").read_text()
        self.assertIn('# test_386_exclude = ["./pagination/..."]', settings)
        cases = [
            ('"./adapter"', "must be a list"),
            ('[1]', "must be a str"),
            ('["adapter"]', "module-relative"),
            ('["/adapter"]', "module-relative"),
            ('["C:/adapter"]', "module-relative"),
            ('[".//adapter"]', "module-relative"),
            ('["./"]', "module-relative"),
            ('["./a/../adapter"]', "module-relative"),
            ('["./a/.../adapter"]', "module-relative"),
            ('["./adapter..."]', "module-relative"),
            ('["./adapter", "./adapter"]', "duplicate pattern"),
        ]
        for value, error in cases:
            with self.subTest(value=value):
                (root / "kit.toml").write_text(settings)
                self.exclude_386(root, value)
                with self.assertRaisesRegex(KitError, f"test_386_exclude.*{error}"):
                    config.load(root)

    def test_test_386_exclude_is_go_only(self):
        root = self.generate("rust")
        self.assertNotIn("test_386_exclude", (root / "kit.toml").read_text())
        self.exclude_386(root, "[]")
        with self.assertRaisesRegex(KitError, "test_386_exclude is only for Go packages"):
            config.load(root)

    def test_go_test_386_excludes_packages_on_x86_and_arm64(self):
        root = self.generate()
        self.exclude_386(root, '["./pagination/...", "./adapter"]')
        for arch, command, status in (("amd64", "test", "PASS"), ("arm64", "vet", "SKIP")):
            with self.subTest(arch=arch), patch.object(ci, "run") as run, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                run.side_effect = [
                    subprocess.CompletedProcess([], 0, stdout) for stdout in (
                        f"{arch}\n",
                        "example.test/mod\nexample.test/mod/adapter\nexample.test/mod/pagination\n"
                        "example.test/mod/pagination/internal\nexample.test/mod/other\n",
                        "example.test/mod/pagination\nexample.test/mod/pagination/internal\n",
                        "example.test/mod/adapter\n",
                        "",
                    )
                ]
                self.assertEqual(ci.main(root, ["test-386"], list_only=False), 0)
                host_env = {"GOARCH": arch}
                self.assertEqual(run.call_args_list, [
                    call(["go", "env", "GOHOSTARCH"], root, capture=True),
                    call(["go", "list", "./..."], root, env=host_env, capture=True),
                    call(["go", "list", "-e", "./pagination/..."], root, env=host_env, capture=True),
                    call(["go", "list", "-e", "./adapter"], root, env=host_env, capture=True),
                    call(["go", command, "example.test/mod", "example.test/mod/other"], root,
                         env={"GOARCH": "386", "CGO_ENABLED": "0"}),
                ])
                self.assertIn(
                    "Excluded from test-386: example.test/mod/adapter, example.test/mod/pagination, "
                    "example.test/mod/pagination/internal", output.getvalue())
                self.assertIn(f"{status}  test-386", output.getvalue())

    def test_go_test_386_rejects_stale_patterns_and_excluding_everything(self):
        root = self.generate()
        settings = (root / "kit.toml").read_text()
        for pattern, matches, error in [
            ("./missing", "./missing\n", "test_386_exclude ./missing matches no package; remove it"),
            ("./missing/...", "", "test_386_exclude ./missing/... matches no package; remove it"),
            ("./...", "example.test/mod\n", "use [ci.skip] test-386 instead"),
        ]:
            with self.subTest(pattern=pattern), patch.object(ci, "run") as run, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                (root / "kit.toml").write_text(settings)
                self.exclude_386(root, json.dumps([pattern]))
                run.side_effect = [
                    subprocess.CompletedProcess([], 0, stdout)
                    for stdout in ("amd64\n", "example.test/mod\n", matches)
                ]
                self.assertEqual(ci.main(root, ["test-386"], list_only=False), 1)
                self.assertIn(error, output.getvalue())
                self.assertEqual(run.call_count, 3)

    def test_go_test_386_accepts_configured_skip(self):
        root = self.generate()
        self.exclude_386(root, '["./missing"]')
        with (root / "kit.toml").open("a") as file:
            file.write('test-386 = "A dependency does not build for 386."\n')
        with patch.object(ci, "run") as run, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(ci.main(root, ["test-386"], list_only=False), 0)
        run.assert_not_called()
        self.assertIn("SKIP  test-386", output.getvalue())
        self.assertIn("A dependency does not build for 386.", output.getvalue())

    def test_skip_reason_and_continue_after_failure(self):
        root = self.generate()
        config = root / "kit.toml"
        with config.open("a") as file:
            file.write('vet = "This test covers explicit project skips."\n')
        with patch.object(ci, "_gofmt", side_effect=KitError("formatting failed")), \
             patch.object(ci, "_go_examples") as examples, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(ci.main(root, ["gofmt", "vet", "examples"], list_only=False), 1)
        examples.assert_called_once_with(root)
        self.assertIn("SKIP: This test covers explicit project skips.", output.getvalue())
        self.assertIn("FAIL  gofmt", output.getvalue())
        self.assertIn("PASS  examples", output.getvalue())

    def test_unknown_skip_is_rejected(self):
        root = self.generate()
        with (root / "kit.toml").open("a") as file:
            file.write('typo = "This name should be rejected."\n')
        with self.assertRaisesRegex(KitError, "unknown CI steps.*typo"):
            ci.main(root, [], list_only=True)

    def test_event_range_for_push_and_pr(self):
        event = self.scratch / "event.json"
        start, end = "a" * 40, "b" * 40
        cases = [
            ("push", {"before": start, "after": end}, f"{start}..{end}"),
            ("push", {"before": "0" * 40, "after": end}, None),
            ("pull_request", {"pull_request": {"base": {"sha": start}, "head": {"sha": end}}}, f"{start}..{end}"),
            ("workflow_dispatch", {}, None),
        ]
        for name, payload, expected in cases:
            with self.subTest(event=name, payload=payload):
                event.write_text(json.dumps(payload))
                with patch.dict(os.environ, {"GITHUB_EVENT_PATH": str(event), "GITHUB_EVENT_NAME": name}):
                    self.assertEqual(ci.event_range(), expected)

    def test_service_url_and_cleanup_after_failed_step(self):
        root = self.generate()
        cfg = root / "kit.toml"
        cfg.write_text(cfg.read_text().replace('services = []', 'services = ["redis"]')
                       .replace('[ci.env]', '[ci.env]\nTEST_URL = "{redis_url}/1"'))

        def command(args, _root, **kwargs):
            stdout = {"run": "container-id\n", "port": "127.0.0.1:32888\n"}.get(args[1], "")
            return subprocess.CompletedProcess(args, 0, stdout, "")

        def failing_test(_root):
            self.assertEqual(os.environ["redis_url"], "redis://127.0.0.1:32888")
            self.assertEqual(os.environ["TEST_URL"], "redis://127.0.0.1:32888/1")
            raise KitError("the check failed")

        with patch.dict(os.environ, {"CI": "true"}), \
             patch.object(ci, "run", side_effect=command) as run, \
             patch.object(ci, "_go_examples", side_effect=failing_test):
            self.assertEqual(ci.main(root, ["examples"], list_only=False), 1)
        calls = [call.args[0] for call in run.call_args_list]
        self.assertIn("@sha256:", calls[0][-1])
        self.assertEqual(calls[-1], ["docker", "rm", "-f", "container-id"])
        self.assertNotIn("TEST_URL", os.environ)

    def test_gorelease_reports_zero_major_breaks_without_failing(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.1.0"], root)
        report = "# example.test/mod\n## incompatible changes\nExample: removed\n"
        with patch.object(go_proxy, "base_refusal", return_value=None), \
             patch.object(ci, "_go_tool", return_value=subprocess.CompletedProcess([], 0, report, "")):
            self.assertEqual(ci.required_bump(root), "minor")

    def test_gorelease_accepts_a_release_tag_that_lands_during_the_push_run(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.1.0"], root)
        summary = ("# summary\nCannot suggest a release version.\nCan only suggest a release version when compared "
                   "against the most recent version of this major: v0.2.0.\n")
        cases = (("push", summary, "patch"), ("workflow_dispatch", summary, None),
                 ("push", "# diagnostics\nbroken\n" + summary, None), ("push", "", None))
        for event, report, bump in cases:
            with self.subTest(event=event, report=report), \
                 patch.dict(os.environ, {"GITHUB_EVENT_NAME": event}), \
                 patch.object(go_proxy, "base_refusal", return_value=None), \
                 patch.object(ci, "_go_tool", return_value=subprocess.CompletedProcess([], 1, report, "")):
                if bump:
                    self.assertEqual(ci.required_bump(root), bump)
                else:
                    with self.assertRaisesRegex(KitError, "could not complete the comparison"):
                        ci.required_bump(root)

    def test_go_support_line_semver(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.2.0"], root)
        (root / "next.go").write_text("package demo\n")
        self.commit(root, "feat: next minor")
        git(["tag", "v0.3.0"], root)
        git(["checkout", "--detach", "v0.2.0"], root)
        changelog = root / "CHANGELOG.md"
        summary = ("Can only suggest a release version when compared against the most recent "
                   "version of this major: v0.3.0.\n")
        result = subprocess.CompletedProcess([], 1, summary, "")
        with patch.object(go_proxy, "base_refusal", return_value=None), \
             patch.object(ci, "_go_tool", return_value=result):
            changelog.write_text("## [0.3.1] - 2026-12-30\n")
            with self.assertRaisesRegex(KitError, "could not complete"):
                ci._semver(root)
            changelog.write_text("## [0.2.1] - 2026-12-30\n")
            for event in ("", "pull_request"):
                with patch.dict(os.environ, {"GITHUB_EVENT_NAME": event}):
                    result.stdout = "## compatible changes\n" + summary
                    ci._semver(root)
                    result.stdout = "## incompatible changes\n" + summary
                    with self.assertRaisesRegex(KitError, "requires a minor bump"):
                        ci._semver(root)

    def test_unavailable_semver_report_is_advisory_only_on_prs(self):
        root = self.generate()
        with patch.object(ci, "required_bump", side_effect=KitError("baseline unavailable")):
            with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "pull_request"}):
                self.assertEqual(ci.main(root, ["semver"], list_only=False), 0)
            self.assertEqual(ci.main(root, ["semver"], list_only=False), 1)


class GoBaselineTests(GeneratedTestCase):
    module_path = "github.com/bowerbird-si/laravel-go-demo"
    success = subprocess.CompletedProcess([], 0, "", "")

    def retract(self, root, module, directives):
        manifest = module / "go.mod"
        manifest.write_text(manifest.read_text() + "\n" + directives + "\n")
        self.commit(root, "fix: retract a release")

    def test_retracted_bad_tag_uses_first_release_path(self):
        root = self.generate()
        manifest = root / "go.mod"
        fixed = manifest.read_text()
        manifest.write_text(fixed.replace(self.module_path, self.module_path + "/wrong"))
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.1.0"], root)
        manifest.write_text(fixed)
        self.retract(root, root, "retract v0.1.0")
        # Only the committed go.mod describes the release candidate.
        manifest.write_text(fixed)
        with patch.object(ci, "_go_tool") as compare, patch.object(go_proxy, "run") as download, \
             patch.object(go_proxy, "Retry") as propagation, patch.object(go_proxy.time, "sleep") as sleep, \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertIsNone(ci.required_bump(root, exclude_version="0.1.1"))
        compare.assert_not_called()
        download.assert_not_called()
        propagation.assert_not_called()
        sleep.assert_not_called()
        self.assertIn("first release: no baseline", out.getvalue())

    def test_retracted_newest_tag_uses_older_base(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.1.0"], root)
        git(["tag", "v0.1.1"], root)
        self.retract(root, root, "retract v0.1.1 // Contains an unusable release.")
        with patch.object(go_proxy, "run", return_value=self.success) as download, \
             patch.object(ci, "_go_tool", return_value=self.success) as compare:
            self.assertEqual(ci.required_bump(root), "patch")
        self.assertEqual(download.call_args.args[0][-1], f"{self.module_path}@v0.1.0")
        self.assertEqual(download.call_count, 1)
        compare.assert_called_once_with(ci.GORELEASE, root, "-base=v0.1.0", capture=True)

    def test_permanently_refused_base_falls_back_with_proxy_message(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.1.0"], root)
        git(["tag", "v0.1.1"], root)
        url = f"{go_proxy.PROXY}/{self.module_path}/@v/v0.1.1.zip"
        for reason in (
            f"{url}: 410 Gone",
            f"{url}: 404 Not Found\nnot found: malformed module path",
            f"{url}: 404 Not Found\nnot found: invalid version",
            f"{url}: 404 Not Found\nnot found: zip contains invalid files",
            f"{url}: 404 Not Found\nnot found: {self.module_path}@v0.1.1: unknown revision",
            f"verifying {self.module_path}@v0.1.1: checksum mismatch",
        ):
            with self.subTest(reason=reason):
                refusal = subprocess.CompletedProcess([], 1, json.dumps({"Error": reason}), "")
                with patch.object(go_proxy, "run", side_effect=[refusal, self.success]) as download, \
                     patch.object(ci, "_go_tool", return_value=self.success) as compare, \
                     patch.object(go_proxy.time, "sleep") as sleep, \
                     contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(ci.required_bump(root), "patch")
                self.assertEqual([entry.args[0][-1] for entry in download.call_args_list],
                                 [f"{self.module_path}@v0.1.1", f"{self.module_path}@v0.1.0"])
                compare.assert_called_once_with(ci.GORELEASE, root, "-base=v0.1.0", capture=True)
                sleep.assert_not_called()
                self.assertIn("skipping Go base v0.1.1", out.getvalue())
                self.assertIn(reason, out.getvalue())

    def test_plain_zip_404_gets_a_short_retry(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.1.0"], root)
        url = f"{go_proxy.PROXY}/{self.module_path}/@v/v0.1.0.zip"
        miss = subprocess.CompletedProcess([], 1, json.dumps({"Error": f"{url}: 404 Not Found"}), "")
        with patch.object(go_proxy, "run", side_effect=[miss, self.success]) as download, \
             patch.object(go_proxy.time, "sleep") as sleep, \
             patch.object(ci, "_go_tool", return_value=self.success):
            self.assertEqual(ci.required_bump(root), "patch")
        self.assertEqual(download.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_network_outage_fails_with_the_download_error(self):
        root = self.generate()
        self.commit(root, "chore: scaffold")
        git(["tag", "v0.1.0"], root)
        git(["tag", "v0.1.1"], root)
        for error in (subprocess.CompletedProcess([], 1, "", "dial tcp: connection refused"),
                      subprocess.TimeoutExpired(["go", "mod", "download"], 30)):
            with self.subTest(error=error):
                outcome = {"side_effect": error} if isinstance(error, Exception) else {"return_value": error}
                with patch.object(go_proxy, "run", **outcome) as download, \
                     patch.object(go_proxy.time, "sleep") as sleep, patch.object(ci, "_go_tool") as compare:
                    with self.assertRaisesRegex(KitError, "connection refused|timed out"):
                        ci.required_bump(root)
                self.assertEqual(download.call_count, 3)
                for entry in download.call_args_list:
                    self.assertEqual(entry.args[0][-1], f"{self.module_path}@v0.1.1")
                    self.assertLessEqual(entry.kwargs["timeout"], 30)
                self.assertEqual(sleep.call_args_list, [call(2), call(4)])
                compare.assert_not_called()

    def test_retract_parses_intervals_blocks_and_comments(self):
        manifest = """
module example.test/module
// retract [v0.0.0, v2.0.0]
retract [v0.1.0, v0.2.0] // including both endpoints
retract(
    v0.3.0
    // v0.4.0
    ["v0.5.0-rc.1", v0.6.0-rc.1] // does not include v0.6.0
)
"""
        retractions = ci._go_retractions(manifest)
        for version in ("v0.1.0", "v0.1.5", "v0.2.0", "v0.3.0", "v0.5.0"):
            self.assertTrue(any(low <= ci._go_version_key(version) <= high for low, high in retractions), version)
        for version in ("v0.0.9", "v0.2.1", "v0.4.0", "v0.6.0"):
            self.assertFalse(any(low <= ci._go_version_key(version) <= high for low, high in retractions), version)

    def test_nested_major_version_module_uses_its_own_retractions(self):
        root = self.generate()
        (root / "go.mod").write_text(f"module {self.module_path}/v2\n")
        nested = root / "adapter" / "v2"
        nested.mkdir(parents=True)
        nested_path = f"{self.module_path}/adapter/v2"
        (nested / "go.mod").write_text(f"module {nested_path}\n")
        self.commit(root, "chore: scaffold")
        for tag in ("v2.0.0", "v2.1.0", "adapter/v2.0.0", "adapter/v2.1.0"):
            git(["tag", tag], root)
        self.retract(root, nested, "retract v2.1.0")
        with patch.object(go_proxy, "run", return_value=self.success) as download, \
             patch.object(ci, "_go_tool", return_value=self.success) as compare:
            self.assertEqual(ci.required_bump(root), "patch")
        self.assertCountEqual([entry.args[0][-1] for entry in download.call_args_list],
                              [f"{self.module_path}/v2@v2.1.0", f"{nested_path}@v2.0.0"])
        self.assertCountEqual(compare.call_args_list, [
            call(ci.GORELEASE, root, "-base=v2.1.0", capture=True),
            call(ci.GORELEASE, nested, "-base=v2.0.0", capture=True),
        ])


@unittest.skipUnless(shutil.which("go"), "a Go toolchain is required to build the module zip")
class GoModzipTests(GeneratedTestCase):
    module = "github.com/bowerbird-si/laravel-go-demo"

    def go_repo(self):
        root = self.generate()
        (root / "go.mod").write_text(f"module {self.module}\n\ngo 1.21\n")
        self.commit(root, "chore: scaffold")
        return root

    def check_modzip(self, root, status):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = ci.main(root, ["modzip"], list_only=False)
        self.assertEqual(result, status, output.getvalue())
        return output.getvalue()

    def bad_fixture(self, directory):
        path = directory / "testdata" / "trailing.dot."
        path.parent.mkdir(exist_ok=True)
        path.write_text("fixture\n")
        return path

    def test_clean_commit_passes_in_shallow_checkout(self):
        root = self.go_repo()
        clone = self.scratch / "shallow"
        git(["clone", "--depth=1", root.as_uri(), str(clone)], root)
        self.assertEqual(git(["rev-parse", "--is-shallow-repository"], clone), "true")
        self.assertIn("PASS  modzip", self.check_modzip(clone, 0))

    def test_go_reports_trailing_dot_in_committed_fixture(self):
        root = self.go_repo()
        self.bad_fixture(root)
        self.commit(root, "test: add fixture")
        output = self.check_modzip(root, 1)
        self.assertIn('malformed file path "testdata/trailing.dot.": trailing dot in path element', output)

    def test_nested_module_zip_is_checked_separately(self):
        root = self.go_repo()
        nested = root / "adapter"
        nested.mkdir()
        (nested / "go.mod").write_text(f'module "{self.module}/adapter"\n\ngo 1.21\n')
        fixture = self.bad_fixture(nested)
        self.commit(root, "test: add nested module")
        fixture.unlink()
        (nested / "go.mod").unlink()
        output = self.check_modzip(root, 1)
        self.assertIn(f"could not build the Go module ZIP for {self.module}/adapter@", output)
        self.assertIn('malformed file path "testdata/trailing.dot.": trailing dot in path element', output)
        self.assertNotIn(f"could not build the Go module ZIP for {self.module}@", output)

    def test_uncommitted_fixture_is_ignored_with_a_note(self):
        root = self.go_repo()
        self.bad_fixture(root)
        output = self.check_modzip(root, 0)
        self.assertIn("covers committed files only", output)
