"""The `kit` command line.

    kit new <name> --lang rust|go --kind port|app-port|original [--upstream vendor/package@version] [--dir DIR]
    kit ci [STEP ...] [--list]                 run the package's checks (what CI runs)
    kit oss-check [--network] [--range A..B]   the standards checks
    kit outdated [--json] [--strict]           compare Laravel requirements with the latest minor
    kit readme [--check]                       regenerate the README's generated sections
    kit parity regenerate|check|sync|badge     the PHP parity contract (ports)
    kit upgrade [--adopt --lang L --kind K]    move the package to this kit's commit
    kit release [--apply] [--version X.Y.Z]    prepare a release: version, changelog, tag plan
    kit release --line X.Y [--apply]          prepare a support patch
    kit release --setup [--apply]             check or create release protection settings
    kit release verify --version X.Y.Z        check a committed release candidate
    kit release bootstrap --version X.Y.Z --token-file PATH
                                               upload verified first-publish Rust artifacts
    kit stats                                  the facts the docs site shows, as JSON
    kit bench                                  run the benchmarks and record their method
    kit social                                 the social preview image
    kit fleet                                  the central daily run (kit repository only)
    kit names hash NAME ...                    a line for the blocked-names list

Commands that act on a package run in the package's root (or pass --root).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .util import KitError, claim_read_token, kit_version


def _root(args) -> Path:
    root = Path(args.root).resolve()
    if args.command == "release" and args.release_action == "publish" and args.stage in {"registry-check", "registry"}:
        return root
    if not (root / "kit.toml").is_file() and args.command not in {"new", "upgrade", "fleet", "names"}:
        raise KitError(f"{root} has no kit.toml; run this in a package's root, or pass --root")
    return root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kit", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"kit {kit_version()}")
    parser.add_argument("--root", default=".", help="the package's root (default: the current directory)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("new", help="generate a package repository")
    p.add_argument("name", help="laravel-rust-<thing>, laravel-go-<thing>, or an original package's name")
    p.add_argument("--lang", required=True, choices=["rust", "go"])
    p.add_argument("--kind", required=True, choices=["port", "app-port", "original"])
    p.add_argument("--upstream", help="ports: vendor/package@version or github.com/owner/repo@tag")
    p.add_argument("--fixtures-from", help="ports that share another port's fixtures: "
                   "github.com/bowerbird-si/<repo>@<40-hex sha>:<path>")
    p.add_argument("--slug", help="the docs site slug (default: laravel-rust-x gives x, laravel-go-x gives go-x, other names stay)")
    p.add_argument("--description", default="", help="one sentence: what the package does")
    p.add_argument("--dir", help="where to create it (default: ./<name>)")
    p.add_argument("--license", metavar="SPDX", help="licence expression for packages bundling third-party material")
    p.add_argument("--security-sensitive", action="store_true")
    p.add_argument("--no-laravel", action="store_true", help="an original package not tied to Laravel")

    p = sub.add_parser("ci", help="run the package's checks")
    p.add_argument("steps", nargs="*", help="steps to run (default: all)")
    p.add_argument("--list", action="store_true", help="list the steps and exit")

    p = sub.add_parser("oss-check", help="the standards checks")
    p.add_argument("--network", action="store_true", help="also run the checks that need the network")
    p.add_argument("--range", dest="rev_range", help="check commits in this range (A..B)")

    p = sub.add_parser("outdated", help="compare Laravel requirements with the latest minor")
    p.add_argument("--json", dest="as_json", action="store_true", help="print one JSON object")
    p.add_argument("--strict", action="store_true", help="exit 1 when behind the latest minor")

    p = sub.add_parser("readme", help="regenerate the README's generated sections")
    p.add_argument("--check", action="store_true", help="fail if they are stale, change nothing")

    p = sub.add_parser("parity", help="the PHP parity contract (ports)")
    p.add_argument("action", choices=["regenerate", "check", "sync", "badge", "validate"])
    p.add_argument("--local", action="store_true", help="use the PHP on PATH and skip [regenerate] setup")

    p = sub.add_parser("upgrade", help="move the package to this kit's commit")
    p.add_argument("--adopt", action="store_true", help="bring an existing repository onto the kit")
    p.add_argument("--lang", choices=["rust", "go"])
    p.add_argument("--kind", choices=["port", "original"])
    p.add_argument("--name", help="--adopt: the package name (default: the folder name)")
    p.add_argument("--slug", help="--adopt: the docs site slug")
    p.add_argument("--upstream", help="--adopt, ports: vendor/package@version of the PHP package")
    p.add_argument("--fixtures-from", help="--adopt, ports that share another port's fixtures")

    p = sub.add_parser("release", help="prepare a release")
    p.add_argument("release_action", nargs="?", choices=["verify", "publish", "bootstrap", "recover"])
    p.add_argument("--setup", action="store_true", help="check the GitHub environment, main and tag rules, and registry")
    p.add_argument("--apply", action="store_true", help="apply the release plan or create missing GitHub settings")
    p.add_argument("--artifacts", type=Path, help="directory for verified release archives")
    p.add_argument("--recover", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--commit", help=argparse.SUPPRESS)
    p.add_argument("--digest", help=argparse.SUPPRESS)
    p.add_argument("--receipt", type=Path, help=argparse.SUPPRESS)
    p.add_argument("--attestation", type=Path, help=argparse.SUPPRESS)
    p.add_argument("--stage", choices=["prepare-tag", "tag", "registry-check", "registry", "consumer", "archive",
                                       "artifacts", "image", "image-attest", "release"], default="release", help=argparse.SUPPRESS)
    p.add_argument("--run-id", help="GitHub release run ID for bootstrap")
    p.add_argument("--token-file", type=Path, help="mode-0600 crates.io bootstrap token file")
    p.add_argument("--line", help="prepare a patch for an older support line (X.Y)")
    p.add_argument("--version", dest="target", help="the version to release (default: proposed)")
    p.add_argument("--crate", dest="crate_name", help="the publishable member of an independent Rust workspace")

    sub.add_parser("stats", help="the facts the docs site shows, as JSON")
    sub.add_parser("bench", help="run the benchmarks and record their method")
    p = sub.add_parser("social", help="the social preview image")
    p.add_argument("--out", default="design/social-preview.svg")

    p = sub.add_parser("fleet", help="the central daily run (kit repository only)")
    fleet = p.add_subparsers(dest="action", required=True)
    p = fleet.add_parser("discover", help="print the package matrix")
    p.add_argument("--packages", nargs="*", help="limit to these repositories")
    p.add_argument("--manifest", type=Path, help="save discovery here and print batches for Actions")
    p = fleet.add_parser("run", help="check a public package or a local Git checkout")
    p.add_argument("repo")
    p.add_argument("--out", type=Path, required=True, help="write the result to this JSON file")
    p = fleet.add_parser("report", help="group package results and reconcile fleet issues")
    p.add_argument("results_dir", type=Path)
    p.add_argument("--matrix", type=Path, help="verify coverage against the discovery matrix")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the plan without calling GitHub (default)")
    mode.add_argument("--apply", action="store_true", help="apply the plan to kit repository issues")

    p = sub.add_parser("names", help="the blocked-names list")
    p.add_argument("action", choices=["hash"])
    p.add_argument("names", nargs="+")
    return parser


def main(argv: list[str]) -> int:
    claim_read_token()
    args = build_parser().parse_args(argv)
    try:
        return dispatch(args)
    except KitError as error:
        print(f"kit: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def dispatch(args) -> int:
    cmd = args.command
    if cmd == "names":
        from . import names
        for name in args.names:
            print(names.digest(names.normalise(name)))
        return 0
    if cmd == "new":
        from . import new
        return new.main(args)
    if cmd == "fleet":
        from . import fleet
        return fleet.main(args)
    root = _root(args)
    if cmd == "upgrade":
        from . import upgrade
        return upgrade.main(root, args)
    if cmd == "oss-check":
        from . import oss_check
        return oss_check.main(root, network=args.network, rev_range=args.rev_range)
    if cmd == "outdated":
        from . import outdated
        return outdated.main(root, as_json=args.as_json, strict=args.strict)
    if cmd == "ci":
        from . import ci
        return ci.main(root, args.steps, list_only=args.list)
    if cmd == "readme":
        from . import config, readme, related
        cfg = config.load(root)
        if args.check:
            try:
                stale = readme.stale_sections(root, cfg, network=True)
            except related.Unavailable as error:
                print(f"! Could not refresh Related packages: {error}")
                stale = readme.stale_sections(root, cfg)
            for name in stale:
                print(f"✗ the `{name}` section is stale or missing; run `scripts/kit readme`")
            return 1 if stale else 0
        changed = readme.write(root, cfg, network=True)
        print("updated: " + ", ".join(changed) if changed else "README.md is up to date")
        for edit in readme.crate_disclaimer_edits(root, cfg):
            print(f"! {edit}")
        return 0
    if cmd == "parity":
        from . import parity
        p = parity.load(root)
        if args.action == "regenerate":
            parity.regenerate(p, local=args.local)
        elif args.action == "check":
            parity.check(p, local=args.local)
        elif args.action == "sync":
            parity.sync(p)
        elif args.action == "badge":
            print(parity.badge_json(p))
        else:
            problems = parity.validate(p)
            for problem in problems:
                print(f"✗ {problem}")
            if problems:
                return 1
            print(f"✓ parity.toml is valid; the matrix supports level {p.computed_level()!r}")
        return 0
    if cmd == "release":
        from . import release, release_workflow
        if args.setup or args.release_action or args.recover:
            if args.line is not None:
                raise KitError("--line is only for release preparation")
            return release_workflow.main(root, args)
        return release.main(root, apply=args.apply, target=args.target, crate_name=args.crate_name or None, line=args.line)
    if cmd == "stats":
        import json
        from . import stats
        print(json.dumps(stats.collect(root), indent=2, ensure_ascii=False))
        return 0
    if cmd == "bench":
        from . import bench
        return bench.main(root)
    if cmd == "social":
        from . import social
        return social.main(root, Path(args.out))
    raise KitError(f"unknown command {cmd}")
