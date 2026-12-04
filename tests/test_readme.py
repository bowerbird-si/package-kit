from kit import readme
from kit.util import KitError

from helpers import PackageTestCase, put, replace


class ReadmeTests(PackageTestCase):
    def test_write_refills_markers_and_is_idempotent(self):
        root, cfg = self.package()
        original = (root / "README.md").read_text()
        replace(root, "README.md", "| partial |", "| stale |")
        replace(root, "README.md", "1 tests", "99 tests")
        self.assertEqual(readme.stale_sections(root, cfg), ["counts", "parity"])
        self.assertCountEqual(readme.write(root, cfg), ["counts", "parity"])
        self.assertEqual((root / "README.md").read_text(), original)
        self.assertEqual(readme.write(root, cfg), [])
        self.assertEqual(readme.stale_sections(root, cfg), [])

    def test_missing_required_markers_are_reported_without_rewriting(self):
        root, cfg = self.package()
        path = replace(root, "README.md", "<!-- /kit:parity -->", "")
        replace(root, "README.md", "<!-- kit:compatibility -->", "")
        content = path.read_text()
        self.assertEqual(readme.stale_sections(root, cfg), ["compatibility", "parity"])
        with self.assertRaisesRegex(KitError, "lacks the markers for compatibility, parity"):
            readme.write(root, cfg)
        self.assertEqual(path.read_text(), content)

    def test_rust_counts_tests_fuzz_and_parity_fixtures(self):
        root, cfg = self.package()
        tests = "#[test]\nfn sync_test() {}\n#[tokio::test]\nasync fn async_test() {}\n"
        put(root, "tests/demo.rs", tests)
        put(root, "fuzz/fuzz_targets/demo.rs", "fn main() {}\n")
        replace(root, "parity.toml", "count = 0", "count = 1204")
        for path in (".agents/demo.rs", "vendor/demo.rs", "extra/vendor/demo.rs"):
            put(root, path, tests)
        self.assertEqual(readme.counts(root, cfg),
                         "3 tests · 1,204 PHP fixtures · 1 fuzz target (counted by `kit readme`)")

    def test_go_counts_tests_examples_and_fuzz_functions(self):
        root, cfg = self.package("go", "original")
        tests = "func TestAnother() {}\nfunc ExampleAnother() {}\nfunc FuzzAnother() {}\n"
        put(root, "extra_test.go", tests)
        for path in (".agents/demo_test.go", "vendor/demo_test.go", "extra/vendor/demo_test.go"):
            put(root, path, tests)
        self.assertEqual(readme.counts(root, cfg), "4 tests · 1 fuzz target (counted by `kit readme`)")
