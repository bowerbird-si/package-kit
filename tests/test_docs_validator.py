import os
import sys
import unittest
from unittest.mock import patch

from kit import docs_validator, oss_check
from kit.util import KitError

from helpers import PackageTestCase, commit, put

STUB = """\
from fixture_validator_dependency import SITE
ECOSYSTEMS = {"laravel-rust"}
class SyncError(Exception):
    pass
def parse_package(entry, source, visibility, require_ref):
    assert (source, visibility, require_ref) == ("kit.toml", "public", False)
    assert entry["ecosystem"] == "laravel-rust", entry
    assert entry["based_on"][0]["name"] == "mews/captcha", entry
    return entry
def build_package(package, root, site):
    assert site == SITE
    assert package["docs_dir"] == "docs"
    assert (root / "docs" / "index.md").is_file()
    assert (BUILD / "twins").is_dir()
    CONTENT.mkdir()
    (CONTENT / "index.md").write_text("temporary output")
    raise SyncError("  docs/index.md: missing title\\n\\n docs/other.md: broken link  ")
"""


class DocsValidatorTests(PackageTestCase):
    def test_cached_validator_reports_each_error_without_writing_to_cache(self):
        root, cfg = self.package()
        cache = self.scratch / "cache"
        checkout = cache / f"docs-{oss_check.DOCS_PIN}"
        put(checkout, "scripts/sync.py", STUB)
        put(checkout, "scripts/fixture_validator_dependency.py", 'SITE = "https://oss.bowerbird.si"\n')

        def snapshot():
            return {p.relative_to(cache): (None if p.is_dir() else p.read_bytes()) for p in cache.rglob("*")}

        before = snapshot()
        self.addCleanup(sys.modules.pop, "fixture_validator_dependency", None)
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
