import unittest
import contextlib
import io
import os
import subprocess
from argparse import Namespace
from unittest.mock import patch

from helpers import PackageTestCase, commit, put, replace
from kit import config, oss_check, skills, upgrade
from kit.util import KIT_ROOT, KIT_URL, KitError, git
from test_ci import GeneratedTestCase


class UpgradeTests(GeneratedTestCase):
    def test_wrapper_upgrades_from_official_tag_or_sha(self):
        root = self.generate()
        launcher = root / "scripts/kit"
        wrapper = launcher.read_bytes()
        original = (root / "kit.toml").read_bytes()
        checkout = self.scratch / "kit-source"
        remote = self.scratch / "kit.git"
        git(["clone", "-q", "--no-local", "--depth", "1", "--no-tags", str(KIT_ROOT), str(checkout)], self.scratch)
        (checkout / "VERSION").write_text("1.2.3\n")
        self.commit(checkout, "chore: test kit upgrade")
        sha = git(["rev-parse", "HEAD"], checkout)
        tag = "kit-v1.2.3"
        git(["-c", "user.name=Bowerbird SI", "-c", "user.email=unused",
             "tag", "-am", "Kit release", tag], checkout)
        git(["update-ref", "refs/heads/kit-v9.9.9", sha], checkout)
        git(["clone", "-q", "--bare", str(checkout), str(remote)], self.scratch)
        env = dict(os.environ, KIT_HOME="", KIT_ALLOW_DIRTY="", GIT_ALLOW_PROTOCOL="file",
                   GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{remote.as_uri()}.insteadOf",
                   GIT_CONFIG_VALUE_0=KIT_URL)

        def run(*args, **overrides):
            return subprocess.run([str(launcher), *args], cwd=root,
                                  env=dict(env, **overrides), capture_output=True, text=True)

        for i, target in enumerate((tag, sha.upper())):
            with self.subTest(target=target):
                env["XDG_CACHE_HOME"] = str(self.scratch / f"cache-{i}")
                launcher.write_bytes(wrapper)
                (root / "kit.toml").write_bytes(original)
                result = run("upgrade", "--to", target)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("to v1.2.3", result.stdout)
                cfg = config.load(root)
                self.assertEqual((cfg.kit_version, cfg.kit_commit), ("1.2.3", sha))
                cache = self.scratch / f"cache-{i}" / "bowerbird-kit"
                self.assertEqual(list(cache.iterdir()), [cache / f"kit-{sha}"])
                launcher.write_bytes(wrapper)
                result = run("--version", GIT_ALLOW_PROTOCOL="")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "kit 1.2.3")

        for args in (("--to",), ("--to", "main"), ("--to", "kit-v9.9.9"),
                     ("--to", sha[:12]), ("--to", "kit-v1.2.3\nextra")):
            with self.subTest(args=args):
                (root / "kit.toml").write_bytes(original)
                result = run("upgrade", *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((root / "kit.toml").read_bytes(), original)
        result = run("upgrade", KIT_HOME=str(checkout), GIT_ALLOW_PROTOCOL="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.load(root).kit_commit, sha)

    def test_upgrade_rewrites_pin_and_vendors_skills(self):
        root = self.generate()
        old_cfg = config.load(root)
        previous = root / ".agents/skills/retired"
        previous.mkdir()
        (previous / "SKILL.md").write_text("Retired kit skill.\n")
        custom = root / ".agents/skills/custom"
        custom.mkdir()
        (custom / "SKILL.md").write_text("Package-specific skill.\n")

        fake_kit = self.scratch / "kit"
        fake_kit.mkdir()
        git(["init", "-q", "-b", "main"], fake_kit)
        old_skill = fake_kit / "skills/retired/SKILL.md"
        old_skill.parent.mkdir(parents=True)
        old_skill.write_text("Retired kit skill.\n")
        self.commit(fake_kit, "chore: publish kit skill")
        old_sha = git(["rev-parse", "HEAD"], fake_kit)
        config.set_pin(old_cfg.path, "0.1.0", old_sha)
        release = root / oss_check.RELEASE_WORKFLOW
        release.write_text("package-specific drift\n")
        workflow = root / upgrade.WORKFLOW
        workflow.write_text(workflow.read_text().replace(old_cfg.kit_commit, old_sha))
        old_skill.unlink()
        (fake_kit / "CHANGELOG.md").write_text("# Changelog\n\n## [0.2.0]\n\n- Removed a skill.\n")
        self.commit(fake_kit, "chore: retire kit skill")
        sha = git(["rev-parse", "HEAD"], fake_kit)
        vendored = root / ".agents/skills" / skills.kit_skills()[0] / "SKILL.md"
        vendored.write_text("Stale content.\n")
        (root / "scripts/kit").write_text("old launcher\n")

        with patch.object(upgrade, "KIT_ROOT", fake_kit), \
             patch.object(upgrade, "kit_commit", return_value=sha), \
             patch.object(upgrade, "kit_version", return_value="0.2.0"), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(upgrade.main(root, Namespace(adopt=False)), 0)
        cfg = config.load(root)
        self.assertEqual((cfg.kit_version, cfg.kit_commit), ("0.2.0", sha))
        self.assertIn(f"@{sha} # kit-v0.2.0", workflow.read_text())
        self.assertEqual(release.read_text(), oss_check.rendered_release("go", sha, "0.2.0"))
        self.assertEqual(vendored.read_bytes(), (skills.SKILLS / vendored.parent.name / "SKILL.md").read_bytes())
        self.assertFalse(previous.exists())
        self.assertTrue(custom.is_dir())
        self.assertEqual(os.readlink(root / ".claude/skills"), "../.agents/skills")
        self.assertTrue(os.access(root / "scripts/kit", os.X_OK))
        self.assertIn("Removed a skill.", output.getvalue())
        self.assertIn("chore: upgrade the package kit to v0.2.0", output.getvalue())

    def test_upgrade_refuses_dirty_kit_before_editing(self):
        root = self.generate()
        initial = (root / "kit.toml").read_bytes()
        with patch.object(upgrade, "git", return_value="?? dirty.py"), patch.dict(os.environ, KIT_ALLOW_DIRTY=""):
            with self.assertRaisesRegex(KitError, "uncommitted changes"):
                upgrade.main(root, Namespace(adopt=False))
        self.assertEqual((root / "kit.toml").read_bytes(), initial)

    def test_adopt_port_preserves_existing_files(self):
        root = self.scratch / "laravel-go-demo"
        root.mkdir()
        security = root / "SECURITY.md"
        security.write_text("Existing policy.\n")
        args = Namespace(adopt=True, lang="go", kind="port", name=None, slug="demo")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(upgrade.main(root, args), 0)
        self.assertIn("SECURITY.md", output.getvalue())
        self.assertEqual(security.read_text(), "Existing policy.\n")
        self.assertTrue(config.load(root).is_port)
        self.assertTrue((root / "parity.toml").is_file())
        self.assertTrue((root / oss_check.RELEASE_WORKFLOW).is_file())
        self.assertTrue((root / ".claude/skills").is_symlink())


class AppUpgradeTests(PackageTestCase):
    def test_upgrading_a_port_adds_install_section_and_dockerfile(self):
        root, cfg = self.package()
        replace(root, "kit.toml", 'kind = "port"', 'kind = "app-port"')
        with cfg.path.open("a") as out:
            out.write(f'\n[app]\nbin = "{cfg.name}"\n')
        put(root, f"crates/{cfg.name}/src/main.rs", "//! App entry point.\nfn main() {}\n")
        put(root, "Cargo.lock", f'version = 4\n\n[[package]]\nname = "{cfg.name}"\nversion = "0.1.0"\n')
        commit(root)

        with patch.dict(os.environ, KIT_ALLOW_DIRTY="1"):
            code, out, error = self.cli("--root", str(root), "upgrade")
        self.assertEqual(code, 0, error)
        self.assertIn("Added: README.md install section, Dockerfile", out)
        readme = (root / "README.md").read_text()
        dockerfile = root / "Dockerfile"
        self.assertIn(f'ENTRYPOINT ["/opt/app/{cfg.name}"]', dockerfile.read_text())
        self.assertIn(f"<!-- kit:install -->\n- Install from crates.io with `cargo install --locked {cfg.name}`.", readme)
        self.assertIn("<!-- /kit:install -->\n\n## Quick start", readme)
        self.assertLess(readme.index("**Status:**"), readme.index("## Install"))
        commit(root, "chore: upgrade app port")
        cfg = config.load(root)
        report = oss_check.Report()
        for check in (oss_check.check_app, oss_check.check_generated, oss_check.check_workflows):
            check(root, cfg, report)
        self.assertEqual(report.errors, [], "\n".join(map(str, report.findings)))

        custom = dockerfile.read_text() + "# Package-specific image setup.\n"
        dockerfile.write_text(custom)
        with patch.dict(os.environ, KIT_ALLOW_DIRTY="1"):
            code, out, error = self.cli("--root", str(root), "upgrade")
        self.assertEqual(code, 0, error)
        self.assertNotIn("Added:", out)
        self.assertEqual(dockerfile.read_text(), custom)
        self.assertEqual((root / "README.md").read_text(), readme)


class DetectTests(unittest.TestCase):
    def test_name_from_remote_manifest_or_folder(self):
        import tempfile
        from pathlib import Path
        from kit import upgrade
        from kit.util import git
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Checkout"
            root.mkdir()
            git(["init", "-q"], root)
            (root / "go.mod").write_text("module github.com/bowerbird-si/laravel-go-thing/v2\n\ngo 1.27\n")
            self.assertEqual(upgrade.detect_name(root, "go"), "laravel-go-thing")
            git(["remote", "add", "origin", "https://github.com/bowerbird-si/laravel-go-other.git"], root)
            self.assertEqual(upgrade.detect_name(root, "go"), "laravel-go-other")
            (root / "go.mod").unlink()
            git(["remote", "remove", "origin"], root)
            self.assertEqual(upgrade.detect_name(root, "go"), "checkout")


class MigrateTests(unittest.TestCase):
    def test_parity_badge_becomes_listed(self):
        import tempfile
        from pathlib import Path
        from kit import upgrade
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "kit.toml").write_text('[readme]\nparity_badge = true            # old comment\nscorecard_badge = false\n')
            self.assertEqual(upgrade.migrate_kit_toml(root), ["[readme] parity_badge is now listed"])
            text = (root / "kit.toml").read_text()
            self.assertIn("listed = true", text)
            self.assertNotIn("parity_badge", text)
            self.assertIn("scorecard_badge = false", text)
            self.assertEqual(upgrade.migrate_kit_toml(root), [])


class RepinTests(unittest.TestCase):
    def test_kit_links_follow_the_new_commit(self):
        import tempfile
        from pathlib import Path
        from kit import upgrade
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, new = "a" * 40, "b" * 40
            (root / "CONTRIBUTING.md").write_text(f"[s](https://github.com/bowerbird-si/package-kit/blob/{old}/STANDARDS.md)\n")
            (root / "README.md").write_text("no links\n")
            self.assertEqual(upgrade.repin_links(root, new), ["CONTRIBUTING.md"])
            self.assertIn(new, (root / "CONTRIBUTING.md").read_text())
