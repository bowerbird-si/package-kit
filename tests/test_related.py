import os
from http.client import BadStatusLine, IncompleteRead
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from kit import config, docs_validator, oss_check, readme, related, release_setup
from kit.util import KitError

from helpers import PackageTestCase, put, replace

CONFIG = '''
[kit]
version = "0.1.0"
commit = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
[package]
name = "laravel-rust-demo"
slug = "demo"
language = "rust"
kind = "original"
'''

ENTRY = '''
[[readme.related]]
package = "oxblade-icons"
why = "Icon components for oxblade templates"
'''

MARKERS = "<!-- kit:related -->\n<!-- /kit:related -->"


def parse(extra="", *, name="laravel-rust-demo", language="rust"):
    return config.parse(Path("kit.toml"), CONFIG.replace("laravel-rust-demo", name)
                        .replace('language = "rust"', f'language = "{language}"') + extra)


def repo(name, *, language="Rust", private=False):
    return {"full_name": f"bowerbird-si/{name}", "private": private, "language": language}


class RelatedConfigTests(unittest.TestCase):
    def test_twin_is_derived_in_both_directions_or_set_explicitly(self):
        self.assertEqual(parse().twin, "laravel-go-demo")
        self.assertEqual(parse(name="laravel-go-demo", language="go").twin, "laravel-rust-demo")
        self.assertIsNone(parse(name="oxblade").twin)
        self.assertEqual(parse('[readme]\ntwin = "goblade"', name="oxblade").twin, "goblade")
        self.assertEqual(parse('[readme]\ntwin = "goblade"').twin, "goblade")
        self.assertEqual(parse(ENTRY).related, (
            config.RelatedPackage("oxblade-icons", "Icon components for oxblade templates"),
        ))

    def test_schema_errors(self):
        cases = [
            ("[readme]\nrelated = 4", "related must be a list"),
            ("[readme]\nrelated = [4]", "entry 1 must be a dict"),
            (ENTRY + "extra = true", "entry 1: unknown keys: extra"),
            (ENTRY.replace('package = "oxblade-icons"', ""), "package must be a str"),
            (ENTRY.replace('why = "Icon components for oxblade templates"', ""), "why must be a str"),
            (ENTRY.replace('why = "Icon components for oxblade templates"', "why = 4"), "why must be a str"),
            (ENTRY.replace("oxblade-icons", "Bad-name"), "use a repository name"),
            (ENTRY.replace("oxblade-icons", "oxblade-"), "use a repository name"),
            (ENTRY.replace("oxblade-icons", "laravel-rust-demo"), "must not name this package"),
            (ENTRY.replace("oxblade-icons", "laravel-go-demo"), "is the twin"),
            ('[readme]\ntwin = "oxblade-icons"\n' + ENTRY, "is the twin"),
            (ENTRY * 2, "duplicate package oxblade-icons"),
            (ENTRY * 7, "allows at most 6 entries"),
            ('[readme]\ntwin = "a"', "twin .*use a repository name"),
            ('[readme]\ntwin = "laravel-rust-demo"', "twin must not name this package"),
            ('[readme]\ntwin = 1', "twin must be a str"),
        ]
        for why in ("", " ", r"Icon\ncomponents", r"Icon\rcomponents", "x" * 81):
            cases.append((ENTRY.replace("Icon components for oxblade templates", why), "one non-empty line"))
        for why in ("[icons](https://example.test)", "[icons][lib]", "<https://example.test>", "[icons]", "]",
                    "Icon <!-- /kit:related -->", "<b>Icons</b>", "`icons`", "# icons", " - icons", "* icons",
                    "> icons", "Icons &copy; with _themes_"):
            cases.append((ENTRY.replace("Icon components for oxblade templates", why), "why must be plain text"))
        for why in ("http://example.test", "https://example.test", "www.example.test"):
            cases.append((ENTRY.replace("Icon components for oxblade templates", why), "must not contain a link"))
        cases.append((ENTRY.replace("templates", "templates. "), "must not end with a period"))
        for text, error in cases:
            with self.subTest(text=text):
                with self.assertRaisesRegex(KitError, error):
                    parse(text)

    def test_schema_accepts_upper_limits(self):
        extra = "".join(ENTRY.replace("oxblade-icons", f"oxblade-icons-{i}")
                        .replace("Icon components for oxblade templates", "x" * 80) for i in range(6))
        self.assertEqual(len(parse(extra).related), 6)


class RelatedTests(PackageTestCase):
    def setUp(self):
        super().setUp()
        self.twin_lookup.stop()
        cache = patch.object(docs_validator, "CACHE", self.scratch / "cache")
        cache.start()
        self.addCleanup(cache.stop)

    def catalogue(self, text=""):
        path = self.scratch / "docs"
        put(path, "packages.toml", text)
        return patch.object(docs_validator, "fetch_docs", return_value=path)

    def test_render_uses_pinned_slugs_and_keeps_acronyms(self):
        cfg = parse(ENTRY + ENTRY.replace("oxblade-icons", "demo-api")
                    .replace("Icon components for oxblade templates", "API client for demo"))
        with self.catalogue('''
[[package]]
repo = "bowerbird-si/laravel-go-demo"
slug = "different-go-slug"

[[package]]
repo = "bowerbird-si/oxblade-icons"
slug = "icons"
''') as catalogue, patch.object(release_setup, "request_json", side_effect=[
            repo("laravel-go-demo", language="Go"), repo("oxblade-icons"), repo("demo-api")
        ]):
            self.assertEqual(related.body(self.scratch, cfg, network=True), """## Related packages

- [`laravel-go-demo`](https://github.com/bowerbird-si/laravel-go-demo) ([docs](https://oss.bowerbird.si/different-go-slug/)): the Go version of this package.
- [`oxblade-icons`](https://github.com/bowerbird-si/oxblade-icons) ([docs](https://oss.bowerbird.si/icons/)): icon components for oxblade templates.
- [`demo-api`](https://github.com/bowerbird-si/demo-api): API client for demo.""")
            catalogue.assert_called_once_with(oss_check.DOCS_REPO, oss_check.DOCS_PIN, True)

    def test_empty_section_does_not_need_catalogue(self):
        with patch.object(docs_validator, "fetch_docs") as fetch, patch.object(
            release_setup, "request_json", side_effect=[None, repo("laravel-go-demo", private=True)]
        ) as api:
            self.assertEqual(related.body(self.scratch, parse(name="oxblade"), network=True), "")
            api.assert_not_called()
            self.assertEqual(related.body(self.scratch, parse(), network=True), "")
            self.assertEqual(related.body(self.scratch, parse(), network=True), "")
            self.assertEqual(related.body(self.scratch, parse(), network=False), "")
            fetch.assert_not_called()

    def test_override_uses_public_client_and_checks_language(self):
        cfg = parse('[readme]\ntwin = "oxblade"', name="goblade", language="go")
        denied = release_setup.HTTPStatusError("cannot read repository", 403, False)
        with patch.object(release_setup, "claim_read_token", return_value="test-token"), self.catalogue(), patch.object(
            release_setup, "request_json", side_effect=[denied, repo("oxblade")]
        ) as api:
            self.assertEqual(related.body(self.scratch, cfg, network=True), """## Related packages

- [`oxblade`](https://github.com/bowerbird-si/oxblade): the Rust version of this package.""")
            self.assertEqual([call.kwargs["token"] for call in api.call_args_list], ["test-token", None])
        with patch.object(release_setup, "request_json", return_value=repo("oxblade", language="Go")):
            with self.assertRaisesRegex(KitError, "twin oxblade must be a Rust repository"):
                related.body(self.scratch, cfg, network=True)

    def test_invalid_explicit_twin_is_reported_without_replacing_existing_link(self):
        root, _ = self.package("go", "original")
        replace(root, "kit.toml", "[readme]\n", '[readme]\ntwin = "oxblade"\n')
        with self.catalogue(), patch.object(release_setup, "request_json", return_value=repo("oxblade")):
            code, _, error = self.cli("--root", str(root), "readme")
            self.assertEqual(code, 0, error)
        path = root / "README.md"
        original = path.read_text()
        self.assertIn("https://github.com/bowerbird-si/oxblade", original)
        for record in (None, repo("oxblade", private=True), {**repo("oxblade"), "visibility": "internal"}):
            with self.subTest(record=record), patch.object(release_setup, "request_json", return_value=record):
                message = "[readme] twin oxblade is not a public bowerbird-si repository"
                with (patch.object(oss_check, "check_docs"), patch.object(oss_check, "check_github"),
                      patch.object(oss_check, "check_listing")):
                    code, out, _ = self.cli("--root", str(root), "oss-check", "--network")
                self.assertEqual(code, 1)
                self.assertIn(message, out)

                code, _, error = self.cli("--root", str(root), "readme")
                self.assertEqual(code, 1)
                self.assertIn(message, error)
                self.assertEqual(path.read_text(), original)

    def test_readme_refresh_escapes_plain_text_and_is_idempotent(self):
        root, _ = self.package()
        with (root / "kit.toml").open("a") as out:
            out.write(ENTRY.replace("Icon components for oxblade templates", "Icons &copy; for themes (v1.2)"))
        with self.catalogue(), patch.object(release_setup, "request_json", side_effect=[
            None, repo("oxblade-icons"), None, repo("oxblade-icons")
        ]):
            code, _, error = self.cli("--root", str(root), "readme")
            self.assertEqual(code, 0, error)
            path = root / "README.md"
            original = path.read_bytes()
            self.assertIn(b"icons &amp;copy; for themes (v1.2).", original)
            code, out, error = self.cli("--root", str(root), "readme")
            self.assertEqual(code, 0, error)
            self.assertIn("README.md is up to date", out)
            self.assertEqual(path.read_bytes(), original)

    def test_unavailable_github_keeps_the_section_and_refreshes_other_sections(self):
        root, _ = self.package()
        path = replace(root, "README.md", MARKERS,
                       MARKERS.replace("\n", "\n\n## Related packages\n\nExisting links.\n\n", 1))
        intended = path.read_text()
        for failure in (urllib.error.URLError("offline"), IncompleteRead(b'{"private":'), BadStatusLine("oops"),
                        ConnectionResetError("reset"), TimeoutError("timed out")):
            with self.subTest(failure=failure), patch.object(release_setup, "request_json", side_effect=failure):
                replace(root, "README.md", "1 tests", "99 tests")
                code, out, error = self.cli("--root", str(root), "readme")
                self.assertEqual(code, 0, error)
                self.assertIn("Related packages left unchanged", out)
                self.assertEqual(path.read_text(), intended)

    def test_readme_check_rejects_symlink_before_reading_or_checking_github(self):
        root, _ = self.package()
        path = root / "README.md"
        path.unlink()
        target = self.scratch / "outside.md"
        target.write_bytes(b"\xff")
        path.symlink_to(target)
        with patch.object(release_setup, "request_json") as api:
            code, _, error = self.cli("--root", str(root), "readme", "--check")
            self.assertEqual(code, 1)
            self.assertIn("README.md must be a regular file inside the package, not a symlink", error)
            api.assert_not_called()
        with patch.object(oss_check, "check_docs"):
            code, out, _ = self.cli("--root", str(root), "oss-check")
        self.assertEqual(code, 1)
        self.assertIn("README.md must be a regular file inside the package, not a symlink", out)
        self.assertEqual(target.read_bytes(), b"\xff")

    def test_unavailable_catalogue_does_not_remove_existing_docs_links(self):
        root, _ = self.package()
        path = replace(root, "README.md", MARKERS,
                       MARKERS.replace("\n", "\n## Related packages\n\n"
                                       "([docs](https://oss.bowerbird.si/go-demo/))\n", 1))
        intended = path.read_text()
        with (
            patch.object(release_setup, "request_json", return_value=repo("laravel-go-demo", language="Go")),
            patch.object(docs_validator, "fetch_docs", side_effect=KitError("catalogue unavailable")),
        ):
            code, out, error = self.cli("--root", str(root), "readme")
        self.assertEqual(code, 0, error)
        self.assertIn("Related packages left unchanged: catalogue unavailable", out)
        self.assertEqual(path.read_text(), intended)

    def test_upgrade_inserts_empty_markers_before_contributing(self):
        root, _ = self.package()
        path = replace(root, "README.md", MARKERS + "\n\n", "")
        original = path.read_text()
        with patch.dict(os.environ, KIT_ALLOW_DIRTY="1"), patch.object(release_setup, "request_json") as api:
            code, out, error = self.cli("--root", str(root), "upgrade")
            self.assertEqual(code, 0, error)
            self.assertIn("README.md related package markers", out)
            self.assertEqual(path.read_text(),
                             original.replace("## Contributing", MARKERS + "\n\n## Contributing"))
            code, _, error = self.cli("--root", str(root), "upgrade")
            self.assertEqual(code, 0, error)
            self.assertEqual(path.read_text().count("<!-- kit:related -->"), 1)
            api.assert_not_called()

    def test_write_clears_the_heading_if_there_are_no_public_links(self):
        root, cfg = self.package()
        path = replace(root, "README.md", MARKERS,
                       MARKERS.replace("\n", "\n## Related packages\n\nOld links.\n", 1))
        with patch.object(release_setup, "request_json", return_value=None):
            self.assertEqual(readme.write(root, cfg, network=True), ["related"])
        self.assertIn(MARKERS + "\n\n## Contributing", path.read_text())

    def test_oss_check_uses_live_or_cached_data_and_reports_non_public_entries(self):
        root, _ = self.package()
        with (root / "kit.toml").open("a") as out:
            out.write(ENTRY)
        cfg = config.load(root)
        with self.catalogue(), patch.object(release_setup, "request_json", side_effect=[
            repo("laravel-go-demo", language="Go"), repo("oxblade-icons")
        ]):
            report = oss_check.Report()
            oss_check.check_generated(root, cfg, report, network=True)
            self.assertEqual(len(report.errors), 1)
            self.assertIn("generated `related` section is stale", str(report.errors[0]))

        with self.catalogue(), patch.object(release_setup, "request_json") as api:
            report = oss_check.Report()
            oss_check.check_generated(root, cfg, report)
            self.assertEqual(len(report.errors), 1)
            self.assertIn("generated `related` section is stale", str(report.errors[0]))
            api.assert_not_called()

        with self.catalogue(), patch.object(release_setup, "request_json", side_effect=[
            repo("laravel-go-demo", language="Go"), repo("oxblade-icons"),
            repo("laravel-go-demo", language="Go"), repo("oxblade-icons")
        ]):
            self.assertEqual(readme.write(root, cfg, network=True), ["related"])
            report = oss_check.Report()
            oss_check.check_generated(root, cfg, report, network=True)
            self.assertEqual(report.errors, [])

        for record in (None, repo("oxblade-icons", private=True), repo("different-repo"),
                       {**repo("oxblade-icons"), "visibility": "internal"}):
            with self.subTest(record=record), patch.object(release_setup, "request_json", side_effect=[None, record]):
                report = oss_check.Report()
                oss_check.check_generated(root, cfg, report, network=True)
                self.assertEqual(len(report.errors), 1)
                self.assertIn("package oxblade-icons is not a public bowerbird-si repository", str(report.errors[0]))
