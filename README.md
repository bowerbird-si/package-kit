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
| [`kit/`](kit/), [`bin/kit`](bin/kit) | The `kit` command and `oss-check` (Python 3.11+, standard library only) |
| [`templates/`](templates/) | What `kit new` generates, in layers: common, rust or go, port or original |
| [`parity/`](parity/README.md) | The PHP parity contract and the `parity.toml` format |
| [`.github/workflows/package.yml`](.github/workflows/package.yml) | The reusable CI every package calls |
| [`design/`](design/) | The kit's own decisions |

## Using the kit

Generate a package:

```sh
git clone https://github.com/bowerbird-si/.github bowerbird-kit
bowerbird-kit/bin/kit new laravel-rust-thing --lang rust --kind port --upstream vendor/package@1.2.3
bowerbird-kit/bin/kit new laravel-go-thing --lang go --kind original --description "What it does."
```

In a package, `scripts/kit` runs the kit at the commit `kit.toml` pins:

| Command | What it does |
| --- | --- |
| `scripts/kit ci` | Every check CI runs; `--list` shows the steps, `scripts/kit ci <step>` runs one |
| `scripts/kit oss-check` | The standards checks (licence, wording, badges, privacy, workflows, parity, skills) |
| `scripts/kit readme` | Regenerates the README's generated sections |
| `scripts/kit parity regenerate`, `check`, `sync` | The PHP parity contract (ports) |
| `scripts/kit release` | Proposes the next version and drafts the changelog |
| `scripts/kit bench`, `scripts/kit social` | Benchmarks with their method; the social preview image |

To move a package to a newer kit, run that kit's `bin/kit upgrade` in the package (the `adopt-kit`
skill). Kit releases are tagged `kit-vX.Y.Z`.

### `kit.toml`

```toml
[kit]                    # the pin; `kit upgrade` changes it
version = "0.1.0"
commit = "<40-hex kit commit>"

[package]
name = "laravel-rust-thing"
slug = "thing"           # the docs site's URL segment
language = "rust"        # rust | go
kind = "port"            # port | original
description = "One sentence."
laravel = true           # says "not affiliated with Laravel"
maintenance = "active"   # active | maintenance | unmaintained
security_sensitive = false
trust_line = false       # only once two separate production projects run it
used_in_bowerbird = false

[readme]
parity_badge = false     # ports: once the docs site lists the package
scorecard_badge = false  # once an OpenSSF Scorecard report is published

[ci]
services = []            # postgres, redis, mysql: started by kit ci in CI
run_examples = []        # examples to run, not just build

[ci.env]                 # environment for tests; {postgres_url}, {redis_url}, {mysql_url} expand
[ci.skip]                # step = "the reason, in a sentence"

[oss_check]
third_party = []         # extra paths holding third-party text
allow_emails = []

[bench]
command = "cargo bench -p laravel-rust-thing"
baseline = "php conformance/bench/run.php"
```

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
