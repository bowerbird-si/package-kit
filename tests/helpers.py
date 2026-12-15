"""Generate disposable packages with the actual CLI and a fixed upstream response."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit import cli, config, new, related
from kit.util import git

UPSTREAM = {
    "commit": "a" * 40,
    "license": "MIT",
    "license_text": "MIT License\n\nCopyright (c) Upstream Authors\n\nPermission is hereby granted, free of charge, to any person obtaining a copy of this software, to deal in the Software without restriction.",
    "url": "https://github.com/mews/captcha",
    "version": "3.5.1",
}

# Build addresses at runtime so the test sources contain no literal addresses.
NON_PLACEHOLDER_DOMAIN = "publisher.example.com" + ".net"
AUTHOR_EMAIL = "@".join(("kit-tests", "example.test"))


def put(root, rel, content):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def replace(root, rel, old, new_text):
    path = root / rel
    text = path.read_text(encoding="utf-8")
    if old not in text:
        raise AssertionError(f"{rel} lacks {old!r}")
    return put(root, rel, text.replace(old, new_text, 1))


def commit(root, message="test: scaffold package", author="Bowerbird SI", committer="Bowerbird SI"):
    git(["add", "-A"], root)
    git(["-c", f"user.name={committer}", "-c", f"user.email={AUTHOR_EMAIL}",
         "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
         "commit", f"--author={author} <{AUTHOR_EMAIL}>", "-qm", message], root)


class PackageTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scratch = Path(tmp.name)
        # Generated packages name a twin that does not exist. Never ask GitHub about it: anonymous reads on
        # hosted runners hit the rate limit and wait through retries, and a box's twin cache hides that.
        self.twin_lookup = patch.object(related, "_repository", return_value=None)
        self.twin_lookup.start()
        self.addCleanup(self.twin_lookup.stop)

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def package(self, lang="rust", kind="port", *options):
        dest = self.scratch / f"demo-{lang}-{kind}"
        args = ["new", f"laravel-{lang}-demo", "--lang", lang, "--kind", kind,
                "--dir", str(dest), "--description", "Generate demo values", *options]
        if kind == "port":
            args += ["--upstream", "mews/captcha@3.5.1"]
        with patch.object(new, "packagist", return_value=UPSTREAM) as lookup:
            code, _, error = self.cli(*args)
        self.assertEqual(code, 0, error)
        if kind == "port":
            lookup.assert_called_once_with("mews/captcha", "3.5.1")
        else:
            lookup.assert_not_called()
        return dest, config.load(dest)
