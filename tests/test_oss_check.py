import io
import json
import re
import unittest
import os
import shutil
import subprocess
import tomllib
from pathlib import Path
from unittest.mock import patch

from kit import config, names, new, oss_check, parity, readme, release_setup
from kit.util import KitError, git, tracked_files

from helpers import NON_PLACEHOLDER_DOMAIN, UPSTREAM, PackageTestCase, commit, put, replace

WORKFLOW = ".github/workflows/ci.yml"
LIB = "crates/laravel-rust-demo/src/lib.rs"
MANIFEST = "crates/laravel-rust-demo/Cargo.toml"
ADDRESS = "@".join(("contact", NON_PLACEHOLDER_DOMAIN))


class Checks(PackageTestCase):
    def check(self, check, *args):
        report = oss_check.Report()
        check(self.root, config.load(self.root), report, *args)
        return report.errors

    def assertFinding(self, findings, rule, pattern, where=None):
        matching = [f for f in findings if f.rule == rule and (where is None or f.where == where)]
        self.assertRegex("\n".join(f.message for f in matching), pattern, [str(f) for f in findings])


class ListingTests(PackageTestCase):
    def test_released_unlisted_warning_and_catalogue_deduplication(self):
        root, cfg = self.package("rust", "original")
        catalogue = f'[[package]]\nslug = "{cfg.slug}"\n'.encode()

        def findings(network=False):
            with (patch.object(oss_check, "check_github"),
                  patch.object(oss_check, "check_docs"),
                  patch.object(oss_check, "check_generated"),
                  patch.object(oss_check.urllib.request, "urlopen", return_value=io.BytesIO(catalogue))):
                report = oss_check.run_checks(root, network=network)
            return [f for f in report.findings if f.rule == "listing"]

        self.assertEqual(findings(), [])
        self.assertIn("the docs site lists this package", findings(network=True)[0].message)
        put(root, "CHANGELOG.md", "## [0.1.0] - 2026-12-01\n")
        for network in (False, True):
            with self.subTest(network=network):
                self.assertEqual([(f.warning, f.where, f.message) for f in findings(network)], [
                    (True, "kit.toml", "the package is released but `[readme] listed = false`; "
                                       "set it to true so the docs site can list it"),
                ])
        replace(root, "kit.toml", "listed = false", "listed = true")
        self.assertEqual(findings(network=True), [])
        catalogue = b""
        self.assertIn("the docs catalogue doesn't list this package yet", findings(network=True)[0].message)


class PrivacyTests(Checks):
    def setUp(self):
        super().setUp()
        self.root, _ = self.package()

    def scan(self):
        with patch.object(names, "blocked", return_value=frozenset()):
            return self.check(oss_check.check_privacy, tracked_files(self.root))

    def test_publisher_copy_in_readme_docs_metadata_and_comments(self):
        for path, prefix in (("README.md", "Contact "), ("docs/contact.md", "# Contact "),
                             ("Cargo.toml", "# Contact "), (LIB, "// Contact ")):
            put(self.root, path, f"{prefix}{ADDRESS}\n")
        errors = self.scan()
        self.assertEqual({(f.rule, f.where, f.message) for f in errors}, {
            ("privacy", f"{path}:1", "an email address in publisher copy")
            for path in ("README.md", "docs/contact.md", "Cargo.toml", LIB)
        })

    def test_excludes_notices_locks_fixtures_vendored_skills_and_configured_paths(self):
        put(self.root, "kit.toml", (self.root / "kit.toml").read_text() +
            '\n[oss_check]\nthird_party = ["bundled/**"]\n')
        for path in ("NOTICE", "Cargo.lock", "crates/demo/Cargo.lock", "go.sum",
                     "conformance/tables/fixtures/rows.json", "conformance/fixtures/data.json",
                     ".agents/skills/extra/SKILL.md", "bundled/source.rs"):
            put(self.root, path, ADDRESS)
        self.assertEqual(self.scan(), [])

    def test_placeholder_domains_and_retina_image_pass(self):
        lines = ["@".join(("demo", domain)) for domain in
                 ("example.com", "sub.example.com", "service.test", "some.invalid")]
        put(self.root, "README.md", "\n".join([*lines, "![Logo](logo@2x.png)"]))
        self.assertEqual(self.scan(), [])

    def test_mailto_fails_even_for_placeholder_address(self):
        put(self.root, "README.md", f"[Contact](mailto:{'@'.join(('contact', 'example.com'))})")
        errors = self.scan()
        self.assertEqual(len(errors), 1)
        self.assertFinding(errors, "privacy", "mailto:", "README.md:1")

    def test_domains_that_only_resemble_exclusions_are_flagged(self):
        lines = ["@".join(("contact", domain)) for domain in ("notexample.com", "site.css", "site.png")]
        put(self.root, "README.md", "\n".join(lines))
        self.assertEqual([f.where for f in self.scan()], [f"README.md:{n}" for n in range(1, 4)])

    def test_binary_and_oversized_files_are_skipped_with_bounded_reads(self):
        binary = self.root / "binary.txt"
        binary.write_bytes(ADDRESS.encode() + b"x" * 4096 + b"\0")
        put(self.root, "large.txt", ADDRESS + "x" * 2_000_000)
        with patch("pathlib.Path.read_bytes", side_effect=AssertionError("unbounded read")):
            self.assertEqual(self.scan(), [])


class ContentTests(Checks):
    def setUp(self):
        super().setUp()
        self.root, _ = self.package()

    def test_licence_requirements(self):
        path = self.root / "LICENSE"
        original = path.read_text()
        path.unlink()
        self.assertFinding(self.check(oss_check.check_licence, False), "licence", "LICENSE is missing")
        path.write_text("Another licence\nCopyright (c) 2026 Bowerbird SI\n")
        self.assertFinding(self.check(oss_check.check_licence, False), "licence", "must be the MIT licence")
        for holder in ("Example Project", "Bowerbird SI Foundation"):
            with self.subTest(holder=holder):
                path.write_text(original.replace("Bowerbird SI", holder))
                self.assertFinding(self.check(oss_check.check_licence, False), "licence", "copyright line")
        path.write_text(original)
        replace(self.root, "Cargo.toml", 'license = "MIT"', 'license = "BSD-2-Clause"')
        replace(self.root, "Cargo.toml", 'authors = ["Bowerbird SI"]', 'authors = ["Example Project"]')
        errors = self.check(oss_check.check_licence, False)
        self.assertFinding(errors, "licence", 'license = "MIT" is required', MANIFEST)
        self.assertFinding(errors, "licence", "authors must be", MANIFEST)

    def test_disclaimer_required_in_readme_docs_index_and_crate_description(self):
        for rel in ("README.md", "docs/index.md"):
            replace(self.root, rel, oss_check.DISCLAIMER, "")
            self.assertFinding(self.check(oss_check.check_wording), "wording", "must say", rel)
        replace(self.root, MANIFEST, oss_check.DISCLAIMER, "")
        self.assertFinding(self.check(oss_check.check_manifest_metadata), "wording", "description", MANIFEST)

    def test_trust_line_follows_opt_in(self):
        path = self.root / "README.md"
        text = path.read_text()
        path.write_text(text + "\n" + oss_check.TRUST_LINE)
        self.assertFinding(self.check(oss_check.check_wording), "wording", "shows the trust line, but trust_line is false")
        path.write_text(text)
        replace(self.root, "kit.toml", "trust_line = false", "trust_line = true")
        self.assertFinding(self.check(oss_check.check_wording), "wording", "README lacks the trust line")
        path.write_text(text + "\n" + oss_check.TRUST_LINE)
        self.assertEqual(self.check(oss_check.check_wording), [])

    def test_voice_preserves_prose_and_ignores_code_quotations_and_destinations(self):
        put(self.root, "docs/voice.md", (
            "# Heading 😀\n"
            "[A robust label](guide.md)\n"
            "````rust\n~~~\n```\nrobust\n````\n"
            "~~~\n```rust\nrobust\n~~~\n"
            "``robust with ` embedded`` and `seamless`\n"
            "> Robust is an upstream quote.\n"
            "[Read it](../robust_(Bowerbird).md) and https://example.com/robust/Bowerbird\n"
            "[Read it](https://example.com/info?utm_source=guide)\n"
        ))
        errors = self.check(oss_check.check_wording)
        self.assertEqual([(f.rule, f.where) for f in errors],
                         [("voice", "docs/voice.md:1"), ("voice", "docs/voice.md:2"),
                          ("wording", "docs/voice.md:15")])
        self.assertFinding(errors, "voice", "emoji")
        self.assertFinding(errors, "voice", "banned word 'robust'")
        self.assertFinding(errors, "wording", "UTM")

    def test_bowerbird_product_name_requires_opt_in(self):
        put(self.root, "docs/project.md", "Bowerbird SI, bowerbird-si and https://example.com/Bowerbird\n"
            "Bowerbird uses the package.\n")
        errors = self.check(oss_check.check_wording)
        self.assertEqual([f.where for f in errors], ["docs/project.md:2"])
        self.assertFinding(errors, "wording", "name Bowerbird only")
        replace(self.root, "kit.toml", "used_in_bowerbird = false", "used_in_bowerbird = true")
        self.assertEqual(self.check(oss_check.check_wording), [])


class BadgeTests(Checks):
    def setUp(self):
        super().setUp()
        self.root, self.cfg = self.package()

    def kinds(self, root=None, cfg=None):
        return [b[0] for b in readme.badge_list(root or self.root, cfg or self.cfg)]

    def test_generated_row_passes_and_is_one_line(self):
        self.assertEqual(self.check(oss_check.check_badges), [])
        self.assertEqual(len(readme.badges(self.root, self.cfg).splitlines()), 1)

    def test_fixed_order_before_and_after_a_release(self):
        self.assertEqual(self.kinds(), [
            "ci", "status", "docs", "parity", "toolchain", "licence", "safety", "community",
        ])
        replace(self.root, "CHANGELOG.md", "## [Unreleased]", "## [Unreleased]\n\n## [0.1.0] - 2026-12-04")
        replace(self.root, "kit.toml", 'status = "pre-release"', 'status = "alpha"')
        cfg = config.load(self.root)
        # Eight signal candidates for a released Rust port: the MIT badge gives way.
        self.assertEqual(self.kinds(cfg=cfg), [
            "ci", "status", "registry", "docs", "parity", "toolchain", "safety", "community",
        ])
        go, go_cfg = self.package("go", "original")
        self.assertEqual(self.kinds(go, go_cfg), ["ci", "status", "docs", "toolchain", "licence", "community"])

    def test_community_badge_is_static_and_last_with_seven_signals(self):
        row = readme.badge_list(self.root, self.cfg)
        self.assertEqual(len(row[:-1]), readme.BADGE_LIMIT)
        self.assertEqual(row[-1], (
            "community", "Discord", "https://img.shields.io/badge/community-Discord-5865F2?style=flat&logo=discord",
            "https://bowerbird.si/community",
        ))

    def test_values_come_from_the_repository(self):
        row = readme.badges(self.root, self.cfg)
        self.assertIn("parity-partial%20%C2%B7%200%20fixtures-yellow", row)
        self.assertIn("status-pre--release-orange", row)
        self.assertIn("MSRV-1.99-blue", row)
        replace(self.root, "Cargo.toml", 'rust-version = "1.99"', 'rust-version = "1.100"')
        self.assertFinding(self.check(oss_check.check_generated), "readme", "badges")

    def test_status_must_match_the_release_state(self):
        replace(self.root, "kit.toml", 'status = "pre-release"', 'status = "beta"')
        self.assertFinding(self.check(oss_check.check_badges), "badges", "no dated release")
        replace(self.root, "kit.toml", 'status = "beta"', 'status = "pre-release"')
        # The release PR adds the dated section before any tag exists; it may already say alpha.
        replace(self.root, "CHANGELOG.md", "## [Unreleased]", "## [Unreleased]\n\n## [0.1.0] - 2026-12-04")
        self.assertFinding(self.check(oss_check.check_badges), "badges", "has a dated release")
        replace(self.root, "kit.toml", 'status = "pre-release"', 'status = "alpha"')
        self.assertEqual(self.check(oss_check.check_badges), [])
        commit(self.root)
        git(["tag", "v0.1.0"], self.root)  # the tag changes nothing: the badges stay the same
        self.assertEqual(self.check(oss_check.check_badges), [])

    def test_badges_outside_the_row_or_a_row_not_under_the_title_fail(self):
        text = (self.root / "README.md").read_text()
        extra = "[![Stars](https://example.com/stars.svg)](https://example.com/stars)"
        put(self.root, "README.md", text.replace("<!-- /kit:badges -->", "<!-- /kit:badges -->\n" + extra, 1))
        self.assertFinding(self.check(oss_check.check_badges), "badges", "outside the generated row")
        put(self.root, "README.md", text.replace("<!-- kit:badges -->", "Intro.\n\n<!-- kit:badges -->", 1))
        self.assertFinding(self.check(oss_check.check_badges), "badges", "directly under the title")

    def test_unsafe_badge_needs_evidence_and_never_on_security_packages(self):
        replace(self.root, LIB, "#![forbid(unsafe_code)]", "")
        replace(self.root, "Cargo.toml", 'unsafe_code = "forbid"', 'unsafe_code = "warn"')
        self.assertNotIn("safety", self.kinds())
        replace(self.root, "Cargo.toml", 'unsafe_code = "warn"', 'unsafe_code = "forbid"')
        replace(self.root, "kit.toml", "security_sensitive = false", "security_sensitive = true")
        self.assertNotIn("safety", self.kinds(cfg=config.load(self.root)))


class RustTests(Checks):
    def setUp(self):
        super().setUp()
        self.root, _ = self.package()

    def test_rust_lints_can_be_declared_in_library_or_inherited_workspace(self):
        lib = (self.root / LIB).read_text()
        manifest = (self.root / "Cargo.toml").read_text()
        for lint, level in (("unsafe_code", "forbid"), ("missing_docs", "deny")):
            with self.subTest(lint=lint):
                attr = f"#![{level}({lint})]"
                setting = f'{lint} = "{level}"'
                put(self.root, LIB, lib.replace(attr, ""))
                put(self.root, "Cargo.toml", manifest)
                self.assertEqual(self.check(oss_check.check_rust_code), [])
                replace(self.root, "Cargo.toml", setting, "")
                self.assertFinding(self.check(oss_check.check_rust_code), "code", lint, LIB)
                put(self.root, LIB, lib)
                self.assertEqual(self.check(oss_check.check_rust_code), [])

    def test_rust_workspace_lints_must_apply_and_attributes_must_be_active(self):
        replace(self.root, LIB, "#![forbid(unsafe_code)]", "// #![forbid(unsafe_code)]")
        replace(self.root, MANIFEST, "[lints]\nworkspace = true", "")
        self.assertFinding(self.check(oss_check.check_rust_code), "code", "unsafe_code", LIB)

    def test_rust_clippy_denies_unwrap_and_expect(self):
        for lint in ("unwrap_used", "expect_used"):
            replace(self.root, "Cargo.toml", f'{lint} = "deny"', f'{lint} = "warn"')
        errors = self.check(oss_check.check_rust_code)
        self.assertEqual(len(errors), 2)
        for lint in ("unwrap_used", "expect_used"):
            self.assertFinding(errors, "code", lint, "Cargo.toml")

    def test_rust_registry_urls(self):
        replace(self.root, "Cargo.toml", "https://oss.bowerbird.si/demo/", "https://example.com/")
        replace(self.root, "Cargo.toml", "https://github.com/bowerbird-si/laravel-rust-demo", "https://example.com/")
        replace(self.root, MANIFEST, "https://docs.rs/laravel-rust-demo", "https://example.com/")
        errors = self.check(oss_check.check_manifest_metadata)
        self.assertEqual(len(errors), 3)
        for field in ("homepage", "documentation", "repository"):
            self.assertFinding(errors, "metadata", field, MANIFEST)


class CratesIoMetadataTests(Checks):
    def setUp(self):
        super().setUp()
        self.root, _ = self.package("rust", "original")
        self.scaffold = (self.root / MANIFEST).read_text()

    def set_field(self, field, value):
        put(self.root, MANIFEST, re.sub(rf"(?m)^{field} = .*$",
                                      lambda _: f"{field} = {json.dumps(value, ensure_ascii=False)}", self.scaffold))

    def findings(self):
        return [f for f in self.check(oss_check.check_manifest_metadata) if f.rule == "crates-io"]

    def test_scaffold_and_five_supported_keywords_pass_but_six_fail(self):
        self.assertEqual(self.findings(), [])
        five = ["x" * 20, "3d", "C++", "a_b", "a-b"]
        self.set_field("keywords", five)
        self.assertEqual(self.findings(), [])
        self.set_field("keywords", five + ["extra"])
        self.assertFinding(self.findings(), "crates-io", r"laravel-rust-demo: `keywords`.*at most 5", MANIFEST)

    def test_rejects_long_or_invalid_keyword(self):
        for keyword, message in (("x" * 21, "at most 20"), ("vendor.name", "use only ASCII"),
                                 ("_example", "start with an ASCII"), ("é", "start with an ASCII"),
                                 ("", "start with an ASCII")):
            with self.subTest(keyword=keyword):
                self.set_field("keywords", [keyword])
                self.assertFinding(self.findings(), "crates-io", rf"`keywords`.*{message}", MANIFEST)

    def test_rejects_too_many_categories_and_unknown_slugs(self):
        five = ["algorithms", "aerospace::drones", "development-tools", "web-programming", "encoding"]
        self.set_field("categories", five)
        self.assertEqual(self.findings(), [])
        self.set_field("categories", five + ["accessibility"])
        self.assertFinding(self.findings(), "crates-io", r"`categories`.*at most 5", MANIFEST)
        self.set_field("categories", ["Web-programming"])
        self.assertFinding(self.findings(), "crates-io", r"`categories`.*unknown slug 'Web-programming'", MANIFEST)

    def test_inherited_metadata_is_checked_and_private_crates_are_skipped(self):
        replace(self.root, "Cargo.toml", "[workspace.package]",
                '[workspace.package]\nkeywords = ["too.long"]\ncategories = ["not-a-slug"]')
        manifest = re.sub(r"(?m)^(keywords|categories) = .*$", r"\1.workspace = true", self.scaffold)
        put(self.root, MANIFEST, manifest)
        self.assertFinding(self.findings(), "crates-io", r"`keywords`.*too.long", MANIFEST)
        self.assertFinding(self.findings(), "crates-io", r"`categories`.*not-a-slug", MANIFEST)
        for setting in ("publish = false", "publish = []", "publish.workspace = true"):
            with self.subTest(setting=setting):
                if setting.endswith("true"):
                    replace(self.root, "Cargo.toml", "[workspace.package]", "[workspace.package]\npublish = false")
                put(self.root, MANIFEST, manifest.replace("[package]", f"[package]\n{setting}"))
                self.assertEqual(self.findings(), [])

    def test_description_limit_is_in_utf8_bytes(self):
        self.set_field("description", "é" * 500)
        self.assertEqual(self.findings(), [])
        self.set_field("description", "é" * 500 + "x")
        self.assertFinding(self.findings(), "crates-io", r"`description` is 1001 UTF-8 bytes.*1000", MANIFEST)

    def test_readme_nul_and_metadata_budget(self):
        readme = str(Path(MANIFEST).with_name("README.md"))
        put(self.root, readme, "bad\0readme")
        self.assertFinding(self.findings(), "crates-io", r"`readme` contains a NUL", MANIFEST)
        # Escaped newlines take two bytes each in the JSON publish header.
        put(self.root, readme, "\n" * 524288)
        self.assertFinding(self.findings(), "crates-io", r"`readme`.*1048576-byte", MANIFEST)


class WorkflowTests(Checks):
    def setUp(self):
        super().setUp()
        self.root, cfg = self.package()
        self.pin = cfg.kit_commit
        self.workflow = (self.root / WORKFLOW).read_text()

    def test_action_pins_require_full_sha_and_version_comment(self):
        for ref, pattern in (("actions/checkout@v4", "pin actions/checkout by full"),
                             ("actions/checkout@" + "a" * 40, "add the version as a comment"),
                             ("actions/checkout@" + "a" * 40 + " #", "add the version as a comment")):
            with self.subTest(ref=ref):
                put(self.root, WORKFLOW, self.workflow +
                    f"  test:\n    runs-on: ubuntu-24.04\n    steps:\n      - uses: {ref}\n")
                self.assertFinding(self.check(oss_check.check_workflows), "workflows", pattern)

    def test_missing_permissions_inherit_and_kit_pin_mismatch(self):
        replace(self.root, WORKFLOW, "permissions:\n  contents: read\n\n", "")
        replace(self.root, WORKFLOW, self.pin, "b" * 40)
        path = self.root / WORKFLOW
        path.write_text(path.read_text() + '    secrets: "inherit"\n')
        errors = self.check(oss_check.check_workflows)
        self.assertFinding(errors, "workflows", "top-level `permissions:`", WORKFLOW)
        self.assertFinding(errors, "workflows", "secrets: inherit", WORKFLOW)
        self.assertFinding(errors, "pin", "but kit.toml pins")

    def test_forbidden_events_in_common_yaml_forms(self):
        for event, pattern in (("schedule", "no scheduled workflows"),
                               ("pull_request_target", "pull_request_target is not allowed")):
            for triggers in (f"on: {event}", f"on: [push, '{event}']", f"'on':\n  {event}:"):
                with self.subTest(triggers=triggers):
                    self.with_triggers(triggers)
                    self.assertFinding(self.check(oss_check.check_workflows), "workflows", pattern)

    def with_triggers(self, triggers, extra=""):
        start, tail = self.workflow.split("on:\n  push:", 1)
        put(self.root, WORKFLOW, start + triggers + "\n\npermissions:" + tail.split("permissions:", 1)[1] + extra)

    def test_secrets_in_pull_request_workflows(self):
        for triggers in ("on: [push, pull_request]", "on: pull_request", "on:\n  pull_request:",
                         '"on": "pull_request"', "on:\n  - push\n  - pull_request # fork checks",
                         "on:\n- push\n- 'pull_request'"):
            for ref in ("secrets.DEMO", "secrets['DEMO']"):
                with self.subTest(triggers=triggers, ref=ref):
                    self.with_triggers(triggers, f"    with:\n      demo: ${{{{ {ref} }}}}\n")
                    self.assertFinding(self.check(oss_check.check_workflows), "workflows",
                                       "no secrets in workflows that run on pull requests", WORKFLOW)

    def test_push_only_secrets_and_event_names_in_comments_pass(self):
        self.with_triggers("on: push # pull_request, pull_request_target, schedule:", (
            "    with:\n      demo: ${{ secrets.DEMO }}\n"
            "      # secrets: inherit\n"
        ))
        self.assertEqual(self.check(oss_check.check_workflows), [])

    def test_dependency_bots_are_rejected(self):
        for name in ("renovate.json", ".github/dependabot.yml"):
            put(self.root, name, "")
        errors = self.check(oss_check.check_workflows)
        for name in ("renovate.json", ".github/dependabot.yml"):
            self.assertFinding(errors, "workflows", "no dependency bots", name)


class LayoutTests(Checks):
    def setUp(self):
        super().setUp()
        self.root, _ = self.package("go", "original")

    def test_agents_link_and_required_layout(self):
        put(self.root, "CLAUDE.md", "Keep a separate copy of the instructions.")
        shutil.rmtree(self.root / ".agents")
        self.assertTrue((self.root / ".claude/skills").is_symlink())
        self.assertEqual(os.readlink(self.root / ".claude/skills"), "../.agents/skills")
        (self.root / "docs/index.md").unlink()
        (self.root / "SUPPORT.md").unlink()
        shutil.rmtree(self.root / "design")
        errors = self.check(oss_check.check_agents)
        self.assertFinding(errors, "agents", "contain only", "CLAUDE.md")
        self.assertFinding(errors, "agents", "symlink", ".claude/skills")
        self.assertFinding(errors, "layout", "docs/index.md is missing")
        self.assertFinding(errors, "layout", "SUPPORT.md is missing")
        self.assertFinding(errors, "layout", "original packages.*design/")

    def test_vendored_skill_edits_and_extra_files_fail_but_package_skill_passes(self):
        put(self.root, ".agents/skills/demo/SKILL.md", "# Demo\n")
        self.assertEqual(self.check(oss_check.check_vendored), [])
        put(self.root, ".agents/skills/readme/SKILL.md", "# Changed\n")
        put(self.root, ".agents/skills/readme/extra.md", "# Extra\n")
        errors = self.check(oss_check.check_vendored)
        self.assertEqual(len(errors), 2)
        self.assertFinding(errors, "skills", "readme/SKILL.md differs")
        self.assertFinding(errors, "skills", "readme/extra.md is not in the pinned kit")


class SecurityPolicyTests(Checks):
    def setUp(self):
        super().setUp()
        self.root, _ = self.package("go", "original")

    def test_unreleased_scaffold_passes_even_with_a_tag(self):
        replace(self.root, "docs/index.md", "Generate demo values.",
                "Generate demo values with a compact helper for Go applications.")
        commit(self.root)
        git(["tag", "v0.1.0"], self.root)
        self.assertEqual(oss_check.run_checks(self.root).errors, [])

    def test_released_package_needs_a_version_row_even_without_a_tag(self):
        put(self.root, "CHANGELOG.md", "## [Unreleased]\n\n## [1.2.3] - 2026-12-01\n")
        policy = self.root / "SECURITY.md"
        text = policy.read_text()
        for row in ("| unreleased | — |", "|unreleased| –|", "| unreleased| - |", "",
                    "| 1.2.x | Current |\n| unreleased | — |"):
            with self.subTest(row=row):
                policy.write_text(text.replace("| unreleased | — |", row))
                errors = oss_check.run_checks(self.root).errors
                self.assertFinding(errors, "security", r"\| 1\.2\.x \| until the next minor release \|", "SECURITY.md")

    def test_released_package_accepts_a_custom_support_table(self):
        put(self.root, "CHANGELOG.md", "## [1.2.3] - 2026-12-01\n")
        put(self.root, "SECURITY.md", "# Security policy\n\n## Supported versions\n\n"
            "| Version | Support | Supported until |\n| --- | --- | --- |\n| 1.2.x | Active | — |\n")
        self.assertFalse([f for f in oss_check.run_checks(self.root).errors if f.rule == "security"])

    def test_missing_policy_is_reported_by_layout(self):
        put(self.root, "CHANGELOG.md", "## [1.2.3] - 2026-12-01\n")
        (self.root / "SECURITY.md").unlink()
        errors = oss_check.run_checks(self.root).errors
        self.assertFinding(errors, "layout", r"SECURITY\.md is missing")
        self.assertFalse([f for f in errors if f.rule == "security"])


class AiAttributionTests(unittest.TestCase):
    def test_ai_trailers_and_generated_lines_fail(self):
        for line in ["Co-Authored-By: Claude Opus 5.5 <agent@example.com>",
                     "Co-authored-by: Copilot <copilot@example.com>",
                     "co-authored-by: codex <codex@example.com>",
                     "🤖 Generated with [Claude Code](https://claude.com/claude-code)",
                     "Generated by ChatGPT"]:
            with self.subTest(line=line):
                self.assertTrue(oss_check.AI_TRAILER_RE.search(line) or oss_check.GENERATED_WITH_RE.search(line))

    def test_human_trailers_pass(self):
        for line in ["Co-authored-by: A Contributor <someone@example.com>",
                     "Generated with the PHP oracle in conformance/php", "Signed-off-by: Bowerbird SI"]:
            with self.subTest(line=line):
                self.assertFalse(oss_check.AI_TRAILER_RE.search(line) or oss_check.GENERATED_WITH_RE.search(line))


class AuditNoiseTests(PackageTestCase):
    def test_addresses_in_test_data_pass_but_names_do_not(self):
        root, cfg = self.package()
        put(root, "conformance/cases/str.json", '{"args": ["someone@realdomain.biz", "mailto:x@realdomain.biz"]}\n')
        put(root, "crates/laravel-rust-demo/tests/inputs.rs", 'const A: &str = "a@realdomain.biz";\n')
        r = oss_check.Report()
        oss_check.check_privacy(root, cfg, r, tracked_files(root))
        self.assertEqual([f for f in r.errors if f.rule == "privacy"], [])
        test_list = frozenset({names.digest("jane")})
        with patch.object(names, "blocked", lambda: test_list):
            put(root, "conformance/cases/who.json", '{"args": ["Jane"]}\n')
            r = oss_check.Report()
            oss_check.check_privacy(root, cfg, r, tracked_files(root))
        self.assertTrue(any("personal name" in f.message for f in r.errors))

    def test_doc_comments_are_publisher_copy(self):
        root, cfg = self.package()
        put(root, "crates/laravel-rust-demo/src/extra.rs", '/// Ask a@realdomain.biz.\nconst B: &str = "b@realdomain.biz";\n')
        r = oss_check.Report()
        oss_check.check_privacy(root, cfg, r, tracked_files(root))
        self.assertEqual([f.where for f in r.errors], ["crates/laravel-rust-demo/src/extra.rs:1"])

    def test_publish_workspace_false_is_internal(self):
        root, cfg = self.package()
        replace(root, "Cargo.toml", 'authors = ["Bowerbird SI"]', 'authors = ["Bowerbird SI"]\npublish = false')
        put(root, "crates/internal/Cargo.toml", '[package]\nname = "internal"\nversion = "0.1.0"\npublish.workspace = true\n')
        put(root, "crates/internal/src/lib.rs", "")
        _, members = oss_check.cargo_manifests(root)
        internal = [m for _, m in members if m["package"]["name"] == "internal"][0]
        self.assertFalse(oss_check.publishable(internal))
        self.assertFalse(oss_check.publishable({"package": {"publish": []}}))


class ContributorCommitTests(PackageTestCase):
    def test_ai_trailers_fail_only_on_maintainer_commits(self):
        root, cfg = self.package()
        commit(root)
        base = git(["rev-parse", "HEAD"], root)
        put(root, "notes.txt", "one\n")
        git(["add", "-A"], root)
        git(["-c", "user.name=Outside Contributor", "-c", "user.email=someone@example.com", "commit", "-q", "-m",
             "fix: one\n\nCo-authored-by: Claude <agent@example.com>"], root)
        r = oss_check.Report()
        oss_check.check_commits(root, r, f"{base}..HEAD")
        self.assertEqual(r.errors, [])
        put(root, "notes.txt", "two\n")
        git(["add", "-A"], root)
        git(["-c", "user.name=Bowerbird SI", "-c", "user.email=maintainers@example.com", "commit", "-q", "-m",
             "fix: two\n\nCo-authored-by: Claude <agent@example.com>"], root)
        r = oss_check.Report()
        oss_check.check_commits(root, r, f"{base}..HEAD")
        self.assertEqual(len(r.errors), 1)

    def test_rebased_contributor_commit_and_human_co_authors_pass(self):
        root, cfg = self.package()
        commit(root)
        base = git(["rev-parse", "HEAD"], root)
        put(root, "notes.txt", "one\n")
        git(["add", "-A"], root)
        # An outside author, committed by the maintainers when rebasing, keeps its trailer.
        git(["-c", "user.name=Bowerbird SI", "-c", "user.email=maintainers@example.com", "commit", "-q",
             "--author", "Outside Contributor <someone@example.com>", "-m",
             "fix: one\n\nCo-authored-by: Claude <agent@example.com>"], root)
        put(root, "notes.txt", "two\n")
        git(["add", "-A"], root)
        git(["-c", "user.name=Bowerbird SI", "-c", "user.email=maintainers@example.com", "commit", "-q", "-m",
             "fix: two\n\nCo-authored-by: Cody Example <cody@example.com>"], root)
        r = oss_check.Report()
        oss_check.check_commits(root, r, f"{base}..HEAD")
        self.assertEqual(r.errors, [])


class FindabilityTests(PackageTestCase):
    def test_upstream_topics_use_only_vendor_and_package(self):
        root, cfg = self.package()
        for package, topic in (("mews/captcha", "mews-captcha"),
                               ("github.com/LinuxServer/Heimdall", "linuxserver-heimdall")):
            with self.subTest(package=package):
                if package != "mews/captcha":
                    replace(root, "parity.toml", 'package = "mews/captcha"', f'package = "{package}"')
                    replace(root, "parity.toml", UPSTREAM["url"], f"https://{package}")
                ctx = dict(laravel=True, port=True, independent=False, lang="rust", lang_name="Rust",
                           upstream_package=package, upstream_url=f"https://example.com/{package}", description="A port.")
                new.findability(ctx, "demo")
                self.assertEqual(ctx["topics"].split(), ["laravel", "laravel-rust", "rust", "demo", topic])

                metadata = dict(description=cfg.description, homepage=f"https://oss.bowerbird.si/{cfg.slug}/",
                                topics=ctx["topics"].split())
                with patch.object(release_setup, "GitHub") as github:
                    github.return_value.side_effect = [metadata, {"enabled": True}]
                    report = oss_check.Report()
                    oss_check.check_github(root, cfg, report)
                    self.assertEqual(report.findings, [])

                metadata["topics"] = [t for t in metadata["topics"] if t != topic]
                with patch.object(release_setup, "GitHub") as github:
                    github.return_value.side_effect = [metadata, {"enabled": True}]
                    report = oss_check.Report()
                    oss_check.check_github(root, cfg, report)
                    self.assertEqual([f.message for f in report.errors],
                                     [f"add the repository topics {topic} (and the package's domain)"])

    def test_github_upstream_keywords_ignore_case(self):
        root = self.scratch / "laravel-rust-demo"
        with patch.object(parity, "github_commit", return_value=UPSTREAM["commit"]), \
             patch.object(release_setup, "GitHub", return_value=lambda _: {"license": {"spdx_id": "MIT"}}), \
             patch.object(new, "licence_text", return_value=UPSTREAM["license_text"]):
            code, _, error = self.cli("new", root.name, "--lang", "rust", "--kind", "port", "--dir", str(root),
                                      "--upstream", "github.com/ExampleOrg/SampleApp@v1.0", "--description", "A sample app")
        self.assertEqual(code, 0, error)
        cfg = config.load(root)
        manifest = root / MANIFEST
        scaffold = manifest.read_text()
        self.assertEqual(tomllib.loads(scaffold)["package"]["keywords"], ["laravel", "demo", "sampleapp", "exampleorg"])
        for keyword in ("sampleapp", "ExampleOrg", "demo"):
            with self.subTest(keyword=keyword):
                manifest.write_text(re.sub(r"(?m)^keywords = .*$", f'keywords = ["laravel", "{keyword}"]', scaffold))
                report = oss_check.Report()
                oss_check.check_findability(root, cfg, report)
                expected = ["use one of the PHP package's names in keywords (sampleapp, exampleorg)"] if keyword == "demo" else []
                self.assertEqual([f.message for f in report.findings], expected)

    def test_generated_keywords_and_warnings_share_the_registry_rules(self):
        root = self.scratch / "laravel-rust-demo"
        with patch.object(new, "packagist", return_value=UPSTREAM):
            code, _, error = self.cli("new", root.name, "--lang", "rust", "--kind", "port", "--dir", str(root),
                                      "--upstream", "7.example/string-blade-compiler@1.2.3")
        self.assertEqual(code, 0, error)
        cfg = config.load(root)
        file = root / MANIFEST
        scaffold = file.read_text()
        self.assertEqual(tomllib.loads(scaffold)["package"]["keywords"],
                         ["laravel", "demo", "string-blade-compile", "7-example"])
        report = oss_check.Report()
        oss_check.check_manifest_metadata(root, cfg, report)
        oss_check.check_findability(root, cfg, report)
        self.assertEqual(report.findings, [])

        file.write_text(re.sub(r"(?m)^keywords = .*$",
                               'keywords = ["laravel", "demo", "blade", "templates", "view"]', scaffold))
        oss_check.check_findability(root, cfg, report)
        self.assertEqual([f.message for f in report.findings], [
            "replace a keyword with one of the PHP package's names (string-blade-compile, 7-example); "
            "keep at most 5 keywords",
        ])

    def test_generated_port_is_findable_and_gaps_warn(self):
        root, cfg = self.package()
        r = oss_check.Report()
        oss_check.check_findability(root, cfg, r)
        self.assertEqual(r.findings, [])
        manifest = root / "crates/laravel-rust-demo/Cargo.toml"
        manifest.write_text(re.sub(r"(?m)^keywords = .*$", 'keywords = ["demo"]', manifest.read_text()))
        replace(root, "kit.toml", "Rust port of mews/captcha: ", "")
        r = oss_check.Report()
        oss_check.check_findability(root, config.load(root), r)
        messages = " ".join(f.message for f in r.findings)
        self.assertTrue(all(f.warning for f in r.findings))
        self.assertIn("add `laravel` to keywords", messages)
        self.assertIn("PHP package's names", messages)
        self.assertIn("kit.toml description", messages)

    def test_independent_wording_errors_name_every_description(self):
        for lang, metadata, metadata_text in (
            ("rust", MANIFEST, 'description = "A RuSt PORT OF mews/captcha for generating images."'),
            ("go", "captcha.go", "/* Package demo is a \n Go PORT OF mews/captcha: generate images. */\npackage demo\n"),
        ):
            with self.subTest(lang=lang):
                root, cfg = self.package(lang)
                replace(root, "parity.toml", 'license = "MIT"',
                        'license = "NOASSERTION"\nporting = "independent"')
                if lang == "rust":
                    path = root / metadata
                    path.write_text(re.sub(r"(?m)^description = .*$", metadata_text, path.read_text()))
                else:
                    (root / "doc.go").unlink()
                    put(root, metadata, metadata_text)
                put(root, "README.md", "# Demo\n\nThis is a PORT OF [`Mews/Captcha`](https://example.com/upstream).\n")
                put(root, "docs/index.md", "# Demo\n\nGenerate images. This is a port of `mews/captcha`.\n")
                report = oss_check.Report()
                oss_check.check_findability(root, cfg, report)
                self.assertEqual({f.where for f in report.errors}, {"README.md", "docs/index.md", "kit.toml", metadata})
                self.assertEqual(len(report.errors), 4)
                for finding in report.errors:
                    self.assertIn(f"independent {lang} implementation of the behaviour of", finding.message.lower())

    def test_independent_wording_checks_only_the_readme_first_sentence(self):
        root, cfg = self.package()
        replace(root, "parity.toml", 'license = "MIT"', 'license = "GPL-2.0"')
        put(root, "README.md", "# Demo\n\nGenerate images. This example mentions a port of [mews/captcha][upstream].\n")
        report = oss_check.Report()
        oss_check.check_findability(root, cfg, report)
        self.assertNotIn("README.md", {f.where for f in report.errors})


class UpstreamLicence(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)

    def port(self, licence):
        from argparse import Namespace
        from kit import new
        root = self.scratch / licence.replace(" ", "_")
        args = Namespace(name="laravel-rust-demo", lang="rust", kind="port", upstream="vendor/demo@1.0.0", slug=None,
                         description="Rust port of vendor/demo: demo.", dir=str(root), security_sensitive=False,
                         no_laravel=False)
        info = {"commit": "a" * 40, "license": licence, "url": "https://github.com/vendor/demo", "version": "1.0.0",
                "license_text": f"{licence} licence text. Copyright (c) Upstream Authors. Permission is hereby "
                                "granted, free of charge, to any person obtaining a copy of this software."}
        with patch.object(new, "packagist", return_value=info):
            self.assertEqual(new.main(args), 0)
        return root

    def findings(self, root):
        report = oss_check.Report()
        oss_check.check_upstream_licence(root, config.load(root), report)
        return [f for f in report.errors if f.rule == "upstream-licence"]

    def test_classify(self):
        from kit import licences
        for expression, kind in (
                ("MIT", "translate"), ("mit", "translate"), ("BSD-3-Clause", "translate"),
                ("(MIT AND BSD-3-Clause)", "translate"), ("Apache-2.0", "independent"),
                ("LGPL-3.0-or-later", "independent"), ("GPL-2.0+", "independent"), ("gpl-3.0", "independent"),
                ("MPL-2.0", "independent"), ("GPL-3.0-only OR MIT", "translate"),
                ("(MIT) OR (GPL-2.0-or-later)", "translate"), ("GPL-3.0 AND (MIT OR BSD-3-Clause)", "independent"),
                ("GPL-2.0 WITH Classpath-exception-2.0", "independent"), ("proprietary", "unknown"),
                ("", "unknown"), ("NOASSERTION", "unknown"), ("MIT OR", "unknown"), ("Zlib", "independent"),
                ("MIT-only", "unknown"), ("ISC AND (MIT OR GPL-3.0)", "translate")):
            with self.subTest(expression=expression):
                self.assertEqual(licences.classify(expression), kind)
        self.assertEqual(licences.chosen("GPL-3.0-only OR MIT"), ("MIT", ["MIT"]))
        self.assertEqual(licences.chosen("MIT AND BSD-3-Clause")[1], ["MIT", "BSD-3-Clause"])
        self.assertEqual(licences.chosen("ISC AND (MIT OR GPL-3.0)"), ("ISC AND MIT", ["ISC", "MIT"]))
        self.assertEqual(licences.classify("Zlib-made-up"), "unknown")

    def test_independent_port_needs_provenance_and_no_ported_code(self):
        for licence in ("LGPL-3.0-or-later", "Apache-2.0"):
            with self.subTest(licence=licence):
                root = self.port(licence)
                self.assertEqual(self.findings(root), [])
                notice = (root / "NOTICE").read_text()
                self.assertNotIn("translated from", notice)
                readme_text = (root / "README.md").read_text()
                self.assertIn("## Provenance", readme_text)
                (root / "README.md").write_text(re.sub(r"(?s)## Provenance.*?(?=\n## )", "", readme_text))
                self.assertEqual(len(self.findings(root)), 1)
                (root / "NOTICE").write_text(notice.replace("independent implementation", "port")
                                             + "It includes code translated from it.\n")
                self.assertEqual(len(self.findings(root)), 2)
                (root / "NOTICE").write_text("")
                self.assertEqual(len(self.findings(root)), 3)
                agents = (root / "AGENTS.md").read_text()
                self.assertIn("never\n  read or translate its source", agents)
                (root / "AGENTS.md").write_text(agents + "\n- Implement from behaviour. It may be ported with the notice.\n")
                self.assertEqual(len(self.findings(root)), 4)

    def test_translated_port_keeps_the_upstream_notice(self):
        root = self.port("MIT")
        self.assertEqual(self.findings(root), [])
        self.assertNotIn("## Provenance", (root / "README.md").read_text())
        self.assertIn("may be translated", (root / "AGENTS.md").read_text())
        notice = (root / "NOTICE").read_text()
        self.assertIn("MIT licence text", notice)
        # Deleting the licence body fails even though the "Licence: MIT" line remains.
        body = notice[notice.index("MIT licence text"):]
        (root / "NOTICE").write_text(notice.replace(body, ""))
        self.assertEqual(len(self.findings(root)), 1)
        # The kit's own "MIT License" header doesn't count as the upstream's notice.
        (root / "NOTICE").write_text(notice.split("-----")[0])
        self.assertTrue(self.findings(root))
        (root / "NOTICE").write_text(notice.replace("MIT licence text", oss_check.NOTICE_PLACEHOLDER + ", unchanged."))
        self.assertEqual(len(self.findings(root)), 1)

    def test_unknown_licence_needs_a_maintainer(self):
        root = self.port("proprietary")
        notice = (root / "NOTICE").read_text()
        self.assertIn("waiting for a maintainer's decision", " ".join(notice.split()))
        self.assertEqual(len(self.findings(root)), 1)
        parity_toml = root / "parity.toml"
        parity_toml.write_text(parity_toml.read_text().replace('license = "proprietary"',
                                                               'license = "proprietary"\nporting = "independent"'))
        # The maintainer's decision makes it independent: Provenance and the independent NOTICE are then needed.
        self.assertTrue(all(f.where in {"README.md", "NOTICE"} for f in self.findings(root)))


class FollowerUpstream(unittest.TestCase):
    def test_follower_must_port_the_owners_upstream_and_licence(self):
        from types import SimpleNamespace
        from kit import parity
        from kit.util import KitError
        owner = SimpleNamespace(package="vendor/demo", version="2.0.0", commit="b" * 40, license="Apache-2.0")
        follower = SimpleNamespace(package="vendor/demo", version="1.0.0", commit="a" * 40, license="MIT")
        with self.assertRaisesRegex(KitError, "fixture owner's is vendor/demo 2.0.0 \\(Apache-2.0\\)"):
            parity._same_upstream(follower, owner)
        parity._same_upstream(owner, owner)

    def test_fixture_versions_normalize_only_packagist_pins(self):
        from types import SimpleNamespace
        from kit import parity
        from kit.util import KitError
        owner = SimpleNamespace(package="vendor/demo", version="2.0", commit="a" * 40, license="MIT")
        follower = SimpleNamespace(**dict(vars(owner), version="v2.0"))
        parity._same_upstream(follower, owner)

        owner.package = follower.package = "github.com/example/wiki"
        with self.assertRaisesRegex(KitError, "fixture owner's"):
            parity._same_upstream(follower, owner)


class NoticeTexts(unittest.TestCase):
    def test_every_required_licence_text_is_kept(self):
        import tempfile
        from argparse import Namespace
        from pathlib import Path
        from kit import new
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo"
            mit = ("MIT License. Copyright (c) Upstream Authors. Permission is hereby granted, free of charge, "
                   "to any person obtaining a copy of this software.")
            bsd = ("BSD 3-Clause License. Copyright (c) Upstream Authors. Redistribution and use in source and "
                   "binary forms, with or without modification, are permitted.")
            info = {"commit": "a" * 40, "license": "MIT AND BSD-3-Clause", "url": "https://github.com/vendor/demo",
                    "version": "1.0.0", "license_text": mit + "\n\n" + bsd}
            args = Namespace(name="laravel-rust-demo", lang="rust", kind="port", upstream="vendor/demo@1.0.0",
                             slug=None, description="Rust port of vendor/demo: demo.", dir=str(root),
                             security_sensitive=False, no_laravel=False)
            with patch.object(new, "packagist", return_value=info):
                new.main(args)
            report = oss_check.Report()
            oss_check.check_upstream_licence(root, config.load(root), report)
            self.assertEqual(report.errors, [])
            notice = root / "NOTICE"
            notice.write_text(notice.read_text().replace(bsd, ""))
            report = oss_check.Report()
            oss_check.check_upstream_licence(root, config.load(root), report)
            self.assertTrue(any("BSD-3-Clause missing" in f.message for f in report.errors), report.errors)


class IconDataLicence(Checks):
    def setUp(self):
        super().setUp()
        self.root, _ = self.package("rust", "original")
        manifest = self.root / MANIFEST
        self.original = manifest.read_text()
        self.member = manifest.parent
        self.opt_in()

    def opt_in(self, licences='["ISC"]', expression="MIT AND ISC", extra=""):
        text = self.original.replace('license.workspace = true', f'license = "{expression}"\n{extra}', 1)
        put(self.root, MANIFEST, text + f'\n[package.metadata.kit-icon-data]\nlicenses = {licences}\n')
        put(self.member, "NOTICE", "Pinned source and upstream notice\n")
        for path in (self.member / "LICENSES").glob("*.txt"):
            path.unlink()
        for identifier in oss_check.ICON_ASSET_LICENCES.intersection(expression.split(" AND ")):
            put(self.member, f"LICENSES/{identifier}.txt", "Upstream licence and rights holder\n")

    def test_allowed_licences(self):
        for licences, expression in (
            ('["MIT"]', "MIT"), ('["ISC"]', "MIT AND ISC"), ('["CC0-1.0"]', "CC0-1.0 AND MIT"),
            ('["CC-BY-4.0", "OFL-1.1"]', "MIT AND OFL-1.1 AND CC-BY-4.0"),
        ):
            with self.subTest(expression=expression):
                self.opt_in(licences, expression)
                self.assertEqual(self.check(oss_check.check_licence, False), [])

    def test_rejects_bad_metadata_and_expressions(self):
        for licences, expression, error in (
            ('["ISC"]', "ISC", "must contain exactly MIT AND ISC"),
            ('["ISC"]', "MIT", "must contain exactly MIT AND ISC"),
            ('["ISC"]', "MIT OR ISC", "must contain exactly MIT AND ISC"),
            ('["ISC"]', "MIT AND ISC AND ISC", "must contain exactly MIT AND ISC"),
            ('["ISC", "ISC"]', "MIT AND ISC", "distinct approved SPDX IDs"),
            ('["Apache-2.0"]', "MIT AND Apache-2.0", "distinct approved SPDX IDs"),
            ('["GPL-3.0-only"]', "MIT AND GPL-3.0-only", "distinct approved SPDX IDs"),
            ('["../../NOTICE"]', "MIT", "distinct approved SPDX IDs"),
            ('"ISC"', "MIT AND ISC", "must be a non-empty list"),
            ('[["ISC"]]', "MIT AND ISC", "distinct approved SPDX IDs"),
            ('[]', "MIT", "must be a non-empty list"),
        ):
            with self.subTest(expression=expression, licences=licences):
                self.opt_in(licences, expression)
                self.assertFinding(self.check(oss_check.check_licence, False), "licence", error, MANIFEST)

    def test_not_for_ports(self):
        replace(self.root, "kit.toml", 'kind = "original"', 'kind = "port"')
        self.assertFinding(self.check(oss_check.check_licence, False), "licence", "in original packages", MANIFEST)

    def test_rejects_concurrent_license_file(self):
        self.opt_in(extra='license-file = "NOTICE"')
        self.assertFinding(self.check(oss_check.check_licence, False), "licence", "not license-file", MANIFEST)

    def test_requires_local_nonempty_notices(self):
        (self.member / "NOTICE").write_text(" \n")
        (self.member / "LICENSES/ISC.txt").unlink()
        (self.member / "LICENSES/ISC.txt").symlink_to(self.member / "LICENSE")
        findings = self.check(oss_check.check_licence, False)
        for path in ("NOTICE", "LICENSES/ISC.txt"):
            self.assertFinding(findings, "licence", f"non-empty regular {re.escape(path)}", MANIFEST)

    def test_requires_notices_in_archive(self):
        packaged = subprocess.CompletedProcess([], 0, stdout="README.md\nLICENSE\nNOTICE\nLICENSES/ISC.txt backup\n", stderr="")
        with patch.object(oss_check.subprocess, "run", return_value=packaged):
            self.assertFinding(self.check(oss_check.check_licence, True), "archive",
                               "packaged crate lacks LICENSES/ISC.txt", MANIFEST)


class BundledLicenceDeclarations(Checks):
    def test_go_requires_the_expression_when_a_licence_text_is_present(self):
        with patch.object(new, "latest_go_patch", return_value=""):
            self.root, _ = self.package("go", "original")
        check = oss_check.check_licence
        self.assertEqual(self.check(check, False), [])
        put(self.root, "LICENSES/Unicode-3.0.txt", "Example Unicode licence text")
        put(self.root, "NOTICE", "IDNA data uses Unicode-3.0.\n")
        self.assertFinding(self.check(check, False), "licence", "Unicode-3.0.*kit.toml.*MIT AND Unicode-3.0",
                           "LICENSES/Unicode-3.0.txt")
        replace(self.root, "kit.toml", "[package]", '[package]\nlicense = "MIT AND Unicode-3.0"')
        self.assertEqual(self.check(check, False), [])

    def test_rust_checks_each_crate_that_includes_the_licence(self):
        self.root, _ = self.package("rust", "original")
        self.assertEqual(self.check(oss_check.check_licence, False), [])
        manifests = [MANIFEST, "crates/another/Cargo.toml"]
        put(self.root, manifests[1], '[package]\nname = "another"\nlicense = "MIT"\n')
        replace(self.root, MANIFEST, 'include = ["src/**"', 'include = ["src/**", "/LICENSES/**/*.txt"')
        for manifest in manifests:
            directory = (self.root / manifest).parent
            put(directory, "LICENSES/Unicode-3.0.txt", "Example Unicode licence text")
            put(directory, "NOTICE", "IDNA data uses Unicode-3.0.\n")
        put(self.root, "crates/internal/Cargo.toml", '[package]\nname = "internal"\npublish = false\n')
        errors = self.check(oss_check.check_licence, False)
        self.assertEqual(len(errors), 2)
        for manifest in manifests:
            source = Path(manifest).with_name("LICENSES") / "Unicode-3.0.txt"
            self.assertFinding(errors, "licence", f"{manifest}.*MIT AND Unicode-3.0", source.as_posix())
        replace(self.root, "Cargo.toml", 'license = "MIT"', 'license = "MIT AND Unicode-3.0"')
        self.assertEqual(len(self.check(oss_check.check_licence, False)), 1)
        replace(self.root, manifests[1], 'license = "MIT"', 'license = "MIT AND Unicode-3.0"')
        self.assertEqual(self.check(oss_check.check_licence, False), [])

    def test_rust_root_only_licence_text_names_checked_crates(self):
        self.root, _ = self.package("rust", "original")
        other = "crates/another/Cargo.toml"
        put(self.root, other, '[package]\nname = "another"\nlicense = "MIT"\n')
        source = "LICENSES/Unicode-3.0.txt"
        put(self.root, source, "Example Unicode licence text")
        check = oss_check.check_licence
        self.assertFinding(self.check(check, False), "licence",
                           "publishable crates checked: another, laravel-rust-demo.*MIT AND Unicode-3.0", source)
        replace(self.root, other, 'license = "MIT"', 'license = "MIT AND Unicode-3.0"')
        self.assertFinding(self.check(check, False), "licence", "non-empty regular file",
                           "crates/another/LICENSES/Unicode-3.0.txt")
        put(self.root, "crates/another/LICENSES/Unicode-3.0.txt", "Example Unicode licence text")
        put(self.root, "crates/another/NOTICE", "IDNA data uses Unicode-3.0.\n")
        self.assertEqual(self.check(check, False), [])

    def test_rust_inherited_license_file_identifies_the_shipping_crate(self):
        self.root, _ = self.package("rust", "original")
        replace(self.root, "Cargo.toml", 'license = "MIT"',
                'license = "MIT"\nlicense-file = "LICENSES/Unicode-3.0.txt"')
        put(self.root, "LICENSES/Unicode-3.0.txt", "Example Unicode licence text")
        other = "crates/another/Cargo.toml"
        put(self.root, other, '[package]\nname = "another"\nlicense = "MIT"\nlicense-file.workspace = true\n')
        errors = self.check(oss_check.check_licence, False)
        self.assertEqual(len(errors), 1)
        self.assertFinding(errors, "licence", f"{other}.*remove `license-file`.*MIT AND Unicode-3.0",
                           "LICENSES/Unicode-3.0.txt")

    def test_notice_labels_require_both_a_text_and_a_declaration(self):
        for lang, label in (("go", "License"), ("rust", "SPDX-License-Identifier")):
            with self.subTest(lang=lang), patch.object(new, "latest_go_patch", return_value=""):
                self.root, _ = self.package(lang, "original")
                put(self.root, "NOTICE", f"Third-party code\n{label}: BSD-3-Clause\n"
                                         "An incidental reference to Apache-2.0 in prose.\n")
                errors = self.check(oss_check.check_licence, False)
                self.assertEqual(len(errors), 2)
                self.assertFinding(errors, "licence", "undeclared.*MIT AND BSD-3-Clause", "NOTICE")
                self.assertFinding(errors, "licence", "non-empty regular file", "LICENSES/BSD-3-Clause.txt")

    def test_independent_port_exempts_only_its_upstream_notice(self):
        for lang in ("go", "rust"):
            with self.subTest(lang=lang), patch.dict(UPSTREAM, license="GPL-3.0-only"), \
                    patch.object(new, "latest_go_patch", return_value=""):
                self.root, _ = self.package(lang, "port")
                upstream_notice = (self.root / "NOTICE").read_text()
                self.assertIn("Licence: GPL-3.0-only", upstream_notice)
                self.assertEqual(self.check(oss_check.check_licence, False), [])
                put(self.root, "NOTICE", upstream_notice + "\nThird-party code\nLicence: BSD-3-Clause\n")
                errors = self.check(oss_check.check_licence, False)
                self.assertEqual(len(errors), 2)
                self.assertFinding(errors, "licence", "undeclared.*MIT AND BSD-3-Clause", "NOTICE")


class GoBundledLicenceTests(PackageTestCase):
    def test_requires_mit_and_rejects_bad_expressions(self):
        root, _ = self.package("go", "original")
        conf = root / "kit.toml"
        initial = conf.read_text()
        for value in ('"ODbL-1.0"', '"MIT OR ODbL-1.0"', '"MIT AND"', '"MIT AND ../bad"', 'true'):
            with self.subTest(value=value):
                conf.write_text(initial.replace("[package]", f"[package]\nlicense = {value}"))
                with self.assertRaisesRegex(KitError, r"kit.toml \[package\] license"):
                    config.load(root)

    def test_rust_licence_still_comes_from_cargo(self):
        root, _ = self.package("rust", "original")
        replace(root, "kit.toml", "[package]", '[package]\nlicense = "MIT"')
        with self.assertRaisesRegex(KitError, "Rust uses Cargo.toml"):
            config.load(root)

    def test_every_non_mit_term_needs_a_text_file_and_notice(self):
        root, _ = self.package("go", "original")
        replace(root, "kit.toml", "[package]", '[package]\nlicense = "MIT AND (ODbL-1.0 OR DBCL-1.0)"')
        cfg = config.load(root)

        def findings():
            report = oss_check.Report()
            oss_check.check_licence(root, cfg, report, network=False)
            return [(f.where, f.message) for f in report.errors]

        put(root, "LICENSES/DBCL-1.0.txt", "Example DBCL licence text")
        put(root, "LICENSES/ODbL-1.0.txt", "\n")
        put(root, "NOTICE", "For the data see LICENSES/ODbL-1.0.txt. DBCL-1.0-example is not an exact ID.")
        self.assertEqual(findings(), [
            ("NOTICE", "NOTICE must mention the bundled licence DBCL-1.0"),
            ("LICENSES/ODbL-1.0.txt", "bundled licence ODbL-1.0 needs its text in a non-empty regular file"),
        ])
        put(root, "LICENSES/ODbL-1.0.txt", "Example ODbL licence text")
        put(root, "NOTICE", "Boundaries: ODbL-1.0. Contents: DBCL-1.0.")
        self.assertEqual(findings(), [])


class RustBundledLicenceTests(Checks):
    def setUp(self):
        super().setUp()
        self.root, _ = self.package("rust", "original")
        self.member = self.root / MANIFEST.rsplit("/", 1)[0]
        self.expression = "MIT AND ODbL-1.0 AND CC0-1.0"
        replace(self.root, "Cargo.toml", 'license = "MIT"', f'license = "{self.expression}"')
        put(self.member, "NOTICE", "For the data see LICENSES/ODbL-1.0.txt and CC0-1.0.")
        for identifier in ("ODbL-1.0", "CC0-1.0"):
            put(self.member, f"LICENSES/{identifier}.txt", f"Example {identifier} licence text")

    def test_accepts_inherited_licence_and_checks_each_crate(self):
        self.assertEqual(self.check(oss_check.check_licence, False), [])
        other = "crates/another/Cargo.toml"
        put(self.root, other, '[package]\nname = "another"\nlicense = "MIT"\n')
        self.assertEqual(self.check(oss_check.check_licence, False), [])
        replace(self.root, other, 'license = "MIT"', 'license.workspace = true')
        self.assertFinding(self.check(oss_check.check_licence, False), "licence", "non-empty regular file",
                           "crates/another/LICENSES/ODbL-1.0.txt")

    def test_requires_a_nonempty_regular_text_file(self):
        text = self.member / "LICENSES/ODbL-1.0.txt"
        text.unlink()
        for state in ("missing", "empty", "symlink"):
            with self.subTest(state=state):
                if state == "empty":
                    text.write_text(" \n")
                if state == "symlink":
                    text.unlink()
                    text.symlink_to(self.member / "LICENSE")
                self.assertFinding(self.check(oss_check.check_licence, False), "licence", "non-empty regular file",
                                   text.relative_to(self.root).as_posix())

    def test_requires_notice_to_name_every_id(self):
        notice = self.member / "NOTICE"
        notice.unlink()
        where = notice.relative_to(self.root).as_posix()
        self.assertFinding(self.check(oss_check.check_licence, False), "licence", "must mention.*ODbL-1.0", where)
        notice.write_text("ODbL-1.0. CC0-1.0-example is not an exact ID.")
        findings = self.check(oss_check.check_licence, False)
        self.assertEqual(len(findings), 1)
        self.assertFinding(findings, "licence", "must mention.*CC0-1.0", where)

    def test_rejects_an_unknown_spdx_id_even_with_a_text_and_notice(self):
        unknown = "Not-An-SPDX-Licence-1.0"
        replace(self.root, "Cargo.toml", self.expression, f"MIT AND {unknown}")
        put(self.member, f"LICENSES/{unknown}.txt", "Example text")
        put(self.member, "NOTICE", f"Data: {unknown}.")
        self.assertFinding(self.check(oss_check.check_licence, False), "licence", f"unknown.*{unknown}", MANIFEST)

    @unittest.skipUnless(shutil.which("cargo"), "Cargo is needed to list the actual crate files")
    def test_cargo_respects_include_and_exclude_without_building(self):
        # A dependency-free member lets Cargo list the actual archive without a Rust build.
        put(self.root, "Cargo.toml", '[workspace]\nresolver = "2"\nmembers = ["crates/*"]\n')
        manifest = f'[package]\nname = "laravel-rust-demo"\nversion = "0.1.0"\nlicense = "{self.expression}"\n'
        required = '"src/**", "README.md", "LICENSE", "NOTICE"'
        for selection, missing in (
            (f'include = [{required}, "LICENSES/**"]', None),
            (f'include = [{required}, "LICENSES/CC0-1.0.txt"]', "LICENSES/ODbL-1.0.txt"),
            ('exclude = ["NOTICE"]', "NOTICE"),
        ):
            with self.subTest(selection=selection):
                put(self.root, MANIFEST, manifest + selection + "\n")
                findings = self.check(oss_check.check_licence, True)
                if missing:
                    self.assertEqual(len(findings), 1, findings)
                    self.assertFinding(findings, "archive", f"packaged crate lacks {re.escape(missing)}", MANIFEST)
                else:
                    self.assertEqual(findings, [])
