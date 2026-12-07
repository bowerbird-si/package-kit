import unittest
import json
import re
from unittest.mock import patch

from kit import new, parity, readme
from kit.util import KitError, git

from helpers import PackageTestCase, commit, put, replace


class ParityTests(PackageTestCase):
    def setUp(self):
        super().setUp()
        self.root, self.cfg = self.package()
        self.path = self.root / "parity.toml"

    def test_missing_sections(self):
        original = self.path.read_text()
        for section in ("upstream", "environment", "regenerate", "fixtures", "parity"):
            with self.subTest(section=section):
                pattern = rf"(?ms)^\[{section}\].*?(?=^\[(?!{section}\.)|\Z)"
                self.path.write_text(re.sub(pattern, "", original))
                expected = r"`outputs` is required" if section == "regenerate" else rf"`{section}` is required"
                with self.assertRaisesRegex(KitError, expected):
                    parity.load(self.root)

    def test_invalid_schema_values(self):
        original = self.path.read_text()
        changes = (
            (f'commit = "{"a" * 40}"', 'commit = "abc"', "full 40-character commit SHA"),
            (next(line for line in original.splitlines() if line.startswith("image = ")),
             'image = "php:8.4"', "image must be pinned by digest"),
            ("schema = 1", "schema = true", "schema = 1"),
            ("schema = 1", "schema = 1\nunknown = 1", "unknown keys"),
            ("\ncore = true", "\ncore = true\nunknown = 1", "unknown keys"),
            ("\ncore = true", '\ncore = "true"', "core.*boolean"),
            ("\ncore = true", "\ncore = true\n" + original[original.index("[[ability]]"):], "duplicate ability id"),
        )
        for before, after, error in changes:
            with self.subTest(error=error):
                self.path.write_text(original)
                replace(self.root, self.path.name, before, after)
                with self.assertRaisesRegex(KitError, error):
                    parity.load(self.root)

    def test_covered_requires_named_tests_with_existing_files(self):
        p = parity.load(self.root)
        row = p.abilities[0]
        row.status = "covered"
        self.assertIn("ability example is covered but names no tests", parity.validate(p))

        put(self.root, "tests/api.rs", "#[test]\nfn matches_php() {}\n")
        put(self.root, "conformance/cases/api.json", '[{"id": "empty-input"}]')
        for entry in ("tests/api.rs::matches_php", "conformance/cases/api.json#empty-input"):
            with self.subTest(entry=entry):
                row.tests = [entry]
                self.assertEqual(parity.validate(p), [])

        for entry, error in (("tests/api.rs", "specific test or case"),
                             ("tests/api.rs::", "specific test or case"),
                             ("tests/api.rs#", "specific test or case"),
                             ("tests/missing.rs::matches_php", "does not exist"),
                             ("tests::matches_php", "does not exist"),
                             ("../outside.rs::matches_php", "relative path")):
            with self.subTest(entry=entry):
                row.tests = [entry]
                self.assertRegex("\n".join(parity.validate(p)), error)

    def test_optional_test_references_are_validated_by_both_commands(self):
        put(self.root, "tests/api.rs", "#[test]\nfn matches_php() {}\n")
        put(self.root, "conformance/cases/api.json", '[{"id": "empty-input"}]')
        original = self.path.read_text()
        cases = (
            ("diverged", "tests/api.rs::does_not_exist", "tests/api.rs has no a test function 'does_not_exist'"),
            ("diverged", "tests/missing.rs::matches_php", "test path tests/missing.rs does not exist or is not a file"),
            ("diverged", "tests/api.rs", "'tests/api.rs' must name a specific test or case"),
            ("diverged", "tests/api.rs::matches_php", None),
            ("diverged", "conformance/cases/api.json#empty-input", None),
            ("diverged", None, None),
            ("planned", "tests/api.rs::does_not_exist", "tests/api.rs has no a test function 'does_not_exist'"),
        )
        for status, entry, error in cases:
            row = f'status = "{status}"\ncore = true'
            if status == "diverged":
                row += '\nreason = "The port uses a native data type."'
            if entry is not None:
                row += f"\ntests = {json.dumps([entry])}"
            self.path.write_text(original.replace('status = "planned"\ncore = true', row))
            readme.write(self.root, self.cfg)
            problem = f"ability example: {error}" if error else None
            with self.subTest(status=status, entry=entry, check="parity.validate"):
                problems = parity.validate(parity.load(self.root))
                if problem:
                    self.assertEqual(len(problems), 1, problems)
                    self.assertIn(problem, problems[0])
                else:
                    self.assertEqual(problems, [])
            for command in (("parity", "validate"), ("oss-check",)):
                with self.subTest(status=status, entry=entry, command=command):
                    code, output, stderr = self.cli("--root", str(self.root), *command)
                    self.assertEqual(code, int(problem is not None), output + stderr)
                    if problem:
                        self.assertIn(problem, output)

    def test_diverged_requires_a_reason_and_claim_cannot_exceed_matrix(self):
        p = parity.load(self.root)
        p.abilities[0].status = "diverged"
        self.assertRegex("\n".join(parity.validate(p)), r"ability example is diverged: give the reason")
        p.abilities[0].status = "planned"
        p.level = "core"
        self.assertIn("parity.toml claims level 'core' but the matrix supports 'partial'", parity.validate(p))

    def test_level_computation(self):
        p = parity.load(self.root)
        put(self.root, "tests/api.rs", "#[test]\nfn matches_php() {}\n")
        core = p.abilities[0]
        extra = parity.Ability("extra", "Optional helper", "planned", False, [], "")
        p.abilities.append(extra)
        self.assertEqual(p.computed_level(), "partial")
        core.tests = ["tests/api.rs::matches_php"]
        core.status = "covered"
        self.assertEqual(p.computed_level(), "core")
        extra.status = "diverged"
        extra.reason = "The optional helper uses typed options."
        self.assertEqual(p.computed_level(), "full")
        self.assertEqual(parity.validate(p), [])

    def test_requires_at_least_one_core_ability(self):
        p = parity.load(self.root)
        p.abilities[0].core = False
        for status in ("planned", "diverged"):
            with self.subTest(status=status):
                p.abilities[0].status = status
                p.abilities[0].reason = "This feature uses a native data type."
                self.assertEqual(p.computed_level(), "partial")
                self.assertRegex("\n".join(parity.validate(p)), "at least one.*core = true")

    def test_fixture_follower_uses_local_copy_instead_of_regeneration_outputs(self):
        source = f"github.com/bowerbird-si/laravel-go-demo@{'b' * 40}:conformance/fixtures"
        replace(self.root, self.path.name, 'source = "self"', f'source = "{source}"\npath = "shared"')
        with self.assertRaisesRegex(KitError, r"inherits both from the owner"):
            parity.load(self.root)
        text = self.path.read_text()
        text = re.sub(r"(?ms)^\[environment(\.packages)?\].*?(?=^\[(?!environment)|\Z)", "", text)
        text = re.sub(r"(?ms)^\[regenerate\].*?(?=^\[|\Z)", "", text)
        self.path.write_text(text)
        p = parity.load(self.root)
        self.assertEqual(p.fixture_source, source)
        self.assertEqual(p.command, "")
        self.assertEqual(parity.validate(p), ["[fixtures] path must name the local copy of the shared fixtures"])
        put(self.root, "shared/cases.json", "[]")
        self.assertEqual(parity.validate(p), [])
        replace(self.root, self.path.name, "b" * 40, "main")
        with self.assertRaisesRegex(KitError, r"\[fixtures\] source must be"):
            parity.load(self.root)

    def test_badge_and_readme_table_show_the_claim_and_counts(self):
        p = parity.load(self.root)
        p.fixture_count = 1204
        self.assertEqual(json.loads(parity.badge_json(p)), {
            "schemaVersion": 1, "label": "PHP parity", "message": "partial · 1,204 fixtures · mews/captcha 3.5", "color": "yellow",
        })
        lines = parity.table(p, f"bowerbird-si/{self.cfg.name}").splitlines()
        self.assertIn("[`parity.toml`](https://github.com/bowerbird-si/laravel-rust-demo/blob/main/parity.toml)",
                      lines[-1])
        self.assertEqual(lines[0], f"Follows [mews/captcha]({p.url}) 3.5.1 (commit `{'a' * 12}`).")
        self.assertIn(f"| partial | 1 | 0 | 0 | 1 | 1,204 | {p.verified} |", lines)
        self.assertIn("Fixtures are generated by PHP itself: PHP 8.4, mews/captcha 3.5.1.", lines)


class RegenerationTests(PackageTestCase):
    def setUp(self):
        super().setUp()
        self.root, _ = self.package()
        replace(self.root, "parity.toml", 'package = "mews/captcha"', 'package = "github.com/mews/captcha"')
        self.parity = parity.load(self.root)
        self.env = {
            "KIT_UPSTREAM_REPOSITORY": "github.com/mews/captcha",
            "KIT_UPSTREAM_COMMIT": "a" * 40,
        }

    def test_regenerate_local_skips_image_setup(self):
        with patch.object(parity, "run") as run:
            parity.regenerate(self.parity, local=True)
        run.assert_called_once_with(self.parity.command, cwd=self.root, env=self.env)

    def test_cli_regenerate_local_skips_image_setup(self):
        with patch.object(parity, "run") as run:
            code, _, error = self.cli("--root", str(self.root), "parity", "regenerate", "--local")
        self.assertEqual(code, 0, error)
        run.assert_called_once_with(self.parity.command, cwd=self.root, env=self.env)

    def test_regenerate_in_image_runs_setup_before_command(self):
        with patch.object(parity, "which", return_value="/usr/bin/docker"), patch.object(parity, "run") as run:
            parity.regenerate(self.parity, local=False)
        run.assert_called_once()
        (args,), kwargs = run.call_args
        self.assertEqual(args[:2], ["docker", "run"])
        self.assertEqual(args[-4:-1], ["sh", self.parity.image, "-c"])
        self.assertTrue(args[-1].startswith(f"({self.parity.setup} && {self.parity.command});"))
        self.assertEqual(kwargs, {"cwd": self.root})

    def test_check_local_skips_image_setup(self):
        with patch.object(parity, "run") as run, patch.object(parity, "git", return_value=""):
            parity.check(self.parity, local=True)
        run.assert_called_once_with(self.parity.command, cwd=self.root, env=self.env)


class FollowerCheckTests(PackageTestCase):
    def packages(self, owner_version):
        owner, _ = self.package()
        replace(owner, "parity.toml", 'version = "3.5.1"', f'version = "{owner_version}"')
        put(owner, "conformance/fixtures/cases.json", '[{"id": "pinned"}]\n')
        commit(owner)
        sha = git(["rev-parse", "HEAD"], owner)
        repo = "bowerbird-si/laravel-rust-demo"
        source = f"github.com/{repo}@{sha}:conformance/fixtures"

        def local_fetch(args, cwd):
            if args[0] == "fetch":
                self.assertEqual(args[-2:], [f"https://github.com/{repo}", sha])
                args = [*args[:-2], str(owner), sha]
            return git(args, cwd)

        self.enterContext(patch.object(parity, "git", side_effect=local_fetch))
        with patch.object(new, "latest_go_patch", return_value=""):
            follower, _ = self.package("go", "port", "--fixtures-from", source)
        return follower

    def test_sync_and_check_accept_a_legacy_v_prefixed_follower(self):
        root = self.packages("3.5.1")
        replace(root, "parity.toml", 'version = "3.5.1"', 'version = "v3.5.1"')
        fixture = put(root, "testdata/conformance/cases.json", "[]\n")
        for action in ("sync", "check"):
            code, _, error = self.cli("--root", str(root), "parity", action)
            self.assertEqual(code, 0, error)
        self.assertEqual(fixture.read_text(), '[{"id": "pinned"}]\n')

    def test_check_and_ci_report_the_same_follower_mismatches(self):
        root = self.packages("v3.5.1")
        args = ("--root", str(root))
        code, stdout, error = self.cli(*args, "parity", "check")
        self.assertEqual(code, 0, error)
        self.assertIn("shared fixtures match the pinned owner", stdout)

        put(root, "testdata/conformance/cases.json", "[]\n")
        replace(root, "parity.toml", 'version = "3.5.1"', 'version = "3.5.2"')
        code, _, error = self.cli(*args, "parity", "check")
        self.assertEqual(code, 1)
        self.assertIn("testdata/conformance/cases.json is changed", error)
        self.assertIn("the fixture owner's is mews/captcha v3.5.1", error)
        ci_code, ci_stdout, _ = self.cli(*args, "ci", "parity")
        self.assertEqual(ci_code, 1)
        self.assertIn(error.removeprefix("kit: ").strip(), ci_stdout)


class SyncAbilitiesTests(unittest.TestCase):
    def test_owner_rows_are_added_as_planned_and_own_rows_kept(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "parity.toml").write_text(
                'schema = 1\n[upstream]\npackage = "a/b"\nversion = "1.0.0"\ncommit = "' + "a" * 40 +
                '"\nlicense = "MIT"\nurl = "https://example.com/a/b"\n[fixtures]\ncount = 0\n'
                'source = "github.com/bowerbird-si/x@' + "b" * 40 + ':f"\npath = "shared"\n'
                '[parity]\nlevel = "partial"\nverified = 2026-12-04\n\n[[ability]]\nid = "one"\n'
                'upstream = "A::one()"\nstatus = "diverged"\nreason = "A reason that is long enough."\n')
            mine = parity.load(root)
            owner = parity.Parity(**{**mine.__dict__, "abilities": [
                parity.Ability("one", "A::one()", "covered", True, ["x::t"], ""),
                parity.Ability("two", "A::two()", "covered", False, ["x::u"], "")]})
            added, extra = parity._sync_abilities(mine, owner)
            self.assertEqual((added, extra), (["two"], []))
            rows = {a.id: a for a in parity.load(root).abilities}
            self.assertEqual(rows["one"].status, "diverged")
            self.assertEqual((rows["two"].status, rows["two"].core), ("planned", False))


class CheckOutputTests(unittest.TestCase):
    def test_a_failed_check_shows_the_diff_and_saves_the_outputs(self):
        import os, subprocess, tempfile
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "pkg"
            (root / "conformance/fixtures").mkdir(parents=True)
            fixture = root / "conformance/fixtures/a.json"
            fixture.write_text('{"out": 1}\n')
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", "add", "-A"], cwd=root, check=True)
            subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "x"],
                           cwd=root, check=True)
            p = parity.Parity(path=root / "parity.toml", package="a/b", version="1.0.0", commit="a" * 40,
                              license="MIT", url="https://example.com", image="", php="", packages={},
                              command="true", setup="", outputs=["conformance/fixtures"], hand_maintained=[],
                              fixture_count=1, fixture_source="self", fixture_path="", level="partial",
                              verified=__import__("datetime").date(2026, 12, 4))
            artifacts = Path(tmp) / "artifacts"
            with patch.object(parity, "regenerate", lambda *a, **k: fixture.write_text('{"out": 2}\n')), \
                    patch.dict(os.environ, {"KIT_ARTIFACTS_DIR": str(artifacts)}):
                with self.assertRaises(KitError) as ctx:
                    parity.check(p)
            self.assertIn('+{"out": 2}', str(ctx.exception))
            self.assertIn("kit-parity-regenerated", str(ctx.exception))
            self.assertEqual((artifacts / "parity/conformance/fixtures/a.json").read_text(), '{"out": 2}\n')
