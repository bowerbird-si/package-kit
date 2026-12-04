# Changelog

All notable changes to the package kit. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and kit releases are tagged `kit-vX.Y.Z`.

## [Unreleased]

### Fixed

- Two runs fetching the docs site's validator at the same time no longer fail with "Directory not empty".

## [0.1.6] - 2026-12-04

### Fixed

- `oss-check --network` asks the docs site to check the registry (crates.io or the Go proxy) only once the
  newest dated changelog version has its release tag. A release pull request still gets every other docs
  check before the tag exists.

## [0.1.5] - 2026-12-04

### Fixed

- A release pull request can set `[package] status` to `alpha`, `beta` or `stable`: the release state comes
  from the dated `## [X.Y.Z] - YYYY-MM-DD` section in `CHANGELOG.md`, not from git tags, which only exist
  after the merge. The registry badges follow the same rule, so the badges don't change when the tag is
  created.

### Changed

- `oss-check` runs the docs site's `check-package` at `2045fe4`, which reads `[package] status` from `kit.toml`.

## [0.1.4] - 2026-12-04

### Changed

- Security-sensitive releases need an independent review: a maintainer, or independent agent reviews (a
  `review-port` audit and a security review) that didn't author the change. Anything they can't settle
  goes to a maintainer (`STANDARDS.md` §9, the `release-package`, `review-port` and `port-package` skills).

### Added

- Findability (`STANDARDS.md` §16): a port's description, `kit.toml` description and README first sentence
  start with "Rust port of vendor/package" (or "Go port of …"); its crates.io keywords hold `laravel`, the
  domain and the PHP package's names; its GitHub topics include the PHP package. `kit new` writes them,
  `oss-check` warns on gaps, and `oss-check --network` requires the topics.

**Upgrading a port:** prefix the descriptions and the README's first sentence, add the PHP package's names to
`keywords` and its `vendor-package` topic on GitHub.

## [0.1.3] - 2026-12-04

### Added

- A failing parity check prints the first differences, and CI uploads the fixtures the pinned PHP image
  generated as the `kit-parity-regenerated` artifact, for packages that can't run that image locally.

## [0.1.2] - 2026-12-04

### Changed

- The README badge row is fuller before a release and has one look: CI, status, registry, docs, PHP
  parity (static, from `parity.toml`), toolchain, licence and `unsafe`, all from the repository at that
  commit, in shields.io flat style with logos, on one line, at most seven. New `[package] status`
  (`pre-release` until the first release tag) and `[readme] listed` in `kit.toml`; `parity_badge` still
  works as an alias of `listed`.
- `oss-check` checks the row is the generated one, under the title, with nothing added, and that `status`
  matches the release tags.

- `deny.toml` allows BSL-1.0 (`xxhash-rust`, used by the Redis client).

**Upgrading:** add `status = "pre-release"` (or the released status) under `[package]` in `kit.toml`, then
run `scripts/kit readme`.

## [0.1.1] - 2026-12-04

### Changed

- `trust_line` is a plain field: the README shows the trust line when it's true. There is no public rule
  about when it may be true.
- The README's compatibility table reads each crate's framework requirement from its own manifest
  ("none" for framework-free crates).
- `oss-check` runs the docs site's `check-package` at `21303b1`.

- Every kind of contribution is welcome, AI-assisted ones included (`STANDARDS.md` §10). The README gets a
  Contributing section, `CONTRIBUTING.md` says so, and there's an open "Question or idea" issue template.
- The no-AI-attribution check applies only to commits whose Git author name is `Bowerbird SI`, and it
  matches recognised coding-agent identities only, so human co-authors pass. Outside contributors'
  commits are never failed for how they were written.

**Upgrading an existing package:** `kit upgrade` adds the new "Question or idea" issue form. By hand, add
the Contributing section to the README before Credits, and update `CONTRIBUTING.md`, `AGENTS.md` and the
pull request template from this release's templates, keeping package-specific instructions.

## [0.1.0] - 2026-12-04

The first release, proven by the adoption pilots for laravel-rust-captcha and laravel-go-captcha.

### Added

- The `kit` command (Python 3.11+, standard library only): `kit new` (Rust or Go, port or original),
  `kit ci` (every check CI runs, with pinned and checksummed tools and service containers), `kit upgrade`
  and `--adopt`, `kit release` (enforces the required version bump), `kit readme`, `kit parity`,
  `kit stats`, `kit bench`, `kit social` and `kit names`.
- `oss-check` v0.1: licence and packaged archive, privacy (email addresses, `mailto:`, personal names by
  hash), wording and voice, the badge row, registry metadata, Rust code signals, workflows (pins,
  permissions, no schedules or dependency bots), agent files, vendored skills, `parity.toml`, the
  generated README sections, the docs site's validator, GitHub metadata and private vulnerability
  reporting, and no AI attribution in commits.
- Templates for Rust and Go packages, ports and original packages. Each package gets real copies of its
  contributing guide, security policy, code of conduct, issue templates and pull request template.
- The PHP parity contract (`parity/README.md`): the pinned environment, one regeneration command,
  provenance, the diff contract, shared fixtures between ports, and the `parity.toml` format.
- The reusable CI (`.github/workflows/package.yml`), which runs `kit ci` with the kit fetched at the called
  revision.
- `STANDARDS.md`: the rules for every package, including versioning and breaking changes (15) and trust
  and authority (16).
- Skills: `port-package`, `new-package`, `php-parity`, `review-port`, `track-upstream`,
  `package-docs`, `readme`, `versioning`, `release-package`, `adopt-kit`, `triage-contributions`,
  `upstream-contribution`.
- Standards after an independent review: a general definition of breaking changes, Rust and Go
  specifics, the rule for output fixes, release and backport mechanics for crates and Go modules,
  stricter parity rows, a human review for security-sensitive releases, an isolated central daily run,
  and no telemetry.
- No AI attribution in commits or pull requests; `oss-check` fails a commit that has it, and generated
  packages turn Claude Code's off in `.claude/settings.json`.
- The general guides every package's copies link to: contributing guide, security policy, support,
  code of conduct, issue templates and the pull request template.
- The central daily run (`.github/workflows/fleet.yml`): the framework canary (lowest, latest, head, with the
  resolved revision checked), advisories and kit lag, reported as grouped issues in this repository.
- Ports that share another port's fixtures (`--fixtures-from`), with the owner's count and ability ids
  copied by `kit parity sync`.
- Go packages pin a `toolchain` patch release; the Go tools build with it.
