import unittest

from kit import config, stats
from kit.util import KitError

from helpers import PackageTestCase, put, replace


class StatsTests(PackageTestCase):
    def test_collect_reports_the_package_facts(self):
        root, _ = self.package()
        put(root, "CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n## [0.2.0] - 2026-12-20\n\n## [0.1.0] - 2026-12-10\n")
        data = stats.collect(root)
        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["latest_release"], {"version": "0.2.0", "date": "2026-12-20"})
        self.assertEqual(data["parity"]["level"], "partial")
        self.assertGreaterEqual(data["counts"]["tests"], 1)
        self.assertEqual(data["compatibility"]["toolchain"], {"rust": "1.99"})

    def test_unmaintained_needs_lifecycle(self):
        root, _ = self.package()
        replace(root, "kit.toml", 'maintenance = "active"', 'maintenance = "unmaintained"')
        with self.assertRaisesRegex(KitError, r"\[lifecycle\]"):
            config.load(root)
        with open(root / "kit.toml", "a") as f:
            f.write('\n[lifecycle]\nlast_supported_framework = "laravel-rust 0.2"\nsuccessor = "none"\n'
                    'security_reports = "Until 2027-06-30, through private vulnerability reporting."\n')
        self.assertEqual(config.load(root).lifecycle["successor"], "none")


if __name__ == "__main__":
    unittest.main()
