"""Retry exact-version misses from the public Go proxy."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

from .util import KitError

PROXY = "https://proxy.golang.org"
SUMDB = "https://sum.golang.org"
MODULE = r"(?P<module>[a-zA-Z0-9.!_~/-]+)"
VERSION = r"(?P<version>v[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?(?:\+incompatible)?)"
MISSING = r": (?:404|410)\b"
PROXY_MISS = re.compile(rf"{re.escape(PROXY)}/{MODULE}/@v/{VERSION}\.(?:info|mod|zip){MISSING}")
SUM_MISS = re.compile(
    rf"(?:{re.escape(SUMDB)}|{re.escape(PROXY)}/sumdb/sum\.golang\.org)/lookup/{MODULE}@{VERSION}{MISSING}"
)


class Retry:
    """Share one propagation wait budget across the commands in a check."""

    def __init__(self):
        self.deadline = None
        self.delay = 15
        self.indexed = set()

    def wait(self, output, log=print):
        miss = PROXY_MISS.search(output) or SUM_MISS.search(output)
        if not miss:
            return False
        if self.deadline is None:
            self.deadline = time.monotonic() + 30 * 60
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            return False

        coordinate = f"{miss['module']}@{miss['version']}"
        status = "checksum entry available"
        if coordinate not in self.indexed:
            try:
                with urllib.request.urlopen(f"{SUMDB}/lookup/{coordinate}", timeout=min(10, remaining)) as reply:
                    if reply.status == 200:
                        self.indexed.add(coordinate)
                    else:
                        status = f"checksum lookup returned HTTP {reply.status}"
            except urllib.error.HTTPError as error:
                status = ("waiting for checksum entry" if error.code in (404, 410)
                          else f"checksum lookup returned HTTP {error.code}")
                error.close()
            except OSError:
                status = "checksum lookup unavailable"
        delay = min(self.delay, self.deadline - time.monotonic())
        if delay <= 0:
            return False
        log(f"Go could not fetch {coordinate} ({status}). Retrying in {delay:.0f}s.")
        time.sleep(delay)
        self.delay = min(self.delay * 2, 120)
        return True

    def run(self, command):
        while True:
            result = command()
            if result.returncode == 0 or not self.wait(result.stdout + "\n" + result.stderr):
                return result


def require_version(module, version, retry):
    # Go's proxy protocol escapes uppercase letters in module paths with a leading '!'.
    escaped = re.sub(r"[A-Z]", lambda match: "!" + match[0].lower(), module)
    url = f"{PROXY}/{escaped}/@v/{version}.info"
    while True:
        try:
            with urllib.request.urlopen(url, timeout=30) as reply:
                data = reply.read(65537)
            if len(data) > 65536 or json.loads(data)["Version"] != version:
                raise KitError(f"Go proxy did not resolve {module} at {version}")
            return
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            if status in (404, 410) and retry.wait(f"{url}: {status}"):
                continue
            raise KitError(f"Go proxy did not resolve {module} at {version}: HTTP {status}") from error
