import os
import sys
import unittest
from unittest.mock import patch

from kit import docs_validator, oss_check
from kit.util import KitError

from helpers import PackageTestCase, commit, put

STUB = """\
import json, sys, tomllib
from pathlib import Path
args = sys.argv[1:]
assert args[0] == "check-package", args
root = Path(args[1])
opts = dict(zip(args[2::2], args[3::2]))
entry = tomllib.loads(Path(opts["--entry"]).read_text())["package"][0]
assert opts["--ecosystem"] == "laravel-rust", opts
assert entry["based_on"][0]["name"] == "mews/captcha", entry
assert entry["trust_line"] is False and entry["slug"] == opts["--slug"], entry
assert Path(opts["--kit-dir"], "kit", "parity.py").is_file(), opts
assert entry["artifacts"] == ["laravel-rust-demo"], entry
assert (root / "docs" / "index.md").is_file()
print(json.dumps({"ok": False, "errors": ["docs/index.md: missing title", "docs/other.md: broken link"],
                  "pages": []}))
sys.exit(1)
"""


class DocsValidatorTests(PackageTestCase):
    def test_cached_validator_reports_each_error_without_writing_to_cache(self):
        root, cfg = self.package()
        cache = self.scratch / "cache"
        checkout = cache / f"docs-{oss_check.DOCS_PIN}"
        put(checkout, "scripts/sync.py", STUB)

        def snapshot():
            return {p.relative_to(cache): (None if p.is_dir() else p.read_bytes()) for p in cache.rglob("*")}

        before = snapshot()
        with patch.object(docs_validator, "CACHE", cache), \
             patch.object(sys, "dont_write_bytecode", False), \
             patch.object(sys, "pycache_prefix", None):
            errors = docs_validator.validate(root, cfg, oss_check.DOCS_REPO, oss_check.DOCS_PIN, network=False)
        self.assertEqual(errors, ["docs/index.md: missing title", "docs/other.md: broken link"])
        self.assertEqual(snapshot(), before)

    def test_offline_cache_miss_does_not_fetch(self):
        cache = self.scratch / "cache"
        with patch.object(docs_validator, "CACHE", cache), patch.object(docs_validator, "git") as git:
            with self.assertRaisesRegex(KitError, "validator .* is not cached"):
                docs_validator.fetch_docs(oss_check.DOCS_REPO, oss_check.DOCS_PIN, network=False)
        git.assert_not_called()
        self.assertFalse(cache.exists())

    @unittest.skipUnless(os.environ.get("KIT_LIVE_TESTS") == "1", "set KIT_LIVE_TESTS=1 for the pinned docs integration")
    def test_real_pinned_docs_validator(self):
        root, cfg = self.package()
        commit(root)
        with patch.object(docs_validator, "CACHE", self.scratch / "cache"):
            self.assertEqual(docs_validator.validate(root, cfg, oss_check.DOCS_REPO, oss_check.DOCS_PIN,
                                                    network=True), [])
            (root / "docs/index.md").unlink()
            errors = docs_validator.validate(root, cfg, oss_check.DOCS_REPO, oss_check.DOCS_PIN, network=True)
        self.assertTrue(any("index.md" in error for error in errors), errors)


class RegistryGateTests(PackageTestCase):
    def test_registry_checks_wait_for_the_release_tag(self):
        root, _ = self.package()
        commit(root)
        self.assertFalse(docs_validator.released_tag_exists(root))  # no dated release
        put(root, "CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n## [0.1.0] - 2026-12-04\n")
        commit(root, "chore(release): v0.1.0")
        self.assertFalse(docs_validator.released_tag_exists(root))  # the release PR: no tag yet
        from kit.util import git
        git(["tag", "v0.1.0"], root)
        self.assertTrue(docs_validator.released_tag_exists(root))
