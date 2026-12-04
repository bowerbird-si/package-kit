import re
import unittest
from unittest.mock import patch

from kit import names, oss_check

from helpers import PackageTestCase, commit, put

TEST_HASHES = frozenset(names.digest(word) for word in ("jane", "van placeholder"))


class NameMatchingTests(unittest.TestCase):
    def test_detects_word_and_adjacent_pair(self):
        for text in ("Jane", "JANE VAN PLACEHOLDER", "By Van Placeholder",
                     "van-placeholder", "van\nPlaceholder"):
            with self.subTest(text=text):
                self.assertTrue(names.contains(text, TEST_HASHES))

    def test_ignores_substrings_and_individual_surname_words(self):
        for text in ("Janet", "vanplaceholder", "van", "Placeholder", "van another placeholder"):
            with self.subTest(text=text):
                self.assertFalse(names.contains(text, TEST_HASHES))

    def test_real_list_is_nonempty_and_contains_only_digests(self):
        self.assertTrue(names.load())
        for line in names.LIST.read_text().splitlines():
            digest = line.partition("#")[0].strip()
            if digest:
                self.assertIsNotNone(re.fullmatch(r"[0-9a-f]{64}", digest))


class NameCheckTests(PackageTestCase):
    def test_privacy_reports_blocked_name_at_its_line(self):
        root, cfg = self.package()
        put(root, "docs/byline.md", "# Credit\nJane Van Placeholder\n")
        report = oss_check.Report()
        with patch.object(names, "blocked", return_value=TEST_HASHES):
            oss_check.check_privacy(root, cfg, report, ["docs/byline.md"])
        self.assertEqual([(f.rule, f.where, f.message) for f in report.errors],
                         [("privacy", "docs/byline.md:2", "a blocked personal name")])

    def test_commits_flag_author_committer_and_message(self):
        root, _ = self.package()
        commit(root)
        for i, kwargs in enumerate((
            {"author": "Jane Van Placeholder"},
            {"committer": "Jane Van Placeholder"},
            {"message": "test: credit Van-Placeholder"},
        )):
            with self.subTest(kwargs=kwargs):
                put(root, "change.txt", str(i))
                commit(root, **kwargs)
                report = oss_check.Report()
                with patch.object(names, "blocked", return_value=TEST_HASHES):
                    oss_check.check_commits(root, report, "HEAD^..HEAD")
                self.assertEqual([f.rule for f in report.errors], ["commits"])
                self.assertRegex(report.errors[0].where, r"^[0-9a-f]{12}$")
