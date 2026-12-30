import contextlib
import copy
import datetime as dt
import io
import json
import tempfile
import tomllib
import unittest
import urllib.error
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from kit import fleet, go_proxy


HEAD = "a" * 40
OTHER = "b" * 40
CAPTCHA = "bowerbird-si/laravel-rust-captcha"
FORMAT = "bowerbird-si/laravel-rust-format"


def result(repo=CAPTCHA):
    cases = []
    for name in ("head", "latest", "lowest", "advisories"):
        ref = {"head": HEAD, "latest": "0.2.1", "lowest": "0.2.0", "advisories": ""}[name]
        cases.append({"case": name, "status": "pass", "framework_ref": ref, "resolved": ref,
                      "log_tail": "", "duration": 0.1, "advisories": []})
    return {"schema": 2, "repo": repo, "language": "rust", "cases": cases, "kit_pin": None}


class BatchTests(unittest.TestCase):
    def test_discovery_batches_cover_every_package_once(self):
        for count, sizes in [(0, []), (1, [1]), (255, [255]), (256, [256]), (257, [256, 1]),
                             (1000, [256, 256, 256, 232])]:
            with self.subTest(count=count), tempfile.TemporaryDirectory() as directory:
                rows = [{"repo": f"bowerbird-si/pkg-{i:04}", "language": "go" if i % 2 else "rust",
                         "kit_version": "0.1.0", "kit_commit": HEAD} for i in range(count)]
                manifest = Path(directory) / "packages.json"
                args = Namespace(action="discover", packages=None, manifest=manifest)
                with patch.object(fleet, "discover", return_value=rows), contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(fleet.main(args), 0)
                matrices = json.loads(out.getvalue())
                self.assertLessEqual(len(matrices), 4)
                self.assertEqual(list(map(len, matrices)), sizes)
                self.assertEqual([job for matrix in matrices for job in matrix],
                                 [{"repo": row["repo"], "language": row["language"]} for row in rows])
                self.assertEqual(list(fleet.read_matrix(manifest).values()), rows)

    def test_overflow_fails_before_scheduling_partial_coverage(self):
        with self.assertRaisesRegex(fleet.KitError, "another check matrix"):
            fleet.batches([{"repo": CAPTCHA, "language": "rust"}] * 1025)

    def test_report_fails_when_last_batch_is_missing(self):
        rows = [{"repo": f"bowerbird-si/pkg-{i}", "language": "rust",
                 "kit_version": "0.1.0", "kit_commit": HEAD} for i in range(257)]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "packages.json"
            manifest.write_text(json.dumps(rows))
            for row in rows[:-1]:
                artifact = root / ("fleet-" + row["repo"].split("/")[1])
                artifact.mkdir()
                (artifact / "result.json").write_text(json.dumps(result(row["repo"])))
            args = Namespace(matrix=manifest, results_dir=root, apply=True)
            with patch.dict(fleet.os.environ, {"GITHUB_TOKEN": "test"}), \
                 patch.object(fleet, "kit_lags", return_value=({}, [])), \
                 patch.object(fleet, "sync_issues", return_value=[]) as sync, \
                 contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(fleet.report(args), 1)
            self.assertIn("fleet-pkg-256", stderr.getvalue())
            self.assertFalse(sync.call_args.kwargs["complete"])

    def test_public_discovery_confirms_missing_files(self):
        api = fleet.GitHub()
        repos = [{"full_name": name, "default_branch": "main", "private": False, "archived": False}
                 for name in (CAPTCHA, FORMAT)]
        raw = f'[package]\nlanguage="rust"\n[kit]\nversion="0.1.0"\ncommit="{HEAD}"'.encode()
        with patch.object(api, "pages", return_value=repos), \
             patch.object(fleet.urllib.request, "urlopen", side_effect=[io.BytesIO(raw), OSError()]), \
             patch.object(api, "request", return_value=None) as request:
            self.assertEqual([row["repo"] for row in fleet.discover(api, None)], [CAPTCHA])
            request.assert_called_once_with(f"/repos/{FORMAT}/contents/kit.toml?ref=main", missing_ok=True)

    def test_large_group_updates_one_existing_issue(self):
        problem = {"title": "Kit upgrades overdue",
                   "packages": {f"bowerbird-si/laravel-go-package-{i}": "behind" for i in range(1000)}}
        issue = {"number": 7, "body": "<!-- fleet-key: kit-lag -->\nold\n"}
        plan = fleet.issue_plan({fleet.KIT_LAG: problem}, [issue], complete=True, lags_complete=True)
        self.assertEqual([item["action"] for item in plan], ["update"])
        self.assertLessEqual(len(plan[0]["body"]), 65536)
        issue["body"] = plan[0]["body"]
        self.assertIn("laravel-go-package-999", issue["body"])
        self.assertEqual(fleet.issue_plan({fleet.KIT_LAG: problem}, [issue], complete=True, lags_complete=True), [])


class ResultTests(unittest.TestCase):
    def test_strict_schema(self):
        for key, value in (("schema", True), ("repo", "other-org/anything"), ("cases", []),
                           ("language", "shell"), ("unexpected", True)):
            with self.subTest(key=key):
                data = result()
                data[key] = value
                with self.assertRaises(ValueError):
                    fleet.validate_result(data)
        for key, value in (("log_tail", []), ("duration", float("nan")), ("case", "latest"),
                           ("framework_ref", "branch"), ("advisories", ["unknown-id"])):
            with self.subTest(key=key):
                data = result()
                data["cases"][0][key] = value
                with self.assertRaises(ValueError):
                    fleet.validate_result(data)

    def test_truncates_strings_and_rejects_large_files(self):
        data = result()
        data["cases"][0]["log_tail"] = "x" * (fleet.MAX_LOG + 200)
        data["cases"][0]["resolved"] = "y" * 1000
        actual = fleet.validate_result(data)
        self.assertEqual(len(actual["cases"][0]["log_tail"]), fleet.MAX_LOG)
        self.assertEqual(len(actual["cases"][0]["resolved"]), 256)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            path.write_bytes(b" " * (fleet.MAX_RESULT + 1))
            self.assertEqual(fleet.load_results(path.parent)[0], [])
            self.assertIn("size limit", fleet.load_results(path.parent)[1][0])
            path.write_text('{"schema": 1, "schema": 1}')
            self.assertIn("duplicate JSON key", fleet.load_results(path.parent)[1][0])

    def test_checks_artifact_identity_and_missing_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / "fleet-laravel-rust-captcha"
            artifact.mkdir()
            path = artifact / "result.json"
            expected = {CAPTCHA: {"language": "rust"}, FORMAT: {"language": "rust"}}
            path.write_text(json.dumps(result(FORMAT)))
            cases, errors = fleet.load_results(root, expected)
            self.assertEqual(cases, [])
            self.assertEqual(len(errors), 2)
            self.assertIn("does not match", errors[0])
            path.write_text(json.dumps(result()))
            cases, errors = fleet.load_results(root, expected)
            self.assertEqual([case["repo"] for case in cases], [CAPTCHA])
            self.assertEqual(len(errors), 1)


class ResolutionTests(unittest.TestCase):
    def test_cargo_head_is_selected_from_the_framework_remote(self):
        metadata = {"packages": [
            {"name": "unrelated", "version": "0.1.0", "source": None},
            {"name": "laravel-rust", "version": "0.2.0",
             "source": f"git+{fleet.RUST_FRAMEWORK}?rev={HEAD}#{HEAD}"},
        ]}
        self.assertEqual(fleet.cargo_resolution(metadata, HEAD, head=True), (True, HEAD))
        self.assertEqual(fleet.cargo_resolution(metadata, OTHER, head=True), (False, HEAD))
        fork = copy.deepcopy(metadata)
        fork["packages"][1]["source"] = f"git+https://github.com/other/framework#{HEAD}"
        self.assertEqual(fleet.cargo_resolution(fork, HEAD, head=True), (False, HEAD))
        metadata["packages"][1]["source"] = "registry+https://github.com/rust-lang/crates.io-index"
        self.assertEqual(fleet.cargo_resolution(metadata, HEAD, head=True), (False, "0.2.0"))
        self.assertEqual(fleet.cargo_resolution(metadata, "0.2.0", head=False), (True, "0.2.0"))

    def test_rust_head_patch_is_shared_with_nested_cargo_only_for_head(self):
        for selected in (True, False):
            with self.subTest(selected=selected), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                env = fleet.package_env(root)
                registry = "registry+https://github.com/rust-lang/crates.io-index"
                # A framework crate the package uses, one it doesn't, and one of ours with the same prefix.
                (root / "Cargo.lock").write_text("".join(
                    f'[[package]]\nname = "{name}"\nversion = "0.3.0"\nsource = "{registry}"\n\n'
                    for name in ("laravel-rust", "laravel-rust-core", "laravel-rust-format")))
                cargo_config = Path(env["CARGO_HOME"]) / "config.toml"
                case = fleet.Case("head")
                patched = {"laravel-rust", "laravel-rust-core"}

                def run(args, cwd, child_env, check, *, capture=False):
                    self.assertNotIn("--config", args)
                    self.assertEqual(child_env["CARGO_HOME"], env["CARGO_HOME"])
                    patch_config = tomllib.loads(cargo_config.read_text())["patch"]["crates-io"]
                    self.assertEqual(patch_config, {name: {"git": fleet.RUST_FRAMEWORK, "rev": HEAD}
                                                    for name in patched})
                    if args[2] == "update":
                        self.assertEqual(args[4:], ["-p", "laravel-rust", "-p", "laravel-rust-core"])
                    if args[2] == "metadata":
                        source = (f"git+{fleet.RUST_FRAMEWORK}?rev={HEAD}#{HEAD}" if selected else
                                  "registry+https://github.com/rust-lang/crates.io-index")
                        return json.dumps({"packages": [
                            {"name": "laravel-rust", "version": "0.2.0", "source": source},
                        ]})

                provided = {"laravel-rust": "0.2.4", "laravel-rust-core": "0.2.4", "laravel-rust-http": "0.2.4"}
                with patch.object(fleet, "framework_head", return_value=HEAD), \
                     patch.object(fleet, "framework_crates", return_value=provided), \
                     patch.object(fleet, "command", side_effect=run) as command:
                    fleet.run_rust(root, env, case, {"0.2"}, None)
                commands = [call.args[0][2] for call in command.call_args_list]
                self.assertEqual(commands, ["update", "metadata", "test"] if selected else ["update", "metadata"])
                self.assertEqual(case.status, "pass" if selected else "unused-patch")
                self.assertFalse(cargo_config.exists())

    def test_framework_crates_lists_publishable_workspace_crates(self):
        files = {
            "Cargo.toml": '[workspace]\nmembers = ["crates/*"]\n[workspace.package]\nversion = "0.4.0"\n',
            "crates/laravel/Cargo.toml": '[package]\nname = "laravel-rust"\nversion.workspace = true\n',
            "crates/core/Cargo.toml": '[package]\nname = "laravel-rust-core"\nversion = "0.3.0"\n',
            "crates/bench/Cargo.toml": '[package]\nname = "framework-bench"\npublish = false\n',
        }

        def run(args, cwd, env, case, *, capture=False):
            if args[:2] == ["git", "ls-tree"]:
                return "\n".join([*files, "README.md"])
            if args[:2] == ["git", "show"]:
                return files[args[2].split(":", 1)[1]]
            return ""

        with tempfile.TemporaryDirectory() as directory, patch.object(fleet, "command", side_effect=run):
            names = fleet.framework_crates(fleet.RUST_FRAMEWORK, HEAD, Path(directory) / "fw", {},
                                           fleet.Case("head"))
        self.assertEqual(names, {"laravel-rust": "0.4.0", "laravel-rust-core": "0.3.0"})

    def test_rust_head_on_a_newer_minor_is_reported_once_per_minor_without_a_build(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = fleet.package_env(root)
            case = fleet.Case("head")
            with patch.object(fleet, "framework_head", return_value=HEAD), \
                 patch.object(fleet, "framework_crates", return_value={"laravel-rust": "0.4.0"}), \
                 patch.object(fleet, "command") as command:
                fleet.run_rust(root, env, case, {"0.3"}, None)
            command.assert_not_called()
            self.assertEqual((case.status, case.resolved), ("behind-head", "0.4.0"))
        captcha, formatter = result(), result(FORMAT)
        for entry in (captcha, formatter):
            entry["cases"][0].update(status="behind-head", resolved="0.4.0")
            fleet.validate_result(entry)
        grouped = fleet.group_problems([captcha, formatter])
        self.assertEqual(set(grouped), {"framework-minor:rust:0.4"})
        body = fleet.issue_body("framework-minor:rust:0.4", grouped["framework-minor:rust:0.4"])
        self.assertIn(f"- [ ] [{CAPTCHA}](https://github.com/{CAPTCHA})", body)
        self.assertIn(f"- [ ] [{FORMAT}](https://github.com/{FORMAT})", body)
        invalid = result()
        invalid["cases"][1].update(status="behind-head", resolved="0.4.0")
        with self.assertRaises(ValueError):
            fleet.validate_result(invalid)

    def test_go_head_pseudo_version_and_replacement(self):
        version = f"v0.2.1-0.20261204123456-{HEAD[:12]}"
        module = {"Path": "go.laravel.com", "Version": version}
        self.assertEqual(fleet.go_resolution(module, HEAD, head=True), (True, version))
        self.assertEqual(fleet.go_resolution(module, OTHER, head=True), (False, version))
        replaced = {**module, "Replace": {"Path": "../local"}}
        self.assertEqual(fleet.go_resolution(replaced, HEAD, head=True), (False, version))
        self.assertEqual(fleet.go_resolution({**module, "Version": "v0.2.0"}, HEAD, head=True),
                         (False, "v0.2.0"))

    def test_go_fleet_retries_the_selected_framework_version(self):
        case = fleet.Case("latest")
        version = "v0.2.0"
        result = json.dumps({"Path": fleet.GO_MODULE, "Version": version})
        url = f"{go_proxy.PROXY}/{fleet.GO_MODULE}/@v/{version}.mod"
        missing = fleet.CommandFailed(1, f"go: reading {url}: 404 Not Found")
        with patch.object(fleet, "go_latest", return_value=version), \
             patch.object(fleet, "command", side_effect=[missing, "", result, ""]) as run, \
             patch.object(go_proxy.urllib.request, "urlopen",
                          return_value=contextlib.nullcontext(Namespace(status=200))) as lookup, \
             patch.object(go_proxy.time, "sleep") as sleep:
            fleet.run_go(Path("/package"), Path("/scratch"), {}, case, "v0.2.0", go_proxy.Retry())
        self.assertEqual(case.status, "pass")
        get = ["go", "get", f"{fleet.GO_MODULE}@{version}"]
        self.assertEqual([call.args[0] for call in run.call_args_list[:2]], [get, get])
        lookup.assert_called_once()
        sleep.assert_called_once()

    def test_go_scanner_uses_the_package_toolchain(self):
        package = Path("/package")
        scratch = Path("/scratch")
        env = {"GOBIN": "/scratch/bin", "PATH": "/usr/bin"}
        case = fleet.Case("advisories")
        toolchain = json.dumps({"GOVERSION": "go1.27.0", "GOROOT": "/go1.27.0"})
        with patch.object(fleet, "command", side_effect=[toolchain, "", ""]) as run:
            fleet.run_advisories(package, scratch, env, case, "go")
        calls = run.call_args_list
        self.assertEqual(calls[0].args[1], package)
        self.assertEqual(calls[1].args[1], scratch)
        self.assertEqual(calls[1].args[2]["GOTOOLCHAIN"], "go1.27.0+auto")
        self.assertEqual(calls[2].args[0], ["/scratch/bin/govulncheck", "./..."])
        self.assertEqual(calls[2].args[2]["GOTOOLCHAIN"], "local")
        self.assertTrue(calls[2].args[2]["PATH"].startswith("/go1.27.0/bin:"))
        self.assertEqual(case.status, "pass")

    def test_stable_release_requirements(self):
        for requirement, version, matches in (
            ("0.2", "0.2.0", True), ("0.2", "0.3.0", False), ("0.0.2", "0.0.3", False),
            (">=0.2.1, <0.3", "0.2.4", True), ("~1.2.3", "1.3.0", False),
            ("1.*", "1.4.0", True), ("=1.2", "1.2.9", True), ("*", "0.2.0", True),
        ):
            with self.subTest(requirement=requirement, version=version):
                self.assertEqual(fleet.requirement_matches(requirement, version), matches)


class FakeApi:
    def __init__(self, existing):
        self.existing = existing
        self.calls = []

    def pages(self, path):
        assert path == f"{fleet.ISSUES}?labels=fleet&state=open"
        yield from self.existing

    def request(self, path, *, method="GET", data=None, missing_ok=False):
        self.calls.append((method, path, data))
        return None


class IssueTests(unittest.TestCase):
    def test_grouping_and_stable_keys(self):
        captcha, formatter = result(), result(FORMAT)
        for report in (captcha, formatter):
            report["cases"][0]["status"] = "fail"
            report["cases"][3].update(status="fail", advisories=["RUSTSEC-2026-0001"])
        captcha["cases"][2]["status"] = "fail"
        formatter["cases"][1]["status"] = "fail"
        grouped = fleet.group_problems([captcha, formatter])
        self.assertEqual(set(grouped), {f"framework-head:rust:{HEAD}", "framework-latest:rust:0.2.1",
                                        f"framework-lowest:{CAPTCHA}", "advisory:RUSTSEC-2026-0001"})
        packages = {CAPTCHA, FORMAT}
        self.assertEqual(grouped[f"framework-head:rust:{HEAD}"]["packages"].keys(), packages)
        self.assertEqual(grouped["advisory:RUSTSEC-2026-0001"]["packages"].keys(), packages)
        self.assertEqual(grouped, fleet.group_problems([formatter, captcha]))
        captcha["cases"][0]["status"] = "unused-patch"
        self.assertIn(f"unused-patch:{CAPTCHA}", fleet.group_problems([captcha]))

    def test_sync_creates_updates_and_comments_before_closing(self):
        entry = result()
        entry["cases"][0]["status"] = "fail"
        entry["cases"][1]["status"] = "fail"
        grouped = fleet.group_problems([entry])
        head = f"framework-head:rust:{HEAD}"
        obsolete = f"framework-head:rust:{OTHER}"
        existing = [{"number": 17, "body": f"<!-- fleet-key: {head} -->\nOld content."},
                    {"number": 21, "body": f"<!-- fleet-key: {obsolete} -->"},
                    {"number": 23, "body": "Issue with no fleet marker."}]
        fake = FakeApi(existing)
        actions = fleet.sync_issues(fake, grouped, complete=True)
        self.assertEqual([item["action"] for item in actions], ["update", "create", "close"])
        self.assertEqual([method for method, _, _ in fake.calls], ["GET", "POST", "PATCH", "POST", "POST", "PATCH"])
        self.assertTrue(fake.calls[4][1].endswith("/21/comments"))
        self.assertEqual(fake.calls[5][2], {"state": "closed"})
        self.assertEqual([item["action"] for item in fleet.issue_plan(grouped, existing, complete=False)],
                         ["create"])
        current = [{"number": n, "body": fleet.issue_body(key, problem)}
                   for n, (key, problem) in enumerate(grouped.items(), 1)]
        self.assertEqual(fleet.issue_plan(grouped, current, complete=True), [])

    def test_report_checks_discovered_pins_with_its_token_and_reports_lookup_failure(self):
        pin = {"kit_version": "0.1.0", "kit_commit": HEAD}
        entry = result()
        entry["kit_pin"] = {**pin, "kit_commit": OTHER}
        entry["cases"][0]["status"] = "fail"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / "fleet-laravel-rust-captcha"
            artifact.mkdir()
            (artifact / "result.json").write_text(json.dumps(entry))
            matrix = root / "matrix.json"
            matrix.write_text(json.dumps([{"repo": CAPTCHA, "language": "rust", **pin}]))
            args = Namespace(matrix=matrix, results_dir=root, apply=True)

            def request(url, **kwargs):
                self.assertEqual(kwargs["token"], "read-token")
                if "/tags?" in url:
                    return [{"name": "kit-v0.1.1", "commit": {"sha": OTHER}}]
                # The pin has been behind since the next release, so that release's date is looked up.
                self.assertTrue(url.endswith(f"/commits/{OTHER}"))
                raise fleet.KitError("HTTP 403")

            with patch.dict(fleet.os.environ, {"GITHUB_TOKEN": "read-token"}), \
                 patch.object(fleet, "request_json", side_effect=request), \
                 patch.object(fleet, "sync_issues", return_value=[]) as sync, \
                 contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(fleet.report(args), 1)
            self.assertIn("kit lag lookup failed: HTTP 403", stderr.getvalue())
            self.assertFalse(sync.call_args.kwargs["complete"])
            self.assertFalse(sync.call_args.kwargs["lags_complete"])
            self.assertIn(f"framework-head:rust:{HEAD}", sync.call_args.args[1])

    def test_package_fleet_does_not_make_kit_lag_api_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "local-demo"
            repo.mkdir()

            def clone(args, cwd, env, case):
                self.assertNotIn("GITHUB_TOKEN", env)
                base = Path(args[-1])
                base.mkdir()
                (base / "Cargo.toml").write_text('[package]\nname = "demo"\n')
                (base / "kit.toml").write_text(
                    f'[kit]\nversion = "0.1.0"\ncommit = "{HEAD}"\n[package]\nlanguage = "rust"\n'
                )

            left = None

            def rust_case(root, env, case, requirements, releases):
                (Path(env["CARGO_TARGET_DIR"]) / "debug").mkdir(parents=True)
                case.status, case.framework_ref = "pass", HEAD if case.case == "head" else "0.2.1"

            def advisories(root, scratch, env, case, language):
                # Earlier cases' checkouts and build output are gone before the next case starts.
                nonlocal left
                left = sorted(path.name for path in scratch.iterdir() if path.name in ("head", "latest", "lowest", "target"))
                case.status = "pass"

            with patch.dict(fleet.os.environ, {"GITHUB_TOKEN": "unavailable-to-package"}), \
                 patch.object(fleet, "command", side_effect=clone), \
                 patch.object(fleet, "rust_requirements", return_value={"0.2"}), \
                 patch.object(fleet, "run_rust", side_effect=rust_case) as rust, \
                 patch.object(fleet, "run_advisories", side_effect=advisories), \
                 patch.object(fleet, "request_json") as request:
                entry, failed = fleet.run_package(str(repo))
            self.assertEqual(rust.call_count, 3)
            self.assertEqual(left, [])
            request.assert_not_called()
            self.assertFalse(failed)
            self.assertEqual(entry["kit_pin"], {"kit_version": "0.1.0", "kit_commit": HEAD})

    def test_lag_thresholds(self):
        today = dt.date(2026, 12, 4)
        pin = {"kit_version": "0.1.0", "kit_commit": HEAD}
        tags = {f"0.1.{index}": f"{index:040x}" for index in range(1, 5)}
        self.assertEqual(fleet.next_release(pin, tags), "0.1.1")
        # Patch releases alone are overdue only after LAG_DAYS days, however many there are.
        for age, expected in ((fleet.LAG_DAYS, False), (fleet.LAG_DAYS + 1, True)):
            lag = fleet.lag_info(pin, tags, today - dt.timedelta(days=age), today)
            self.assertEqual(lag["releases_behind"], 4)
            self.assertFalse(lag["minor_behind"])
            self.assertEqual(fleet.lag_problem(lag), expected)
        self.assertFalse(fleet.lag_problem(fleet.lag_info(pin, tags, None, today)))
        # A newer minor is overdue at once.
        tags["0.2.0"] = OTHER
        lag = fleet.lag_info(pin, tags, today, today)
        self.assertTrue(lag["minor_behind"])
        self.assertTrue(fleet.lag_problem(lag))
        current = {"kit_version": "0.2.0", "kit_commit": OTHER}
        lag = fleet.lag_info(current, tags, None, today)
        self.assertEqual((lag["releases_behind"], lag["days_behind"]), (0, 0))
        self.assertFalse(fleet.lag_problem(lag))

    def test_kit_lag_is_one_checklist_settled_by_lag_lookups_alone(self):
        today = dt.date(2026, 12, 4)
        tags = {"0.1.1": "1" * 40, "0.2.0": OTHER}
        lags = {CAPTCHA: fleet.lag_info({"kit_version": "0.1.0", "kit_commit": HEAD}, tags, None, today),
                FORMAT: fleet.lag_info({"kit_version": "0.2.0", "kit_commit": OTHER}, tags, None, today)}
        grouped = fleet.group_problems([result()], lags)
        self.assertEqual(set(grouped), {fleet.KIT_LAG})
        self.assertEqual(grouped[fleet.KIT_LAG]["packages"].keys(), {CAPTCHA})
        body = fleet.issue_body(fleet.KIT_LAG, grouped[fleet.KIT_LAG])
        self.assertIn(f"- [ ] [{CAPTCHA}](https://github.com/{CAPTCHA}): pinned `0.1.0`, latest `0.2.0`, a newer minor",
                      body)
        issue = {"number": 7, "body": "<!-- fleet-key: kit-lag -->\nold\n"}
        old = {"number": 8, "body": f"<!-- fleet-key: kit-lag:{FORMAT} -->\n"}
        plan = fleet.issue_plan(grouped, [issue, old], complete=False, lags_complete=True)
        self.assertEqual([(item["action"], item["number"]) for item in plan], [("update", 7), ("close", 8)])
        self.assertEqual(fleet.issue_plan(grouped, [issue, old], complete=True, lags_complete=False), [])
        plan = fleet.issue_plan({}, [issue], complete=False, lags_complete=True)
        self.assertEqual([(item["action"], item["number"]) for item in plan], [("close", 7)])

    def test_writes_are_paced_and_secondary_rate_limits_retried(self):
        def limited(code=403, body=b"You have exceeded a secondary rate limit", headers=None):
            return urllib.error.HTTPError("https://api.github.com/x", code, "Forbidden", headers or {},
                                          io.BytesIO(body))

        api = fleet.GitHub("token")
        replies = [limited(), limited(headers={"retry-after": "7"}), {"number": 1}]

        def request(url, **kwargs):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        with patch.object(fleet, "request_json", side_effect=request), \
             patch.object(fleet.time, "sleep") as sleep, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(api.request("/x", method="POST", data={}), {"number": 1})
        waits = [call.args[0] for call in sleep.call_args_list]
        self.assertIn(fleet.RATE_LIMIT_WAIT, waits)
        self.assertIn(7, waits)
        with patch.object(fleet, "request_json", side_effect=limited(body=b"Resource not accessible")), \
             patch.object(fleet.time, "sleep"), self.assertRaisesRegex(fleet.KitError, "HTTP 403"):
            api.request("/x", method="POST", data={})
        api.last_write = fleet.time.monotonic()
        with patch.object(fleet, "request_json", return_value={}), patch.object(fleet.time, "sleep") as sleep:
            api.request("/x", method="PATCH", data={})
        self.assertGreater(sleep.call_args.args[0], 0)

if __name__ == "__main__":
    unittest.main()
