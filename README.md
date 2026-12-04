# The bowerbird-si package kit

Everything the `bowerbird-si` packages share: the standards, agent skills, the `kit` command
(generator, checks, upgrades, releases), the PHP parity contract, and reusable CI. It is also the
organisation's `.github` repository, so its community files are the defaults for every repository in
the organisation.

| Path | What |
| --- | --- |
| [`STANDARDS.md`](STANDARDS.md) | The rules every package follows |
| [`skills/`](skills/) | Agent skills, vendored into each package at a pinned kit commit |
| [`profile/README.md`](profile/README.md) | The organisation's GitHub page |
| `CONTRIBUTING.md`, `SECURITY.md`, `SUPPORT.md`, `CODE_OF_CONDUCT.md`, `.github/` | Organisation-wide defaults; packages also get real copies |

The `kit` command (`kit new`, `kit ci`, `kit upgrade`, `kit release`), `oss-check`, the templates, the
parity contract (`parity/`) and the reusable CI arrive with the first kit release, `kit-v0.1.0`. The
skills already describe them.

## Skills

| Skill | Use it to |
| --- | --- |
| [`port-package`](skills/port-package/SKILL.md) | Port a PHP package, alone or to Rust and Go in parallel |
| [`new-package`](skills/new-package/SKILL.md) | Start an original package |
| [`php-parity`](skills/php-parity/SKILL.md) | Write conformance cases, regenerate fixtures, read diffs (ports) |
| [`review-port`](skills/review-port/SKILL.md) | Audit a package before a release, as an independent reviewer |
| [`track-upstream`](skills/track-upstream/SKILL.md) | Follow a new release of the PHP package (ports) |
| [`package-docs`](skills/package-docs/SKILL.md) | Write `docs/` for the docs site |
| [`readme`](skills/readme/SKILL.md) | Write the README: sections, badge row, evidence, voice |
| [`versioning`](skills/versioning/SKILL.md) | Decide the bump, write the changelog, deprecate |
| [`release-package`](skills/release-package/SKILL.md) | Release to crates.io or as a Go module |
| [`adopt-kit`](skills/adopt-kit/SKILL.md) | Bring a repository onto the kit, or upgrade it |
| [`triage-contributions`](skills/triage-contributions/SKILL.md) | Handle outside issues and pull requests |
| [`upstream-contribution`](skills/upstream-contribution/SKILL.md) | Report or fix gaps in the framework or the PHP package |

## Licence

MIT. Copyright (c) 2026 Bowerbird SI. Community packages, not affiliated with Laravel.
