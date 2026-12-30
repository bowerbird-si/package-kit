import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from helpers import PackageTestCase, UPSTREAM, commit, put, replace
from kit import app as app_config, app_release, ci, config, docs_validator, new, oss_check, parity, readme, release_setup, release_target
from kit import release_workflow as workflow
from kit.util import KitError, git
from test_crate_upload import make_archive

NAME = "sample-app"
REPO = f"bowerbird-si/{NAME}"
VERSION = "0.1.0"
HEAD = "a" * 40


class AppImagePinTests(unittest.TestCase):
    def assert_smoke_manifests(self, raw):
        digest = app_release.BASE.split("@", 1)[1]
        self.assertEqual(f"sha256:{hashlib.sha256(raw).hexdigest()}", digest)
        index = json.loads(raw)
        self.assertEqual(index["mediaType"], app_release.INDEX)
        arches = set(app_release.ARCH.values())
        children = [
            (entry["platform"]["architecture"], entry["digest"]) for entry in index["manifests"]
            if entry["mediaType"] == app_release.MANIFEST and entry["platform"]["os"] == "linux"
            and entry["platform"]["architecture"] in arches
        ]
        self.assertCountEqual(children, list(app_release.SMOKE_MANIFESTS.items()))
        self.assertEqual(set(app_release.SMOKE_MANIFESTS), arches)

    def test_smoke_pins_are_children_of_recorded_ubuntu_index(self):
        # Unmodified response bytes from Docker Hub's library/ubuntu registry endpoint.
        index = Path(__file__).with_name("fixtures") / "ubuntu-24.04-index.json"
        self.assert_smoke_manifests(index.read_bytes())

    @unittest.skipUnless(os.environ.get("KIT_LIVE_TESTS") == "1", "set KIT_LIVE_TESTS=1 to check Docker Hub")
    def test_smoke_pins_are_children_of_live_ubuntu_index(self):
        repo = "library/ubuntu"
        query = urlencode({"service": "registry.docker.io", "scope": f"repository:{repo}:pull"})
        with urlopen(f"https://auth.docker.io/token?{query}", timeout=15) as response:
            token = json.load(response)["token"]
        digest = app_release.BASE.split("@", 1)[1]
        request = Request(f"https://registry-1.docker.io/v2/{repo}/manifests/{digest}",
                          headers={"Authorization": f"Bearer {token}", "Accept": app_release.INDEX})
        with urlopen(request, timeout=15) as response:
            self.assert_smoke_manifests(response.read(app_release.METADATA_LIMIT + 1))


ACTIONLINT_CONFIG = Path(__file__).parents[1] / ".github/actionlint.yaml"


class AppPortTests(PackageTestCase):
    def generate(self):
        root = self.scratch / NAME
        with patch.object(parity, "github_commit", return_value=HEAD), \
             patch.object(release_setup, "GitHub", return_value=lambda _: {"license": {"spdx_id": "MIT"}}), \
             patch.object(new, "licence_text", return_value=UPSTREAM["license_text"]):
            code, _, error = self.cli("new", NAME, "--lang", "rust", "--kind", "app-port", "--dir", str(root),
                                      "--upstream", "github.com/example/wiki@v2.0", "--description", "A sample app")
        self.assertEqual(code, 0, error)
        return root

    def test_scaffold_and_generated_workflows(self):
        app = self.generate()
        commit(app)
        report = oss_check.Report()
        oss_check.check_workflows(app, config.load(app), report)
        self.assertEqual(report.errors, [], "\n".join(map(str, report.findings)))
        self.assertTrue((app / "Cargo.lock").is_file())
        self.assertTrue((app / f"crates/{NAME}/src/main.rs").is_file())
        self.assertTrue((app / f"crates/{NAME}-core/src/lib.rs").is_file())
        self.assertFalse((app / "conformance/php/composer.json").exists())
        pin = parity.load(app)
        self.assertEqual((pin.version, pin.commit), ("v2.0", HEAD))
        release = (app / oss_check.RELEASE_WORKFLOW).read_text()
        before, image = release.split("  push-image:", 1)
        image, finalize = image.split("  finalize:", 1)
        self.assertNotIn("packages: write", before + finalize)
        self.assertIn("packages: write", image)
        self.assertIn("create-storage-record: false", image)
        self.assertIn("cargo install --locked sample-app", (app / "README.md").read_text())

    def test_verify_emits_binary_and_image_outputs_for_app_ports(self):
        root = self.generate()
        put(root, "CHANGELOG.md", f"## [{VERSION}] - 2026-12-04\n\n- Release.\n")

        def verify_crates(_root, directory, _version, names, _excluded, _cfg):
            for name in names:
                make_archive(directory, name)

        for image in (True, False):
            with self.subTest(image=image):
                if not image:
                    replace(root, "kit.toml", "image = true", "image = false")
                commit(root)
                app = app_release.expected(config.load(root), VERSION)
                app["archives"] = dict.fromkeys(app["archives"], "a" * 64)
                if image:
                    app["image"]["digest"] = "sha256:" + "b" * 64
                output = self.scratch / f"verify-outputs-{image}"
                directory = self.scratch / f"verified-{image}"
                env = dict(GITHUB_ACTIONS="false", GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="2",
                           GITHUB_OUTPUT=str(output))
                with patch.dict(os.environ, env), patch.object(ci, "main", return_value=0), \
                     patch.object(workflow, "_rust_verify", side_effect=verify_crates), \
                     patch.object(app_release, "build", return_value=app):
                    workflow.verify(root, VERSION, directory)
                outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
                self.assertEqual((outputs["binaries"], outputs["image"]), ("true", str(image).lower()))
                self.assertEqual(json.loads((directory / workflow.MANIFEST).read_text())["app"], app)

    def test_release_setup_checks_only_enabled_image_channel(self):
        root = self.generate()
        cfg = config.load(root)
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                if not enabled:
                    replace(root, "kit.toml", "image = true", "image = false")
                    put(root, oss_check.RELEASE_WORKFLOW, oss_check.rendered_release(
                        cfg.language, cfg.kit_commit, cfg.kit_version, app_port=True, app_image=False))
                with patch.object(release_setup, "setup", return_value=0) as setup:
                    code, _, error = self.cli("--root", str(root), "release", "--setup")
                self.assertEqual(code, 0, error)
                self.assertEqual(setup.call_args.kwargs, {"image": enabled})

    def test_release_smokes_platform_manifests_but_builds_from_the_index(self):
        root = self.generate()
        cfg = config.load(root)
        smoke_commands = []
        builds = []
        setup = []

        def run(command, _cwd, **_kwargs):
            if command == ["rustc", "--version"]:
                return Mock(stdout="rustc 1.99.0")
            if command[:3] == ["cargo", "+1.99.0", "build"]:
                target = command[command.index("--target") + 1]
                target_dir = Path(command[command.index("--target-dir") + 1])
                put(target_dir, f"{target}/release/{NAME}", "binary")
            elif command[:2] == ["docker", "run"] and "--platform" in command:
                platform = command[command.index("--platform") + 1]
                image = command[command.index("--entrypoint") + 2]
                smoke_commands.append((platform, image))
            elif command[:2] == ["docker", "run"] or command[:3] == ["docker", "buildx", "create"]:
                setup.append(command)
            elif command[:3] == ["docker", "buildx", "build"]:
                recipe = Path(command[command.index("--file") + 1]).read_text()
                platforms = command[command.index("--platform") + 1]
                self.assertTrue(command[command.index("--output") + 1].startswith("type=oci,"))
                builds.append((platforms, recipe.splitlines()[0]))

        with patch.object(app_release, "_install"), \
             patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), \
             patch.object(app_release.shutil, "which", return_value="/usr/bin/aarch64-linux-gnu-gcc"), \
             patch.object(app_release, "run", side_effect=run), \
             patch.object(app_release, "unpack_layout"), patch.object(app_release, "canonical_index"):
            app_release.build(root, cfg, self.scratch / "artifacts", VERSION, [])

        self.assertEqual(smoke_commands, [
            (f"linux/{arch}", f"ubuntu:24.04@{app_release.SMOKE_MANIFESTS[arch]}")
            for arch in ("amd64", "arm64")
        ])
        self.assertEqual(builds, [("linux/amd64,linux/arm64", f"FROM {app_release.BASE}")])
        self.assertEqual(setup, [
            ["docker", "run", "--privileged", "--rm", app_release.BINFMT, "--install", "arm64"],
            ["docker", "buildx", "create", "--name", f"kit-app-{os.getpid()}", "--driver", "docker-container",
             "--driver-opt", f"image={app_release.BUILDKIT}"],
        ])

    def test_recover_refuses_drafts_hidden_from_the_image_job(self):
        root = self.generate()
        cfg = config.load(root)
        tag = f"v{VERSION}"
        stable = {"id": 13, "tag_name": tag, "draft": False, "prerelease": False}
        draft = dict(stable, id=14, draft=True)
        app = app_release.expected(cfg, VERSION)
        receipt = {"run_id": "42", "run_attempt": "1", "artifact_id": "99", "digest": "f" * 64, "version": VERSION}
        crate = Path(f"{NAME}-{VERSION}.crate")
        binary = Path(next(iter(app["archives"])))
        annotated = {"object": {"sha": HEAD}}
        release = (root / oss_check.RELEASE_WORKFLOW).read_text()
        recovery_job = release.split("\n  recover:\n", 1)[1].split("  push-image:", 1)[0]
        push_job = release.split("  push-image:", 1)[1].split("  finalize:", 1)[0]
        self.assertIn("needs.recover.result == 'success'", push_job)
        self.assertIn("needs.recover.outputs.finalize == 'true'", push_job)
        self.assertIn("needs.recover.outputs.upload == 'true' && needs.upload.result == 'success'", push_job)
        self.assertIn("needs.recover.outputs.upload == 'false' && needs.upload.result == 'skipped'", push_job)
        self.assertIn("contents: read", push_job)
        self.assertIn("persist-credentials: false", recovery_job)
        self.assertNotIn("packages: write", recovery_job)

        def download(_api, _id, _digest, directory, _names, _version):
            put(directory, workflow.MANIFEST, json.dumps({"app": app}))

        for public, expected, message in (
            ([], {"finalize": "true", "image": "true"}, "is a draft"),
            ([stable], {"finalize": "false"}, "multiple GitHub releases"),
        ):
            with self.subTest(public=bool(public)), ExitStack() as stack:
                api = Mock()
                github = stack.enter_context(patch.object(release_setup, "GitHub", return_value=api))

                def visible_releases(endpoint):
                    self.assertEqual(endpoint, "releases")
                    write = not github.call_args.kwargs.get("public") and "contents: write" in recovery_job
                    return public + (drafts if write else [])

                api.pages.side_effect = visible_releases
                for name, result in {
                    "_recovery_dispatch": (cfg, HEAD, REPO), "_require_tag": annotated,
                    "_tag_receipt": ("12", "d" * 64), "_recovery_receipt": receipt,
                    "_release_run": (HEAD, "1"), "_validate_rust_receipt": [NAME],
                    "_rust_artifacts": [crate], "_app_assets": ([binary], Path("index.json")),
                    "_release_assets": {crate.name, binary.name},
                    "_matching_attestation": True, "_registry_ready": ([], set()),
                }.items():
                    stack.enter_context(patch.object(workflow, name, return_value=result))
                for name in ("_require_current_head", "_require_ancestor", "_require_verified_attempt",
                             "_original_artifacts", "_run_artifact_digest", "_bundle", "_require_published_crates",
                             "_download_app", "_changelog_notes", "git"):
                    stack.enter_context(patch.object(workflow, name))
                stack.enter_context(patch.object(workflow, "_download_verified_bundle", side_effect=download))
                stack.enter_context(patch.dict(os.environ, {"GH_TOKEN": "dummy", "PATH": "/usr/bin:relative:/bin"},
                                               clear=True))
                changelog_git = stack.enter_context(
                    patch.object(release_target, "git", return_value='[package]\nkind = "app-port"\n'))
                image_present = stack.enter_context(patch.object(app_release, "image_present", return_value=bool(public)))
                stack.enter_context(patch.object(app_release, "image_bundles", return_value=[]))
                public_image = stack.enter_context(patch.object(app_release, "require_public_image"))
                output = stack.enter_context(patch.object(workflow, "_output"))
                drafts = []
                workflow.recover(root, VERSION)
                self.assertEqual({key: output.call_args.kwargs[key] for key in expected}, expected)
                changelog_git.assert_called_once_with(["show", f"{HEAD}:kit.toml"], root, env={"PATH": "/usr/bin:/bin"})
                if public:
                    public_image.assert_called_once_with(app["image"], VERSION)
                else:
                    public_image.assert_not_called()
                output.reset_mock()
                image_present.reset_mock()

                drafts.append(draft)
                with self.assertRaisesRegex(KitError, message):
                    workflow.recover(root, VERSION)
                output.assert_not_called()
                image_present.assert_not_called()

    def test_pinned_docs_validator_accepts_app_port(self):
        root = self.generate()
        commit(root)
        errors = docs_validator.validate(root, config.load(root), oss_check.DOCS_REPO, oss_check.DOCS_PIN, network=True)
        self.assertEqual(errors, [])

    def test_bootstrap_uses_the_release_commits_app_settings(self):
        root = self.generate()
        cfg = config.load(root)
        api = Mock()
        path = oss_check.RELEASE_WORKFLOW
        for image in (True, False):
            with self.subTest(image=image):
                raw = cfg.path.read_bytes().replace(b"image = true", b"image = false") if not image else cfg.path.read_bytes()
                rendered = oss_check.rendered_release("rust", cfg.kit_commit, cfg.kit_version,
                                                      app_port=True, app_image=image).encode()
                responses = {f"contents/kit.toml?ref={HEAD}": {"content": base64.b64encode(raw).decode()},
                             f"contents/{path}?ref={HEAD}": {"content": base64.b64encode(rendered).decode()}}
                api.side_effect = responses.__getitem__
                with patch.object(workflow, "_release_run", return_value=(HEAD, "1")):
                    self.assertEqual(workflow._bootstrap_run(api, REPO, "42", cfg.kit_commit), (HEAD, "1"))
                    responses[f"contents/{path}?ref={HEAD}"]["content"] = base64.b64encode(rendered + b" ").decode()
                    with self.assertRaisesRegex(KitError, "pinned kit"):
                        workflow._bootstrap_run(api, REPO, "42", cfg.kit_commit)

    def test_publish_git_children_get_only_the_allowlisted_environment(self):
        root = self.generate()
        cfg = config.load(root)
        values = {"PATH": "/usr/bin:relative:/bin", "GITHUB_ACTIONS": "true", "GH_TOKEN": "dummy",
                  "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "dummy", "ACTIONS_ID_TOKEN_REQUEST_URL": "dummy",
                  "GIT_CONFIG_COUNT": "1"}
        with patch.dict(os.environ, values, clear=True), patch.object(workflow, "git", side_effect=[HEAD, ""]) as child, \
             patch.object(workflow, "_dispatch"), patch.object(workflow, "_require_current_head"), \
             patch.object(workflow, "kit_commit", return_value=cfg.kit_commit) as kit_child:
            workflow._candidate(root, HEAD, publish=True)
        for call in [*child.call_args_list, kit_child.call_args]:
            self.assertEqual(call.kwargs["env"], {"PATH": "/usr/bin:/bin"})

    @patch.dict(os.environ, GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main")
    def test_image_stages_are_available_to_recovery(self):
        root = self.generate()
        options = ("--root", str(root), "release", "publish", "--recover", "--version", VERSION,
                   "--commit", HEAD, "--digest", "f" * 64, "--artifacts", str(self.scratch))
        with patch.object(workflow, "package_stage") as stage:
            for name in ("image", "image-attest"):
                with self.subTest(stage=name):
                    code, _, error = self.cli(*options, "--stage", name, "--attestation", str(root / "bundle"))
                    self.assertEqual(code, 0, error)
                    self.assertEqual(stage.call_args.args[1].stage, name)

    def test_actionlint_for_app_and_library_workflows(self):
        tool = Path(shutil.which("actionlint") or Path.home() / ".local/bin/actionlint")
        if not tool.is_file():
            self.skipTest("actionlint is unavailable")
        with patch.object(new, "latest_go_patch", return_value="go1.27.4"):
            root = self.generate()
            cfg = config.load(root)
            without_image = self.scratch / "app-without-image"
            put(without_image, oss_check.RELEASE_WORKFLOW,
                oss_check.rendered_release("rust", cfg.kit_commit, cfg.kit_version, app_port=True, app_image=False))
            projects = (root, without_image, self.package("rust", "original")[0], self.package("go", "original")[0])
        for root in projects:
            with self.subTest(root=root.name):
                result = subprocess.run([str(tool), "-config-file", str(ACTIONLINT_CONFIG),
                                         str(root / oss_check.RELEASE_WORKFLOW)], cwd=root,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_config_defaults_and_opt_outs(self):
        root = self.generate()
        path = root / "kit.toml"
        full = path.read_text()
        path.write_text("\n".join(row for row in full.splitlines()
                                  if not row.startswith(("targets =", "binaries =", "image ="))))
        cfg = config.load(root)
        self.assertTrue(cfg.is_port)
        self.assertEqual(cfg.app, config.App(NAME))
        path.write_text(full.replace("binaries = true", "binaries = false").replace("image = true", "image = false"))
        cfg = config.load(root)
        self.assertEqual(app_release.expected(cfg, VERSION)["channels"], ["crates.io"])
        workflow_text = oss_check.rendered_release("rust", cfg.kit_commit, cfg.kit_version, app_port=True, app_image=False)
        self.assertNotIn("packages:", workflow_text)
        self.assertNotIn("push-image:", workflow_text)
        self.assertEqual(readme.install(root, cfg), f"- Install from crates.io with `cargo install --locked {NAME}`.")
        for invalid, match in (('language = "go"', "requires Rust"), ('kind = "port"', "requires kind"),
                               ('targets = [""]', "distinct targets"), ('binaries = 1', "must be a bool"),
                               ('image = "no"', "must be a bool"), ('bin = ""', "crate name")):
            key = invalid.split(" = ")[0]
            text = "\n".join(invalid if line.startswith(f"{key} = ") else line for line in full.splitlines())
            path.write_text(text)
            with self.subTest(invalid=invalid), self.assertRaisesRegex(KitError, match):
                config.load(root)
        path.write_text(full + "\n[app.extra]\ncrates = false\n")
        with self.assertRaisesRegex(KitError, "unknown keys"):
            config.load(root)

    def test_binary_keeps_safety_and_mixed_crate_keeps_library_checks(self):
        root = self.generate()
        cfg = config.load(root)
        binary_dir = f"crates/{NAME}"
        put(root, f"{binary_dir}/src/main.rs", "pub fn undocumented() {}\nfn main() {}\n")
        report = oss_check.Report()
        oss_check.check_rust_code(root, cfg, report)
        self.assertEqual(report.errors, [])
        replace(root, f"{binary_dir}/Cargo.toml", 'unsafe_code = "forbid"', 'unsafe_code = "warn"')
        report = oss_check.Report()
        oss_check.check_rust_code(root, cfg, report)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("unsafe_code", report.errors[0].message)
        put(root, f"{binary_dir}/src/lib.rs", "pub fn undocumented() {}\n")
        report = oss_check.Report()
        oss_check.check_rust_code(root, cfg, report)
        self.assertEqual(sum("missing_docs" in e.message for e in report.errors), 1)

    def test_semver_checks_library_targets_including_in_a_binary_crate(self):
        root = self.generate()
        lib = put(root, f"crates/{NAME}/src/lib.rs", "pub fn library() {}\n")
        commit(root)
        git(["tag", "v1.0.0"], root)
        with patch.object(ci, "_rust_compare", return_value="patch") as compare:
            self.assertEqual(ci.required_bump(root), "patch")
            self.assertEqual({call.args[2][1] for call in compare.call_args_list}, {NAME, f"{NAME}-core"})
            compare.reset_mock()
            lib.unlink()
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(ci.required_bump(root), "major")
            self.assertIn(f"{NAME}: removed library target", output.getvalue())
            self.assertIn("breaking change", output.getvalue())
            self.assertEqual({call.args[2][1] for call in compare.call_args_list}, {f"{NAME}-core"})
            git(["tag", "-d", "v1.0.0"], root)
            git(["tag", "v0.1.0"], root)
            self.assertEqual(ci.required_bump(root), "minor")

    def test_registry_baseline_detects_a_new_library_crate_after_a_binary_release(self):
        root = self.generate()
        for version, bump in (("1.0.0", "minor"), ("0.1.0", "patch"), (None, None)):
            with self.subTest(version=version), \
                 patch.object(ci, "registry_version", side_effect=lambda name, **_: version if name == NAME else None), \
                 patch.object(ci, "_registry_library_target", return_value=None) as binary, \
                 patch.object(ci, "_rust_compare") as compare:
                self.assertEqual(ci.required_bump(root), bump)
                if version:
                    binary.assert_called_once_with(NAME, version)
                else:
                    binary.assert_not_called()
                compare.assert_not_called()

    def test_registry_baseline_detects_a_removed_library_in_the_binary_crate(self):
        root = self.generate()
        url_base = "https://static.crates.io/crates"
        for version, bump in (("1.0.0", "major"), ("0.1.0", "minor")):
            stem = f"{NAME}-{version}"
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode="w:gz") as archive:
                files = {"Cargo.toml": f'[package]\nname = "{NAME}"\nversion = "{version}"\n',
                         "src/main.rs": "fn main() {}", "src/lib.rs": "pub fn library() {}"}
                for path, content in files.items():
                    raw = content.encode()
                    entry = tarfile.TarInfo(f"{stem}/{path}")
                    entry.size = len(raw)
                    archive.addfile(entry, io.BytesIO(raw))
            reply = io.BytesIO(data.getvalue())
            reply.length = None
            with self.subTest(version=version), \
                 patch.object(ci, "registry_version", side_effect=lambda name, **_: version if name == NAME else None), \
                 patch.object(ci.urllib.request, "urlopen", return_value=reply) as fetch, \
                 patch.object(ci, "_rust_compare") as compare, contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(ci.required_bump(root), bump)
                self.assertIn(f"{NAME}: removed library target", output.getvalue())
                fetch.assert_called_once()
                self.assertEqual(fetch.call_args.args[0].full_url, f"{url_base}/{NAME}/{stem}.crate")
                compare.assert_not_called()

    def test_dockerfile_requires_pinned_external_image_sources(self):
        root = self.generate()
        digest = "f" * 64
        base = f"FROM alpine@sha256:{digest} AS builder\n"
        for text, error in (
            ("# SyNtAx = docker/dockerfile:1\n" + base, "syntax frontend"),
            ("// syntax=docker/dockerfile:1\n" + base, "digest-pinned # syntax"),
            (base + "ADD <<EOF /file\nFROM scratch AS alpine\nEOF\n", "heredoc"),
            (base + "COPY --from=alpine:latest /file /file\n", "COPY --from"),
            (base + "COPY --from=0 /file /file\nFROM scratch\n", "earlier stage"),
            (base + "FROM scratch\nCOPY --from=5 /file /file\n", "earlier stage"),
            (base + f"COPY --from={'9' * 5000} /file /file\n", "earlier stage"),
            (base + "RUN --mount=type=bind,from=alpine:latest,target=/mnt true\n", "RUN --mount from"),
            (base + "COPY --chown=1000 " + chr(92) + "\n # comment\n  --from=alpine:latest /file /file\n", "COPY --from"),
            (base + 'RUN --mount="type=bind,from=alpine:latest,target=/mnt" true\n', "unquoted"),
        ):
            put(root, "Dockerfile", text)
            with self.subTest(text=text), self.assertRaisesRegex(KitError, error):
                app_config.dockerfile(root)
        put(root, "Dockerfile", f"# syntax=docker/dockerfile:1@sha256:{digest}\n{base}"
            f"FROM alpine@sha256:{digest}\n"
            f"COPY --from=alpine@sha256:{digest} /file /file\n"
            "COPY --from=builder /file /file\nCOPY --from=0 /file /file\n"
            f"RUN --mount=type=bind,from=alpine@sha256:{digest},target=/mnt true\n"
            "RUN --mount=from=builder,target=/mnt true\n")
        app_config.dockerfile(root)

    def test_requires_committed_lock_and_crates_io(self):
        root = self.generate()
        cfg = config.load(root)
        report = oss_check.Report()
        oss_check.check_app(root, cfg, report)
        self.assertTrue(any("commit a regular Cargo.lock" in e.message for e in report.errors))
        commit(root)
        report = oss_check.Report()
        oss_check.check_app(root, cfg, report)
        self.assertEqual(report.errors, [])
        replace(root, f"crates/{NAME}/Cargo.toml", "[package]", "[package]\npublish = false")
        with self.assertRaisesRegex(KitError, "publish to crates.io"):
            workflow.crates(root, VERSION)

    def test_pin_peels_annotated_tag_and_fails_if_it_moved(self):
        root = self.generate()
        tag_sha = "b" * 40
        ref = {"ref": "refs/tags/v2.0", "object": {"type": "tag", "sha": tag_sha}}
        with patch.object(release_setup, "GitHub", return_value=Mock(side_effect=[
            ref, {"object": {"type": "commit", "sha": HEAD}},
            ref, {"object": {"type": "commit", "sha": "c" * 40}},
        ])) as github:
            parity.check_pin(parity.load(root))
            report = oss_check.Report()
            oss_check.check_parity(root, config.load(root), report, network=False)
            self.assertEqual(report.errors, [])
            oss_check.check_parity(root, config.load(root), report, network=True)
            self.assertIn("resolves to", report.errors[0].message)
            self.assertEqual(github.return_value.call_args_list[0].args, ("git/ref/tags/v2.0",))
            self.assertEqual(github.return_value.call_args_list[1].args, (f"git/tags/{tag_sha}",))


class PublicImageTests(unittest.TestCase):
    manifest = b'{"schemaVersion":2,"mediaType":"application/vnd.oci.image.index.v1+json","manifests":[]}'
    image = {"name": f"ghcr.io/{REPO}", "digest": "sha256:" + hashlib.sha256(manifest).hexdigest()}
    token_url = "https://ghcr.io/token"
    manifest_url = f"https://ghcr.io/v2/{REPO}/manifests/{VERSION}"

    def setUp(self):
        build_opener = self.enterContext(patch.object(app_release.urllib.request, "build_opener"))
        self.open = build_opener.return_value.open
        self.sleep = self.enterContext(patch.object(app_release.time, "sleep"))
        self.enterContext(patch.dict(os.environ, {"GH_TOKEN": "read-token", "GITHUB_TOKEN": "workflow-token",
                                                  "GITHUB_ACTOR": "github-actions"}))

    @staticmethod
    def response(data):
        reply = io.BytesIO(data)
        reply.length = 0
        return nullcontext(reply)

    def test_public_version_uses_only_anonymous_credentials(self):
        self.open.side_effect = [self.response(b'{"token":"anonymous"}'), self.response(self.manifest)]
        app_release.require_public_image(self.image, VERSION)
        token_call, manifest_call = self.open.call_args_list
        token_request, manifest_request = token_call.args[0], manifest_call.args[0]
        self.assertEqual(token_request.full_url.split("?")[0], self.token_url)
        self.assertEqual(parse_qs(urlsplit(token_request.full_url).query),
                         {"scope": [f"repository:{REPO}:pull"], "service": ["ghcr.io"]})
        self.assertIsNone(token_request.get_header("Authorization"))
        self.assertEqual(manifest_request.full_url, self.manifest_url)
        self.assertEqual(manifest_request.get_method(), "GET")
        self.assertEqual(manifest_request.get_header("Authorization"), "Bearer anonymous")
        self.assertIn(app_release.INDEX, manifest_request.get_header("Accept"))
        self.assertIn(app_release.MANIFEST, manifest_request.get_header("Accept"))
        for request_call in (token_call, manifest_call):
            self.assertEqual(request_call.kwargs["timeout"], 5)
        self.sleep.assert_not_called()

    def test_http_denials_at_either_endpoint_explain_how_to_recover(self):
        for endpoint in (self.token_url, self.manifest_url):
            for status in (401, 403, 404):
                with self.subTest(endpoint=endpoint, status=status):
                    def respond(request, *, timeout):
                        if request.full_url.startswith(endpoint):
                            raise HTTPError(request.full_url, status, "denied", {}, None)
                        return self.response(b'{"token":"anonymous"}')

                    self.open.side_effect = respond
                    self.sleep.reset_mock()
                    with self.assertRaises(KitError) as caught:
                        app_release.require_public_image(self.image, VERSION)
                    self.assertIn(f"HTTP {status}", str(caught.exception))
                    self.assertIn(f"https://github.com/orgs/bowerbird-si/packages/container/{NAME}/settings",
                                  str(caught.exception))
                    self.assertIn("set the package visibility to Public, then re-run the release with recover=true",
                                  str(caught.exception))
                    self.assertEqual(self.sleep.call_count, 3)

    def test_retries_when_the_manifest_is_not_yet_visible(self):
        self.open.side_effect = [
            self.response(b'{"token":"first"}'), HTTPError(self.manifest_url, 404, "missing", {}, None),
            self.response(b'{"token":"second"}'), self.response(self.manifest),
        ]
        app_release.require_public_image(self.image, VERSION)
        self.sleep.assert_called_once_with(15)
        self.assertEqual(self.open.call_args.args[0].get_header("Authorization"), "Bearer second")


class AppReleaseTests(PackageTestCase):
    def setUp(self):
        super().setUp()
        self.target = config.APP_TARGETS[0]
        self.image = {"name": f"ghcr.io/{REPO}", "digest": "sha256:" + "e" * 64}
        self.archive_name = app_release.archive_name(NAME, VERSION, self.target)
        self.archive = put(self.scratch, self.archive_name, "archive bytes")
        self.app = {"bin": NAME, "targets": [self.target], "channels": ["crates.io", "binaries", "image"],
                    "archives": {self.archive_name: app_release.sha(self.archive)}, "image": self.image}
        self.api = Mock(repo=REPO, token="test-token")
        self.receipt = {"repo": REPO, "commit": HEAD, "version": VERSION, "run_id": "42", "run_attempt": "1"}
        self.binding = ("12", "d" * 64)

    def test_installed_smoke_test_cannot_use_relative_packaged_assets(self):
        source = self.scratch / "source"
        scratch = self.scratch / "build"
        scratch.mkdir()
        put(source, "asset.txt", "bundled bytes")
        put(source, "ASSET-LICENCE", "MIT")
        settings = app_config.Settings(NAME, source, "1.99.0", ("asset.txt",), ("ASSET-LICENCE",), ())
        stem = f"{NAME}-{VERSION}"
        crate = self.scratch / f"{stem}.crate"
        with tarfile.open(crate, "w:gz") as archive:
            for path in (put(source, "Cargo.lock", "version = 4"), source / "asset.txt", source / "ASSET-LICENCE"):
                archive.add(path, arcname=f"{stem}/{path.name}")
        real_run = app_release.run

        def run(command, cwd, **kwargs):
            if command[:2] == ["cargo", "+1.99.0"]:
                binary = put(scratch, f"install/bin/{NAME}", "#!/bin/sh\ntest -f asset.txt\n")
                binary.chmod(0o755)
            elif command[0] not in {"cargo", "rustup"}:
                self.assertEqual(list(cwd.iterdir()), [])
                real_run(command, cwd, **kwargs)

        with patch.object(app_release, "run", side_effect=run), self.assertRaisesRegex(KitError, "command failed"):
            app_release._install(source, settings, VERSION, [crate], scratch)

    def test_manifest_digest_in_receipt_binds_archive_index_and_destination(self):
        path = make_archive(self.scratch, NAME).path
        manifest = self.scratch / workflow.MANIFEST
        data = dict(self.receipt, crates={NAME: app_release.sha(path)}, app=self.app)
        manifest.write_text(json.dumps(data))
        self.archive.unlink()
        digest = app_release.sha(manifest)
        artifacts = {channel: {"artifact_id": str(i), "zip_digest": "f" * 64}
                     for i, channel in enumerate(("binaries", "image"), 2)}
        receipt = workflow._receipt(REPO, HEAD, VERSION, "42", "1", "99", digest,
                                    crates=[NAME], app_artifacts=artifacts)
        self.assertEqual(workflow._validate_rust_receipt(receipt, REPO, HEAD, VERSION, "42", "1", "99", digest), [NAME])
        self.assertEqual(workflow._match_app_artifacts(receipt, self.app), artifacts)
        workflow._bundle(self.scratch, REPO, HEAD, VERSION, digest, "42", "1")
        for record in (
            dict(self.app, archives={self.archive_name: "a" * 64}),
            dict(self.app, image=dict(self.image, digest="sha256:" + "a" * 64)),
            dict(self.app, image=dict(self.image, name="ghcr.io/example/conflict")),
        ):
            manifest.write_text(json.dumps(dict(data, app=record)))
            with self.assertRaisesRegex(KitError, "manifest differs from verification"):
                workflow._bundle(self.scratch, REPO, HEAD, VERSION, receipt["digest"], "42", "1")

    def test_finalize_rejects_changed_archive_and_index(self):
        directory = self.scratch / "release-artifacts"
        binaries = app_release.artifact_dir(directory, "binaries")
        put(binaries, self.archive_name, "wrong archive")
        with self.assertRaisesRegex(KitError, "differs from the verified digest"):
            workflow._app_assets(self.app, directory, extract=True)
        (binaries / self.archive_name).write_bytes(self.archive.read_bytes())
        image_dir = app_release.artifact_dir(directory, "image")
        layout = self.scratch / "source-layout"
        self.layout(layout)
        digest = app_release.canonical_index(layout, (self.target,))
        self.assertTrue(app_release.check_layout(layout, (self.target,), digest).is_file())
        image_dir.mkdir()
        with tarfile.open(image_dir / app_release.LAYOUT, "w") as archive:
            for path in layout.rglob("*"):
                if path.is_file():
                    archive.add(path, arcname=path.relative_to(layout))
        with self.assertRaisesRegex(KitError, "index differs from the verified digest"):
            workflow._app_assets(self.app, directory, extract=True)

    def layout(self, root):
        put(root, "oci-layout", '{"imageLayoutVersion":"1.0.0"}')

        def blob(data, media_type):
            raw = json.dumps(data)
            digest = hashlib.sha256(raw.encode()).hexdigest()
            put(root, f"blobs/sha256/{digest}", raw)
            return {"digest": f"sha256:{digest}", "size": len(raw), "mediaType": media_type}

        cfg = blob({"os": "linux", "architecture": "amd64"}, "application/vnd.oci.image.config.v1+json")
        manifest = blob({"schemaVersion": 2, "config": cfg, "layers": []}, app_release.MANIFEST)
        put(root, "index.json", json.dumps({"schemaVersion": 2, "manifests": [manifest]}))

    def test_recovery_missing_push_conflict_and_missing_attestation(self):
        index = put(self.scratch, "index", "{}")
        release = {"draft": False}
        args = (self.api, self.scratch, "v0.1.0", release, "notes", [self.archive], index, self.app,
                self.receipt, self.binding)
        with patch.object(workflow, "_release_assets", return_value={self.archive_name}), \
             patch.object(app_release, "registry_index") as lookup, \
             patch.object(app_release, "require_public_image") as public_image, \
             patch.object(workflow, "_matching_attestation") as attest:
            lookup.return_value = None
            self.assertTrue(workflow._app_recovery_needed(*args))
            attest.assert_not_called()
            lookup.return_value = "sha256:" + "f" * 64
            with self.assertRaisesRegex(KitError, "different digest"):
                workflow._app_recovery_needed(*args)
            attest.assert_not_called()
            lookup.return_value = self.image["digest"]
            attest.side_effect = [True, False]
            self.assertTrue(workflow._app_recovery_needed(*args))
            self.assertEqual(attest.call_args.kwargs["subject"], self.image["name"])
            public_image.assert_not_called()
            attest.side_effect = [True, True, True, True]
            public_image.side_effect = [KitError("image is private"), None]
            with self.assertRaisesRegex(KitError, "image is private"):
                workflow._app_recovery_needed(*args)
            self.assertFalse(workflow._app_recovery_needed(*args))
            self.assertEqual(public_image.call_count, 2)

    def test_reads_matching_oci_bundle_from_fallback_referrers_tag(self):
        def raw(doc):
            data = json.dumps(doc).encode()
            return data, f"sha256:{hashlib.sha256(data).hexdigest()}"

        bundle, bundle_digest = raw({"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json"})
        manifest, manifest_digest = raw({
            "subject": {"digest": self.image["digest"]},
            "layers": [{"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json", "digest": bundle_digest}],
        })
        referrers, _ = raw({"manifests": [{"mediaType": app_release.MANIFEST, "digest": manifest_digest}]})
        with patch.object(app_release, "_registry_token", return_value="Bearer scoped"), \
             patch.object(app_release, "_registry_read", side_effect=[None, referrers, manifest, bundle]) as fetch:
            self.assertEqual(list(app_release.image_bundles(self.api, self.image)), [json.loads(bundle)])
        self.assertEqual(fetch.call_args_list[1].args[1], f"manifests/{self.image['digest'].replace(':', '-')}")
        self.assertTrue(fetch.call_args.kwargs["redirect"])

    def test_app_recovery_refuses_duplicates_drafts_and_prereleases(self):
        tag = f"v{VERSION}"
        stable = {"id": 13, "tag_name": tag, "draft": False, "prerelease": False}
        for records, error in (([stable, dict(stable, id=14)], "multiple GitHub releases"),
                               ([dict(stable, draft=True)], "is a draft"),
                               ([dict(stable, prerelease=True)], "not a stable release")):
            with self.subTest(error=error), self.assertRaisesRegex(KitError, error):
                self.api.pages.return_value = records
                workflow._github_release(self.api, tag, "notes", [self.archive], HEAD, binding=self.binding,
                                         app=True, recovering=True)
            self.api.assert_not_called()
            self.api.upload_release_asset.assert_not_called()

    def test_registry_mismatch_after_push_closes_credentials(self):
        fds = []
        def check_credential(argv, cwd, **kwargs):
            (fd,) = kwargs["pass_fds"]
            fds.append(fd)
            self.assertEqual(Path(f"/proc/self/fd/{fd}").read_text(),
                             '{"auths":{"ghcr.io":{"registrytoken":"scoped-token"}}}')
            self.assertNotIn("test-token", " ".join(argv))
            self.assertEqual(kwargs["env"], {"PATH": os.defpath})
            self.assertFalse(kwargs["inherit_env"])

        with patch.dict(os.environ, {"GITHUB_ACTOR": "github-actions"}), \
             patch.object(app_release, "registry_index", side_effect=[None, None, "sha256:" + "f" * 64]), \
             patch.object(app_release, "_registry_token", return_value="Bearer scoped-token"), \
             patch.object(app_release, "_oras", return_value=self.scratch / "oras"), \
             patch.object(app_release, "run", side_effect=check_credential):
            with self.assertRaisesRegex(KitError, "points at a different digest"):
                app_release.push_image(self.api, self.image, VERSION, self.scratch / "layout", Mock())
        self.assertEqual(len(fds), 2)
        for fd in fds:
            self.assertFalse(Path(f"/proc/self/fd/{fd}").exists())

    def test_missing_image_copies_verified_index_and_rechecks_before_tagging(self):
        layout = self.scratch / "layout"
        guard = Mock()
        tool = self.scratch / "oras"
        with patch.dict(os.environ, {"GITHUB_ACTOR": "github-actions"}), \
             patch.object(app_release, "registry_index", side_effect=[None, None, self.image["digest"]]), \
             patch.object(app_release, "_registry_token", return_value="Bearer scoped"), \
             patch.object(app_release, "_oras", return_value=tool), patch.object(app_release, "run") as run:
            app_release.push_image(self.api, self.image, VERSION, layout, guard)
        guard.assert_called_once()
        self.assertEqual([call.args[0][:2] for call in run.call_args_list], [[str(tool), "cp"], [str(tool), "tag"]])
        self.assertEqual(run.call_args.args[0][-2:], [f"{self.image['name']}@{self.image['digest']}", VERSION])
