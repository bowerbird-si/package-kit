import unittest
import contextlib
import io
import os
import shutil
import stat
import subprocess
from argparse import Namespace
from unittest.mock import patch

from helpers import PackageTestCase, commit, put, replace
from kit import config, oss_check, skills, upgrade
from kit.util import KIT_ROOT, KIT_URL, KitError, git
from test_ci import GeneratedTestCase


class UpgradeTests(GeneratedTestCase):
    def kit_source(self):
        checkout = self.scratch / "kit-source"
        git(["clone", "-q", "--no-local", "--depth", "1", "--no-tags", str(KIT_ROOT), str(checkout)], self.scratch)
        return checkout

    def fixture_runner(self, checkout, root):
        remote = self.scratch / "kit.git"
        git(["clone", "-q", "--bare", str(checkout), str(remote)], self.scratch)
        # Substitute the local transport at the Git executable boundary, after testing
        # the URL and configuration the real Git would see. The wrapper has no test mode.
        commands = self.scratch / "commands"
        commands.mkdir()
        block = self.scratch / "block-network"
        tmp = self.scratch / "tmp"
        tmp.mkdir()
        tmp.chmod(0o770)
        shim = commands / "git"
        shim.write_text(f"""#!/usr/bin/env python3
import os, stat, subprocess, sys
from pathlib import Path

git = {shutil.which("git")!r}
args = sys.argv[1:]
if "fetch" in args:
    config = ["protocol.allow=never", "protocol.https.allow=always", "http.followRedirects=false"]
    assert all(value in args for value in config), args
    assert os.environ["GIT_CONFIG_NOSYSTEM"] == "1"
    assert os.environ["GIT_CONFIG_GLOBAL"] == "/dev/null"
    directory = Path(args[args.index("-C") + 1])
    assert directory == directory.resolve()
    assert directory.stat().st_uid == os.getuid()
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    if directory.name.startswith("bowerbird-kit."):
        assert directory.parent == Path({str(self.scratch / "cache/bowerbird-kit/runs")!r})
        assert stat.S_IMODE(directory.parent.stat().st_mode) == 0o700
    url = args[-2]
    assert url == {KIT_URL!r}
    effective = subprocess.check_output([git, "-C", str(directory), "ls-remote", "--get-url", url], text=True)
    assert effective.strip() == url, effective
    if Path({str(block)!r}).exists():
        sys.exit("fixture blocked fetch of " + url)
    args[-2] = {remote.as_uri()!r}
    args[0:0] = ["-c", "protocol.file.allow=always"]
os.execv(git, [git, *args])
""")
        shim.chmod(0o755)
        env = dict(os.environ, KIT_HOME="", KIT_ALLOW_DIRTY="", TMPDIR=str(tmp),
                   XDG_CACHE_HOME=str(self.scratch / "cache"), PATH=f"{commands}:{os.environ['PATH']}")

        def run(*args, **overrides):
            result = subprocess.run([str(root / "scripts/kit"), *args], cwd=root,
                                    env=dict(env, **overrides), capture_output=True, text=True)
            self.assertEqual(list(tmp.iterdir()), [], "temporary checkout was not removed")
            runs = self.scratch / "cache/bowerbird-kit/runs"
            if not runs.is_symlink() and runs.is_dir() and runs.stat().st_uid == os.geteuid():
                self.assertEqual(list(runs.iterdir()), [], "private checkout was not removed")
            return result

        return run, remote, block

    def test_wrapper_refuses_unsafe_run_base(self):
        root = self.generate()
        run, _, block = self.fixture_runner(self.kit_source(), root)
        block.touch()
        base = self.scratch / "cache/bowerbird-kit/runs"
        base.mkdir(mode=0o700, parents=True)
        for path in (base, base.parent, base.parent.parent):
            with self.subTest(path=path):
                mode = stat.S_IMODE(path.stat().st_mode)
                path.chmod(0o770)
                try:
                    self.assert_unsafe_run_base(root, run, path)
                finally:
                    path.chmod(mode)
        base.rmdir()
        target = self.scratch / "other-runs"
        target.mkdir(mode=0o700)
        base.symlink_to(target, target_is_directory=True)
        self.assert_unsafe_run_base(root, run, base)
        self.assertEqual(list(target.iterdir()), [])

    def test_wrapper_refuses_foreign_owned_run_base(self):
        root = self.generate()
        run, _, block = self.fixture_runner(self.kit_source(), root)
        block.touch()
        base = self.scratch / "cache/bowerbird-kit/runs"
        base.mkdir(mode=0o700, parents=True)
        try:
            os.chown(base, 65534 if os.getuid() != 65534 else 0, -1)
        except PermissionError:
            self.skipTest("cannot change the fixture directory owner without chown privileges")
        self.assert_unsafe_run_base(root, run, base)

    def assert_unsafe_run_base(self, root, run, path):
        pin = (root / "kit.toml").read_bytes()
        result = run("upgrade", "--to", "kit-v1.2.3")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"unsafe upgrade cache directory {path}", result.stderr)
        self.assertNotIn("fixture blocked fetch", result.stderr)
        self.assertEqual((root / "kit.toml").read_bytes(), pin)

    def test_wrapper_checks_cache_ancestors_before_creation_and_reuse(self):
        root = self.generate()
        run, _, block = self.fixture_runner(self.kit_source(), root)
        ancestor = self.scratch / "ancestor"
        ancestor.mkdir(mode=0o700)
        cache_home = ancestor / "cache"
        alias = self.scratch / "alias"
        alias.symlink_to(ancestor, target_is_directory=True)

        for warm in (False, True):
            with self.subTest(warm=warm):
                if warm:
                    block.unlink()
                    result = run("--version", XDG_CACHE_HOME=str(cache_home))
                    self.assertEqual(result.returncode, 0, result.stderr)
                block.touch()
                ancestor.chmod(0o770)
                try:
                    result = run("--version", XDG_CACHE_HOME=str(cache_home))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"unsafe cache directory {ancestor}", result.stderr)
                finally:
                    ancestor.chmod(0o700)
                result = run("--version", XDG_CACHE_HOME=str(alias / "cache"))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"unsafe cache directory {alias}", result.stderr)
                self.assertEqual(cache_home.exists(), warm)

        result = run("--version", XDG_CACHE_HOME=str(alias / "cache"), KIT_HOME=str(KIT_ROOT))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("kit "))

    def test_wrapper_upgrades_from_official_tag_or_sha(self):
        root = self.generate()
        launcher = root / "scripts/kit"
        wrapper = launcher.read_bytes()
        original = (root / "kit.toml").read_bytes()
        checkout = self.kit_source()
        (checkout / "VERSION").write_text("1.2.3\n")
        self.commit(checkout, "chore: test kit upgrade")
        sha = git(["rev-parse", "HEAD"], checkout)
        tag = "kit-v1.2.3"
        git(["-c", "user.name=Bowerbird SI", "-c", "user.email=unused",
             "tag", "-am", "Kit release", tag], checkout)
        git(["update-ref", "refs/heads/kit-v9.9.9", sha], checkout)
        run, remote, block = self.fixture_runner(checkout, root)
        cache = self.scratch / "cache" / "bowerbird-kit" / f"kit-{sha}"
        cache.parent.mkdir(parents=True)

        # Both entries have the expected HEAD. The first is a modified checkout and
        # the second is a symlink to it. Neither must be executed by upgrade --to.
        git(["clone", "-q", str(remote), str(cache)], self.scratch)
        poisoned = 'raise SystemExit("executed cached working tree")\n'
        (cache / "bin/kit").write_text(poisoned)
        for target in (tag, sha.upper()):
            with self.subTest(target=target):
                launcher.write_bytes(wrapper)
                (root / "kit.toml").write_bytes(original)
                result = run("upgrade", "--to", target)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("to v1.2.3", result.stdout)
                cfg = config.load(root)
                self.assertEqual((cfg.kit_version, cfg.kit_commit), ("1.2.3", sha))
                self.assertEqual((cache / "bin/kit").read_text(), poisoned)
                if target == tag:
                    moved = self.scratch / "poisoned-cache"
                    cache.rename(moved)
                    cache.symlink_to(moved, target_is_directory=True)

        launcher.write_bytes(wrapper)
        result = run("--version")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsafe cache directory", result.stderr)
        cache.unlink()
        result = run("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        block.touch()
        result = run("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "kit 1.2.3")
        cache.chmod(0o770)
        result = run("--version")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsafe cache directory", result.stderr)
        block.unlink()

        for args in (("--to",), ("--to", "main"), ("--to", "kit-v9.9.9"),
                     ("--to", sha[:12]), ("--to", "kit-v1.2.3\nextra")):
            with self.subTest(args=args):
                (root / "kit.toml").write_bytes(original)
                result = run("upgrade", *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((root / "kit.toml").read_bytes(), original)
        # The fixture contains the tag, but isn't the official repository. With the
        # official transport blocked, local, global and injected rewrites must not find it.
        block.touch()
        git(["config", f"url.{remote.as_uri()}.insteadOf", KIT_URL], root)
        gitconfig = self.scratch / "gitconfig"
        gitconfig.write_text(f'[url "{remote.as_uri()}"]\n\tinsteadOf = {KIT_URL}\n')
        result = run("upgrade", "--to", tag, GIT_CONFIG_GLOBAL=str(gitconfig), GIT_ALLOW_PROTOCOL="file",
                     GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{remote.as_uri()}.insteadOf",
                     GIT_CONFIG_VALUE_0=KIT_URL)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"fixture blocked fetch of {KIT_URL}", result.stderr)
        self.assertEqual((root / "kit.toml").read_bytes(), original)
        result = run("upgrade", KIT_HOME=str(checkout))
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

        fake_kit = self.kit_source()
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
        (fake_kit / "VERSION").write_text("0.2.0\n")
        (fake_kit / "CHANGELOG.md").write_text("# Changelog\n\n## [0.2.0]\n\n- Removed a skill.\n")
        self.commit(fake_kit, "chore: retire kit skill")
        sha = git(["rev-parse", "HEAD"], fake_kit)
        vendored = root / ".agents/skills" / skills.kit_skills()[0] / "SKILL.md"
        vendored.write_text("Stale content.\n")
        run, _, _ = self.fixture_runner(fake_kit, root)
        result = run("upgrade", "--to", sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        cfg = config.load(root)
        self.assertEqual((cfg.kit_version, cfg.kit_commit), ("0.2.0", sha))
        self.assertIn(f"@{sha} # kit-v0.2.0", workflow.read_text())
        self.assertEqual(release.read_text(), oss_check.rendered_release("go", sha, "0.2.0"))
        self.assertEqual(vendored.read_bytes(), (skills.SKILLS / vendored.parent.name / "SKILL.md").read_bytes())
        self.assertFalse(previous.exists())
        self.assertTrue(custom.is_dir())
        self.assertEqual(os.readlink(root / ".claude/skills"), "../.agents/skills")
        self.assertTrue(os.access(root / "scripts/kit", os.X_OK))
        self.assertIn("Removed a skill.", result.stdout)
        self.assertIn("chore: upgrade the package kit to v0.2.0", result.stdout)

    def test_upgrade_adds_support_and_refreshes_issue_contact_links(self):
        root = self.generate()
        support = root / "SUPPORT.md"
        issue_config = root / upgrade.ISSUE_CONFIG
        expected_config = issue_config.read_text()
        expected_support = support.read_text()
        community_contact = (
            "  - name: Questions and help\n"
            "    url: https://bowerbird.si/community\n"
            "    about: Ask the Bowerbird community on Discord.\n"
        )
        self.assertIn(community_contact, expected_config)
        self.assertIn("https://bowerbird.si/community", expected_support)
        support.unlink()
        issue_config.write_text(expected_config.replace(community_contact, ""))

        with patch.dict(os.environ, KIT_ALLOW_DIRTY="1"):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(upgrade.main(root, Namespace(adopt=False)), 0)
            self.assertIn("Added: SUPPORT.md", output.getvalue())
            self.assertEqual(support.read_text(), expected_support)
            self.assertEqual(issue_config.read_text(), expected_config)

            support.write_text("# Package-specific support\n")
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(upgrade.main(root, Namespace(adopt=False)), 0)
            self.assertNotIn("Added:", output.getvalue())
            self.assertEqual(support.read_text(), "# Package-specific support\n")
            self.assertEqual(issue_config.read_text(), expected_config)

    def test_upgrade_refuses_dirty_kit_before_editing(self):
        root = self.generate()
        initial = (root / "kit.toml").read_bytes()
        with patch.object(upgrade, "git", return_value="?? dirty.py"), patch.dict(os.environ, KIT_ALLOW_DIRTY=""):
            with self.assertRaisesRegex(KitError, "uncommitted changes"):
                upgrade.main(root, Namespace(adopt=False))
        self.assertEqual((root / "kit.toml").read_bytes(), initial)

    def test_upgrade_refuses_symlinked_custom_skills_before_writing(self):
        root = self.generate()
        pin = root / "kit.toml"
        config.set_pin(pin, "0.0.1", "a" * 40)
        original_pin = pin.read_bytes()
        custom = root / ".agents/skills/custom"
        outside = self.scratch / "skill"
        outside.mkdir()
        outside_file = outside / "SKILL.md"
        outside_file.write_text("description: Fixture skill.\n")
        inside_file = root / "skill.md"
        inside_file.write_text("description: Local fixture skill.\n")
        cases = ((custom, outside), (custom / "SKILL.md", outside_file),
                 (custom / "SKILL.md", inside_file), (custom / "SKILL.md", outside / "missing.md"))
        for link, target in cases:
            with self.subTest(link=link.relative_to(root), target=target):
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(target, target_is_directory=target.is_dir())
                try:
                    self.commit(root, "test: configure a symlinked skill")
                    with patch.dict(os.environ, KIT_ALLOW_DIRTY="1"):
                        with self.assertRaisesRegex(KitError, f"unsafe skill path {link.relative_to(root)}: symlinks"):
                            upgrade.main(root, Namespace(adopt=False))
                    self.assertEqual(pin.read_bytes(), original_pin)
                    self.assertEqual(git(["status", "--porcelain"], root), "")
                finally:
                    link.unlink()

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
        self.assertIn("https://bowerbird.si/community", (root / "SUPPORT.md").read_text())
        self.assertTrue(config.load(root).is_port)
        self.assertTrue((root / "parity.toml").is_file())
        self.assertTrue((root / oss_check.RELEASE_WORKFLOW).is_file())
        self.assertTrue((root / ".claude/skills").is_symlink())


class AppUpgradeTests(PackageTestCase):
    def app_package(self):
        root, cfg = self.package()
        replace(root, "kit.toml", 'kind = "port"', 'kind = "app-port"')
        with cfg.path.open("a") as out:
            out.write(f'\n[app]\nbin = "{cfg.name}"\n')
        put(root, f"crates/{cfg.name}/src/main.rs", "//! App entry point.\nfn main() {}\n")
        put(root, "Cargo.lock", f'version = 4\n\n[[package]]\nname = "{cfg.name}"\nversion = "0.1.0"\n')
        return root, cfg

    def test_upgrading_a_port_adds_install_section_and_dockerfile(self):
        root, cfg = self.app_package()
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

    def test_upgrade_refuses_app_readme_symlinks_without_changes(self):
        root, _ = self.app_package()
        readme = root / "README.md"
        original = readme.read_bytes()
        for target in (self.scratch / "outside.md", root / "inside.md", self.scratch / "missing.md"):
            with self.subTest(target=target.name):
                readme.unlink()
                if target.name != "missing.md":
                    target.write_bytes(original)
                readme.symlink_to(target)
                self.assert_app_upgrade_refused(root, "README.md must be a regular file inside the package")
                if target.name == "missing.md":
                    self.assertFalse(target.exists())
                else:
                    self.assertEqual(target.read_bytes(), original)
                self.assertEqual(readme.readlink(), target)

    def test_upgrade_refuses_symlinked_destinations_before_writing(self):
        root, _ = self.app_package()
        pin = root / "kit.toml"
        config.set_pin(pin, "0.0.1", "a" * 40)
        original_pin = pin.read_bytes()
        vendored = f".agents/skills/{skills.kit_skills()[0]}/SKILL.md"
        put(root, "docs/pinned.md", f"https://github.com/bowerbird-si/package-kit/blob/{'a' * 40}/STANDARDS.md\n")
        paths = ("kit.toml", "CLAUDE.md", "scripts/kit", upgrade.WORKFLOW, oss_check.RELEASE_WORKFLOW,
                 ".claude/settings.json", f".agents/skills/{skills.INDEX}", vendored, "Dockerfile",
                 upgrade.ISSUE_CONFIG, *upgrade.UPGRADE_ADDS, "scripts", "docs", ".agents/skills")
        for rel in paths:
            with self.subTest(path=rel):
                path = root / rel
                outside = self.scratch / "outside"
                existed = path.exists()
                if existed:
                    path.rename(outside)
                else:
                    outside.write_text("unchanged\n")
                path.symlink_to(outside, target_is_directory=outside.is_dir())
                original_target = outside.read_bytes() if outside.is_file() else None
                try:
                    commit(root)
                    with patch.dict(os.environ, KIT_ALLOW_DIRTY="1"):
                        code, _, error = self.cli("--root", str(root), "upgrade")
                    self.assertNotEqual(code, 0)
                    self.assertIn("unsafe upgrade destination", error)
                    self.assertIn(f"{rel} is a symlink", error)
                    self.assertEqual(git(["status", "--porcelain"], root), "")
                    self.assertEqual(pin.read_bytes(), original_pin)
                    if original_target is not None:
                        self.assertEqual(outside.read_bytes(), original_target)
                finally:
                    path.unlink()
                    if existed:
                        outside.rename(path)
                    else:
                        outside.unlink()

    def test_upgrade_reports_incomplete_app_install_markers_without_changes(self):
        root, _ = self.app_package()
        readme = root / "README.md"
        original = readme.read_text()
        for markers in ("<!-- kit:install -->", "<!-- /kit:install -->",
                        "<!-- /kit:install -->\n<!-- kit:install -->"):
            with self.subTest(markers=markers):
                readme.write_text(f"{original}\n{markers}\n")
                self.assert_app_upgrade_refused(root, "README.md has an invalid install marker pair. Repair it")

    def assert_app_upgrade_refused(self, root, message):
        # Pin to a different SHA so a premature pin write can't pass the clean-worktree check.
        config.set_pin(root / "kit.toml", "0.0.1", "a" * 40)
        # Ensure each subtest has a change to commit even when only a symlink target changed.
        commit(root)
        with patch.dict(os.environ, KIT_ALLOW_DIRTY="1"):
            code, _, error = self.cli("--root", str(root), "upgrade")
        self.assertNotEqual(code, 0)
        self.assertIn(message, error)
        self.assertEqual(git(["status", "--porcelain"], root), "")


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
