# The bowerbird-si package kit

[![CI](https://img.shields.io/github/actions/workflow/status/bowerbird-si/package-kit/check.yml?branch=main&style=flat&logo=githubactions&logoColor=white&label=CI)](https://github.com/bowerbird-si/package-kit/actions/workflows/check.yml) [![kit release](https://img.shields.io/github/v/tag/bowerbird-si/package-kit?filter=kit-v*&style=flat&label=release&color=blue)](https://github.com/bowerbird-si/package-kit/releases) [![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue?style=flat)](LICENSE)

Everything the `bowerbird-si` packages share: the standards, agent skills, the `kit` command
(generator, checks, upgrades, releases), the PHP parity contract, and reusable CI. Every package gets real
copies of its contributing guide, security policy, issue templates and pull request template from the
templates; nothing relies on organisation-wide defaults.

| Path | What |
| --- | --- |
| [`STANDARDS.md`](STANDARDS.md) | The rules every package follows |
| [`skills/`](skills/) | Agent skills, vendored into each package at a pinned kit commit |
| `CONTRIBUTING.md`, `SECURITY.md`, `SUPPORT.md`, `CODE_OF_CONDUCT.md` | The general guides every package's own copies link to |
| [`kit/`](kit/), [`bin/kit`](bin/kit) | The `kit` command and `oss-check` (Python 3.11+, standard library only) |
| [`templates/`](templates/) | What `kit new` generates, in layers: common, rust or go, port or original |
| [`parity/`](parity/README.md) | The PHP parity contract and the `parity.toml` format |
| [`.github/workflows/package.yml`](.github/workflows/package.yml) | The reusable CI every package calls |
| [`design/`](design/) | The kit's own decisions |

## Using the kit

Generate a package:

```sh
git clone https://github.com/bowerbird-si/package-kit bowerbird-kit
bowerbird-kit/bin/kit new laravel-rust-thing --lang rust --kind port --upstream vendor/package@1.2.3
bowerbird-kit/bin/kit new laravel-go-thing --lang go --kind original --description "What it does."
```

In a package, `scripts/kit` runs the kit at the commit `kit.toml` pins:

| Command | What it does |
| --- | --- |
| `scripts/kit ci` | Every check CI runs; `--list` shows the steps, `scripts/kit ci <step>` runs one |
| `scripts/kit oss-check` | The standards checks (licence, wording, badges, privacy, workflows, parity, skills) |
| `scripts/kit outdated [--json] [--strict]` | Shows framework requirements and the latest stable minor; only `--strict` fails when behind |
| `scripts/kit readme` | Regenerates the README's generated sections |
| `scripts/kit parity regenerate`, `check`, `sync` | The PHP parity contract (ports) |
| `scripts/kit release` | Proposes the next version and drafts the changelog |
| `scripts/kit bench`, `scripts/kit social` | Benchmarks with their method; the social preview image |

For Go packages, `scripts/kit ci test-386` runs the tests with `GOARCH=386` and cgo disabled
on x86 hosts. On other hosts it checks the 386 build with `go vet` and skips running the tests.
If only part of the module cannot build for 386, set `[ci] test_386_exclude` to a list of
module-relative package patterns such as `["./pagination/...", "./adapter"]`. Start each pattern
with `./` and add `/...` to include subpackages. The step resolves the patterns on the host
architecture and tests or vets the remaining packages on 386. Each pattern must match at least
one package. Excluded packages can still be built if a remaining package imports them. To skip
the entire step, set `test-386` under `[ci.skip]` with a sentence explaining why.

`scripts/kit ci modzip` builds the zip for each Go module the kit would release, using committed files
and the Go toolchain on `PATH`. It checks that the Go module proxy can package those files.

To move a package to a newer kit, run `scripts/kit upgrade --to kit-vX.Y.Z` from the package.
You can also pass a full commit SHA. The wrapper fetches the target from the official kit repository
and runs the upgrade in a fresh temporary checkout, bypassing the cache used for ordinary commands.
Both cache paths require safe ownership and permissions and must not go through symlinks.
Keep package-specific skill directories and their `SKILL.md` files inside the package, without symlinks.
With an older wrapper, run the target checkout's `bin/kit upgrade` from the package instead. See the
[`adopt-kit` skill](skills/adopt-kit/SKILL.md).

### `kit.toml`

```toml
[kit]                    # the pin; `kit upgrade` changes it
version = "0.1.0"
commit = "<40-hex kit commit>"

[package]
name = "laravel-rust-thing"
slug = "thing"           # the docs site's URL segment
language = "rust"        # rust | go
kind = "port"            # port | app-port (Rust only) | original
description = "One sentence."
status = "pre-release"   # until the first release tag; then alpha | beta | stable
laravel = true           # says "not affiliated with Laravel"
maintenance = "active"   # active | maintenance | unmaintained
security_sensitive = false
trust_line = false       # the maintainers' decision; shows the trust line in the README
used_in_bowerbird = false

[readme]
listed = false           # true once the listing on oss.bowerbird.si is approved; the site lists only those
scorecard_badge = false  # once an OpenSSF Scorecard report is published
# twin = "goblade"       # optional, for Rust and Go packages with different names

# [[readme.related]]
# package = "oxblade-icons"
# why = "Icon components for oxblade templates"

[ci]
services = []            # postgres, redis, mysql: started by kit ci in CI
run_examples = []        # examples to run, not just build
# test_386_exclude = ["./pagination/..."]  # Go only, omit these packages from test-386

[ci.env]                 # environment for tests; {postgres_url}, {redis_url}, {mysql_url} expand
[ci.skip]                # step = "the reason, in a sentence"

[oss_check]
third_party = []         # extra paths holding third-party text
allow_emails = []

[bench]
command = "cargo bench -p laravel-rust-thing"
baseline = "php conformance/bench/run.php"
```

`scripts/kit readme` links the public Rust or Go twin automatically for paired names. Set `[readme] twin`
for a twin with a different name. An explicit twin must be public and in the other language.
Add up to six `[[readme.related]]` entries for other public `bowerbird-si` repositories. Each `why`
is one line of up to 80 characters. Use letters, digits, spaces and basic punctuation
(`.,;:'"()/&+-`), with no leading hyphen, links or final period. Docs links use the pinned catalogue.

Go packages with bundled data under different terms can set `[package] license` to an SPDX expression
such as `MIT AND ODbL-1.0` (the default is `MIT`). Keep the MIT code licence in `LICENSE`, put each other
licence text in `LICENSES/<SPDX ID>.txt`, and name those IDs in `NOTICE`. Run `scripts/kit readme` to
refresh the badge and licence line.

Rust crates declare bundled-data licences in Cargo.toml, not kit.toml. Start with `MIT` and join
each additional SPDX ID with `AND`, for example `license = "MIT AND ODbL-1.0"`. Each publishable
crate ships its own `LICENSES/<SPDX ID>.txt` files and a `NOTICE` that names the IDs. Include them
in the files shown by `cargo package --list`. Run `scripts/kit readme` to refresh the badge and
licence line for the workspace.

For a Rust application port, use `kit new <name> --lang rust --kind app-port --upstream
github.com/owner/repo@tag`. In `[app]`, set `bin` to the crate that provides the same-named
executable. The `binaries` and `image` channels default to true. The default `targets` are
`x86_64-unknown-linux-gnu` and `aarch64-unknown-linux-gnu`. Use both or select one.
crates.io publishing is always enabled.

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

## The central daily run

This is the only scheduled job for the packages. It checks each public package that has a
`kit.toml`. It tests framework head, latest and lowest, scans dependencies for advisories
and measures how far the package is behind the kit.

Each package runs in its own job with read-only access and no secrets. The workflow runs
up to four batches of 256 packages in sequence, with six jobs at a time. Discovery fails
if more than 1,024 packages need checks. Other packages and later batches continue after
a failed check. One reporting job runs only kit code. It checks the results against the
complete discovery list, fails if a result is missing and manages grouped issues in this
repository.

Run a package locally and preview the issue plan:

```sh
mkdir -p /tmp/results
bin/kit fleet run "bowerbird-si/<repo>" --out /tmp/r.json
cp /tmp/r.json /tmp/results/result.json
bin/kit fleet report /tmp/results --dry-run
```

## Licence

MIT. Copyright (c) 2026 Bowerbird SI. Community packages, not affiliated with Laravel.
