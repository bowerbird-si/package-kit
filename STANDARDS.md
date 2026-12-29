# Package standards

The rules every `bowerbird-si` package follows: Laravel for Rust and Laravel for Go packages, ports of
PHP packages and original packages alike. They are written for anyone who contributes, people and
agents.

Rules marked **(ports only)** apply to packages that port a PHP package or application. A package's kind
is set once, when it is generated: `kind = "port"` for a library port, `"app-port"` for a port of a whole
application (Rust only), or `"original"`. Changing it is reviewed like a breaking change. Ports have a
`parity.toml`; original packages have a `design/` folder with a spec and a decision log instead.

`oss-check` (part of the kit) enforces what a machine can check, and each rule it enforces says so. The
rest is checked in review.

**Contents**
[1 Naming](#1-naming) ·
[2 Licence and credit](#2-licence-and-credit) ·
[3 Wording](#3-wording) ·
[4 README](#4-readme) ·
[5 Parity](#5-parity-ports-only) ·
[6 Layout](#6-repository-layout) ·
[7 Compatibility](#7-compatibility) ·
[8 Quality](#8-quality) ·
[9 Security and privacy](#9-security-and-privacy) ·
[10 Contributing](#10-contributing) ·
[11 Releases](#11-releases) ·
[12 Lifecycle](#12-lifecycle) ·
[13 Upstream](#13-upstream) ·
[14 CI](#14-ci) ·
[15 Versioning](#15-versioning-and-breaking-changes) ·
[16 Trust](#16-trust-and-authority)

## 1. Naming

- Rust crates are named `laravel-rust-<thing>`. A Laravel adapter and its framework-free core are
  `laravel-rust-<thing>` and `laravel-rust-<thing>-core`.
- Blade companion packages, built on the oxblade engine, are named `oxblade-<thing>` (`oxblade-icons`,
  `oxblade-matice`).
- Application ports are named `ox<name>`, and use that name for the repository and as their crates' prefix
  (`oxshelf` and `oxshelf-core`, `oxdall`).
- Go modules are `github.com/bowerbird-si/laravel-go-<thing>`.
- The repository has the same name as the main crate or module.
- The package's slug on the docs site (`[package] slug` in `kit.toml`, set by `kit new`) is the name without
  its framework prefix for Rust (`laravel-rust-format` is `format`), keeps a `go-` prefix for Go
  (`laravel-go-captcha` is `go-captcha`), and is the package's own name for original packages with their own
  name (`oxblade`), Blade companion packages (`oxblade-icons`) and application ports (`oxshelf`).
- Before a name is taken, check for collisions: the GitHub repository, the crate and its companion crates
  on crates.io, the Go module path, and the slug on the docs site.
- Original packages may use another name when the package is not tied to Laravel. They still check for
  collisions.

## 2. Licence and credit

- Our code is MIT licensed: `LICENSE` at the repository root reads
  `Copyright (c) <year> Bowerbird SI`. Rust crates also say `license = "MIT"` and ship `LICENSE` in the
  packaged crate; a Go module ships `LICENSE` at its root. Enforced by `oss-check`.
- The README credits every PHP package or project the package is based on, by name and link.
- `NOTICE` (or `CREDITS.md`) keeps every third-party notice exactly as the upstream wrote it, upstream
  rights holders included.
- Bundled third-party material (data, fonts, images, vendored code) keeps its notices in `NOTICE` and
  each non-MIT licence text in `LICENSES/<id>.txt`. The licence expression names it, `MIT AND <id>`: in
  `kit.toml` for Go, in the `Cargo.toml` of each crate that ships it for Rust. Enforced by `oss-check`.
- Ported code and generated tables carry a provenance header: source, version and licence.
- Nothing is ported from php-src, ICU or other C sources: implement from observable behaviour.
- A port follows the licence of its PHP package, recorded in `parity.toml` (`[upstream] license`).
  Enforced by `oss-check`.
  - MIT-style licences whose only condition is keeping the notice (MIT, BSD, ISC and similar): code may
    be translated. `NOTICE` keeps the upstream's licence text below its name.
  - Every other licence (Apache-2.0, GPL, LGPL, AGPL, MPL and similar): the port never copies,
    translates or adapts upstream code or data. It is an independent implementation, written from public
    specifications and from the PHP package's observed behaviour, and its README says so in a
    `Provenance` section. The `port-package` skill has the process.
  - A licence the kit can't classify: a maintainer decides before anyone reads the source, and may
    record `porting = "independent"` in `[upstream]`.
- Parity fixtures come from running the PHP package, and are reviewed before they're committed: record
  facts about the output, never upstream templates, generated code, bundled assets or copied data.

### Generated icon data crates

These additional rules apply to generated icon data crates in original Rust packages. The
generated Rust code stays MIT. Declare the actual asset licences in each
crate's manifest, for example:

```toml
[package]
license = "MIT AND ISC"

[package.metadata.kit-icon-data]
licenses = ["ISC"]
```

Allowed asset licences are MIT, ISC, CC0-1.0, CC-BY-4.0 and OFL-1.1. Use `AND` for the
required terms and write each term once. An all-MIT set declares `licenses = ["MIT"]`
and `license = "MIT"`. Do not use `license-file` in place of or alongside the expression.

- Review the upstream rights for the exact assets at the pinned version before copying any file.
  A wrapper's licence is not evidence that it covers the icons. Re-check the rights when updating
  the assets. The exception does not cover Apache-2.0, copyleft, custom licences, or assets with
  unresolved per-icon rights.
- Ship the kit's MIT `LICENSE`, a `LICENSES/<SPDX ID>.txt` for each asset licence, and a
  `NOTICE` that preserves every applicable upstream notice (including the wrapper's). Keep rights
  holders and legal text as written and record the pinned sources. For CC BY 4.0 include the creator,
  licence link, notices and modification history in `NOTICE` and the README. For OFL 1.1 review
  whether the files are font software or artwork, and follow the applicable notice, Reserved Font
  Name and redistribution conditions.
- When an approved asset licence is not in the default cargo-deny allowlist, grant it only to the
  affected crate in the repository's `deny.toml`, not in the global allowlist. For example:

  ```toml
  [[licenses.exceptions]]
  crate = "example-icons"
  allow = ["CC-BY-4.0", "OFL-1.1"]
  ```

  Check the result with `scripts/kit ci deny`.
- The README distinguishes the MIT code from the asset licences, states which terms apply to each
  set, and points to the crate notices. Omit the MIT badge when any published member has additional
  licence terms.
- The kit checks the manifest and that the notices ship in the crate. Review checks that the
  declarations and notices are accurate, complete and applicable to the actual files.

## 3. Wording

- Every Laravel package says "Community package, not affiliated with Laravel." in the README, the crate
  description (Rust) and the docs index. Enforced by `oss-check`.
- The README shows the line "Used in production across multiple projects" when `trust_line = true` in
  `kit.toml`, and not otherwise. Its default is `false`; the maintainers decide it. The README and the
  docs site take the value from the same commit. Enforced by `oss-check`.
- Name Bowerbird only when Bowerbird runs the package (`used_in_bowerbird = true` in `kit.toml`).
- Never name other projects or customers.
- Publisher-written copy (README, docs, changelog, metadata, comments) contains no email address, no
  `mailto:` link and no personal name. Credit projects and packages by link; credit a contribution by
  linking its pull request. Legally required third-party notices are kept as written. Enforced by
  `oss-check`. People reach the maintainers through GitHub issues and private vulnerability reports.
- No UTM or other tracking parameters in links.

## 4. README

The README is the package's front page. The `readme` skill teaches it. The sections come in this
order:

1. The title, the badge row ([16](#16-trust-and-authority)) and one paragraph on what the package does.
2. A quick start that compiles in CI (it lives in the package's examples).
3. **(ports only)** The parity table, generated from `parity.toml`.
4. **(ports only)** Differences from PHP: honest and specific.
5. Installation and configuration.
6. Compatibility: the framework range and the MSRV or Go version.
7. Related packages, when there are any.
8. Contributing: a short welcome, AI-assisted contributions included, and `scripts/kit ci`.
9. Credits.
10. Maintenance status and the licence.

Generated sections sit between `<!-- kit:<name> -->` and `<!-- /kit:<name> -->` markers.
`kit readme` rewrites them; never edit them by hand.

## 5. Parity (ports only)

A port promises PHP's behaviour. `parity.toml` says how much of it, in a form users and machines can
read. The format is in the kit's `parity/README.md`; `oss-check` validates it.

- It records the upstream package, its pinned version and commit, the pinned PHP environment and the
  command that regenerates the fixtures.
- **The coverage matrix** has one row per upstream ability: public method, helper, config key and its
  default, route, command, view, event, validation rule. The inventory is complete and reviewed; nothing
  is left out. Each row is:
  - `covered`: named tests prove it. Each test entry points at a specific test or case
    (`tests/limit.rs::multibyte_ellipsis`, `conformance/cases/str.json#limit-multibyte`), not just a file;
  - `diverged`: the port deliberately differs, with a reason a reviewer accepted;
  - `planned`: not done yet.
- At least one row is marked `core`: the abilities a typical app uses.
- **Levels**, reported together with the counts of covered, diverged and planned rows:
  - `partial`: some core rows are still planned;
  - `core`: every core row is covered or diverged;
  - `full`: every row is covered or diverged. This is the target for every port.
- **Coverage** (for example on a port tracker) is covered rows divided by all rows. Diverged rows count as
  accounted for, not as covered.
- A release claims only rows with tests.
- PHP is the oracle. Fixtures are generated by the pinned PHP project, never written by hand. The
  `php-parity` skill teaches the workflow.

## 6. Repository layout

| Path | What |
| --- | --- |
| `README.md`, `CHANGELOG.md`, `LICENSE`, `NOTICE` | The front page, the release history, the licence and third-party notices |
| `CONTRIBUTING.md`, `SECURITY.md`, `SUPPORT.md` | Real copies, so they are in every clone |
| `AGENTS.md`, `CLAUDE.md` | Instructions for coding agents; `CLAUDE.md` holds only `@AGENTS.md`. `AGENTS.md` links these standards at the pinned kit commit |
| `.agents/skills/` | The kit's skills, vendored at the pinned kit commit; `.claude/skills` links to it |
| `kit.toml` | The kit pin and the package's settings for the kit |
| `scripts/kit` | Runs the kit at the pinned commit |
| `docs/` | User documentation only (the `package-docs` skill): Markdown files directly in `docs/`, `docs/index.md` links every page in reading order, one `# Title` per page, relative links; published packages cover getting started, task recipes (cookbook), troubleshooting/FAQ, migration (ports), feature guides as scope warrants, and security notes where relevant |
| `design/` | Internal specs, decisions and threat models. Not published on the docs site |
| examples | Programs that compile in CI: `examples/` in the main crate (Rust), `Example*` functions (Go) |
| `conformance/` | **(ports only)** The PHP oracle: the pinned PHP project, cases and generated fixtures |
| `parity.toml` | **(ports only)** The coverage matrix and parity level |

Files in `docs/` whose name starts with `_` or `.` are drafts and are never published. `docs/home.toml`
(the package's page on the docs site) is optional.

## 7. Compatibility

- **Rust:** edition 2024; MSRV 1.99 unless the package raises it (a breaking change). The MSRV is set in
  `rust-version` and checked in CI. The framework dependency is
  `laravel-rust = { version = "0.4", default-features = false }`: a range, never an exact pin. A
  framework-free core crate is preferred when the logic doesn't need the framework.
- **Go:** the `go` directive in `go.mod` is the minimum Go version. CI tests it with
  `GOTOOLCHAIN=local`, so an automatic toolchain upgrade can't hide a failure. The framework
  is required at its current minor when imported (`require go.laravel.com v0.4.0`).
- The README's compatibility table lists, per crate or module, the lowest supported framework release,
  the latest tested release, and the MSRV or Go version. The central daily run ([14](#14-ci)) tests the
  lowest release on the minimum toolchain, the latest release, and the framework's head.

## 8. Quality

- Every public item has a doc comment. Ports name the PHP equivalent where one exists (`Str::limit` in
  PHP). In an application port, only binary targets are exempt from this rule; every library target
  keeps it, even one in the same crate.
- **Rust:** `#![forbid(unsafe_code)]` and `#![deny(missing_docs)]` in every library crate (or the same
  levels in `[workspace.lints]`), unless a document in `design/` justifies an exception. No `unwrap` or
  `expect` in library code: `clippy::unwrap_used` and `clippy::expect_used` are denied, and
  `clippy.toml` allows them in tests. Errors are typed and `#[non_exhaustive]`. Enforced by `oss-check`
  and clippy.
- **Go:** `gofmt`, `go vet` and staticcheck are clean; every exported name has a doc comment; examples are
  `Example*` functions, so they appear on pkg.go.dev.
- A dependency budget: each new dependency is justified in the pull request. No unused dependencies.
- No `TODO` in released code: open an issue instead.
- Tests sit next to the code; integration tests in `tests/` (Rust) or `*_test.go` (Go).
- Benchmarks only where the README makes a speed claim, measured with `kit bench`, never invented.

## 9. Security and privacy

- `SECURITY.md` in every repository: how to report (GitHub private vulnerability reporting, which is
  turned on), the response time, and the supported versions with an end date for each.
- Each package has a triage owner and a backup among the maintainers.
- `cargo-deny` (advisories, licences, sources) or `govulncheck` run in `kit ci` and in the central
  daily run.
- **No telemetry.** A package never phones home, never counts installs or usage, and contacts no server
  except where its documented purpose requires it (a mail driver sends mail). Usage figures come only
  from public data: registries, GitHub and the docs site.
- **Security-sensitive packages** (authentication, captcha, cryptography, signing, uploads, sessions,
  anything that parses untrusted input into code) set `security_sensitive = true` in `kit.toml`.
  Turning the flag off is reviewed by a maintainer. Before each release they need:
  - a threat model in `design/threat-model.md`;
  - fuzz targets for every parser of untrusted input, with the corpus committed;
  - **an independent review** of the release candidate's commit: a maintainer, or independent agent
    reviews (a `review-port` audit and a security review) that didn't author the change. It is recorded
    in the release pull request. Anything they can't settle goes to a maintainer.
- An advisory for one port of a package is checked against its other ports (Rust and Go) before it is
  published.

## 10. Contributing

**Every kind of contribution is welcome, including AI-assisted ones; quality is judged by tests and
review, not by who or what wrote it.** Bug reports, failing tests, parity cases, docs fixes and features
are all welcome, and small pull requests are fine. Public contribution follows `CONTRIBUTING.md`:

- Fork, branch, open a pull request. `main` only moves through pull requests.
- In every pull request, say what you checked and what happened. A behaviour change includes a test; a
  docs change says how it was checked; a failing regression test is welcome on its own. `scripts/kit ci`
  (tests, lints and `oss-check`) must pass before merge.
- Use your own Git identity. Commit messages and pull request titles follow Conventional Commits
  ([15](#15-versioning-and-breaking-changes)).
- Large changes start with an issue, so the design is agreed before the code.
- A maintainer reviews every pull request, and approves the first CI run of a first-time contributor.
- **Maintainers' commits** carry no AI attribution: no `Co-Authored-By:` trailer naming a coding agent
  and no "Generated with …" line. `oss-check` applies this when the Git author name is `Bowerbird SI`.
  Contributors' commits are never failed for how they were written. When merging, a maintainer may remove
  AI attribution from a commit message, keeping the original author and every human co-author trailer.

## 11. Releases

The `release-package` skill has the steps; versioning rules are in [15](#15-versioning-and-breaking-changes).

- A maintainer decides when to release. A merge never authorises a release.
- `kit release` prepares it on demand: the version bump, the changelog draft and the tag.
- Original Rust workspaces with `[package] independent_crates = true` use explicit member versions
  and a changelog beside each member's Cargo manifest. Pass `--crate NAME` to prepare, verify or
  bootstrap a release, and supply the same name when dispatching `release.yml`. Release tags take
  the form `NAME/vX.Y.Z`. Every verification and publication step checks the selected member;
  the workflow does not bump or publish its siblings.
- **Rust:** crates.io **trusted publishing** over OIDC, from the release workflow, with no stored
  token. Before publishing, check each packaged crate (`cargo package --list`): licences, notices and
  assets are in it, nothing stray is, and dependency requirements between the repository's own crates
  name the new version. Publish dependencies first. If a publish fails halfway, check the crates already
  published against the release commit and resume at the first unpublished one. Each crate has a GitHub
  team owner and at least two named owners with a recovery path.
- **Go:** every released module (each folder with its own `go.mod`) is tagged at the same reviewed commit;
  a submodule's tag carries its path (`adapter/v0.3.0`). For major version N ≥ 2 the module path and
  imports end in `/vN`. Before tagging, build a clean consumer against the candidate; after pushing the
  tags, build it again against each tagged module with no local replacements.
  Every file in a Go module must have a path the Go module proxy accepts (for example, no path element
  ending in `.`), and `kit ci` checks this by building the module zip.
  Anyone with write access to a Go package repository can publish a module version by
  creating a tag. Grant write access only to people trusted to release.
- Release artifacts carry **GitHub artifact attestations** (build provenance). The GitHub release notes
  come from the changelog, migration notes included.
- Released tags never move.
- A package whose listing on the docs site is approved sets `[readme] listed = true` in its release pull
  request, so the tagged commit can be listed. After the release, the docs site pins that commit.

## 12. Lifecycle

- Each package states a maintenance status in its README and `kit.toml`: `active`, `maintenance`
  (fixes only) or `unmaintained`. It is separate from release maturity (`0.x` or `1.x`).
- **(ports only)** Upstream tracking: when the PHP package releases, the fixture owner re-pins it,
  regenerates the fixtures and triages the differences; ports that share those fixtures follow
  (`track-upstream`).
- An unmaintained package records the last supported framework release, its successor or migration
  path, and who still answers security reports.

## 13. Upstream

- A gap in the framework becomes a focused issue or pull request on the framework's repository
  (`laravel/rust-framework`, `laravel/go-framework`). Search first. Describe the general need, not our
  package's internals. The `upstream-contribution` skill has the steps.
- A bug in the PHP package is reported upstream with a reproduction. The port keeps PHP's behaviour and
  records it under "Differences from PHP" only if it chooses to differ.

## 14. CI

- CI logic lives in the kit (`kit ci`), not in workflow files. A package's `.github/workflows/ci.yml` is
  a thin wrapper that calls the kit's reusable workflow on push and pull request. Moving to another CI
  system replaces only the wrapper.
- `kit ci` runs: formatting, lints, tests, docs, the MSRV build, `cargo-deny` or `govulncheck`, the
  semver report, the examples, `oss-check` and, for ports, the parity check.
- Packages have **no scheduled workflows**, no dependency bots and no automerge. Nothing in a package
  starts CI by itself.
- **One central daily run** in the kit tests every package against the framework, checks advisories over
  every lockfile and reports how far behind the kit each package is. Package code is untrusted input to
  it: each package runs in an isolated, unprivileged job with a read-only token. A separate reporting
  job, which never runs package code, reads the structured results, groups failures with a common cause
  (one framework commit breaking forty packages is one problem), and opens or updates one issue per
  problem in the kit repository, keyed so a repeat updates the same issue.
- Workflows pin every action by full commit SHA with a version comment, set `permissions` explicitly,
  never use `secrets: inherit` or `pull_request_target`, and use no secrets in pull request workflows.
  Enforced by `oss-check`.
- The pinned kit owns `release.yml`. `kit upgrade` renders it and `oss-check` rejects local edits.
- Runners: GitHub-hosted `ubuntu-24.04`.

## 15. Versioning and breaking changes

One policy for every package, Rust and Go, ports and original packages. The `versioning` skill teaches
it.

### Version numbers

- **SemVer, with our rule for `0.x`.** Public releases start at `0.1.0`. While the major is zero, we
  reserve the **minor** bump for breaking changes, and add compatible features and fixes in patches:
  `0.3.0` may break `0.2.x`; `0.2.5` may not break `0.2.4`. This matches how Cargo resolves `0.y`
  requirements; for Go, which gives `v0` no guarantee, it is our promise. From 1.0 on, the major is the
  breaking number, and Go module paths gain `/vN` for N ≥ 2.
- **A package's version is its own,** not the framework's. Each release states the framework range it
  supports, in the README's compatibility table and in the manifest (`laravel-rust = "0.4"`, never an
  exact pin).
- **Lockstep inside a repository.** All published crates of one repository (a core and its adapter)
  share one version number and release together; the bump is the largest any of them needs, and their
  requirements on each other name that version. The same holds for the Go modules of one repository.
  Users never have to match versions.
- **Pre-releases** (`-alpha.N`, `-beta.N`, `-rc.N`) only when users are waiting on a large change.
- **1.0** comes only when:
  - the framework itself has reached 1.0;
  - **(ports only)** the parity level is `full`;
  - there was no breaking change for three months;
  - an independent review (`review-port`, or a design review for original packages) is done.

### What counts as breaking

**A change is breaking if code, builds or documented behaviour that the previous release supported stop
working.** The list below is a guide, not the whole definition. Breaking changes need the breaking bump:

- a public API removed, renamed or with a changed signature; a public type made less general;
- **Rust:** a variant added to an enum that isn't `#[non_exhaustive]`; a public field added to a struct
  users can construct; a new trait method without a default; a public Cargo feature removed or no
  longer enabling what it did; a type losing `Send`, `Sync` or another auto trait; a dependency's type
  in the public API moving to an incompatible version of that dependency;
- **Go:** a method added to an interface users implement; a field added that makes a comparable struct
  incomparable; a changed exported constant or variable type;
- a config key renamed or removed, or a **documented default changed**;
- a route, URL, view name, template function, command name or event name changed;
- a database migration that isn't purely additive;
- **observable output changed** against the contract of the previous release: rendered HTML, formatted
  strings, JSON shapes, error messages that apps might match;
- **(ports only)** following a new upstream version whose output differs;
- a supported framework release dropped, or a newer framework minor required;
- the MSRV or the minimum Go version raised.

These rules hold after 1.0 too: there, "the breaking bump" is a major.

Not breaking:

- additions that leave existing construction, matching, trait and interface use, features and type
  guarantees valid;
- new optional config keys whose defaults keep today's behaviour;
- new variants of a `#[non_exhaustive]` enum;
- widening the supported framework range while keeping the old floor;
- **restoring a promise the previous release already made:** a fix that brings output back to what that
  release documented, or (ports) to what its already-pinned PHP version produces. The changelog entry
  names the contract it restores. Changing the contract itself, or following a newly pinned PHP version,
  is breaking.

### Designing so that changes don't break

- **Rust:** `#[non_exhaustive]` on public enums and on structs that may grow; builders, or `Default`
  with struct update syntax, for options; sealed traits for traits users shouldn't implement; additive
  Cargo features only; non-exhaustive error enums; avoid exposing other crates' types in the public API
  unless they are part of the package's purpose.
- **Go:** functional options or option structs; no exported struct fields that may change; small
  interfaces, defined where they are consumed; errors as values with `errors.Is` sentinels.

### Checking it

- On pull requests, `kit ci` runs `cargo-semver-checks` (Rust) or `gorelease` (Go) against the previous
  release on the same support line, and **reports** the bump the change requires. A first release has
  no baseline; the check then validates the package alone.
- On the release pull request, `kit release` **enforces** it: the proposed version must be at least the
  required bump, including for incompatible Go `v0` changes, which `gorelease` reports without failing.
- Output changes are caught by the parity and golden tests. A pull request that changes a fixture adds a
  changelog entry, marked **Breaking:** or under "Fixed" with the contract it restores.

### Deprecation

- Deprecate before removing: `#[deprecated(since = "0.4.0", note = "use … instead")]` in Rust, a
  `// Deprecated: use … instead.` paragraph in Go.
- Keep a deprecated item for at least **one minor release** in `0.x`, and until the next major after
  1.0.
- The changelog's "Deprecated" section names the replacement.

### Changelog and commits

- `CHANGELOG.md` follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/): Added, Changed,
  Deprecated, Removed, Fixed, Security. Each breaking line starts with **Breaking:**, and each breaking
  release has a short migration note with before and after code.
- Commit messages and pull request titles follow
  [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/), with `!` for a breaking
  change (`feat!: …`, `fix(config)!: …`).
- `kit release` reads the commits since the last tag and the semver report, proposes the next version
  and moves the hand-written Unreleased entries into the dated release section. If Unreleased is
  empty, the command drafts entries from commits for a maintainer to review. No bot opens release
  pull requests on a schedule.

### Support, backports and yanks

- The **latest minor** gets fixes.
- When a framework minor forces a breaking package release, the previous line gets **security fixes for
  three months**. `SECURITY.md` lists each supported line with its end date.
- Release only the next patch from a protected `release/X.Y` branch based on that line's last tag.
  Restrict creation and updates to repository administrators. Require the same package CI as on
  `main` and review the fix against the line's previous release. Allow only the exact branch in the
  release environment alongside `main` and any other protected support lines. Record the patch in
  the changelog on `main` too. Keep the newest line as the latest GitHub release.
- **Yank** (Rust) or **retract** (Go) only versions that are unsafe or badly broken, and only after a
  fixed version is out. Name every affected crate and version; for Go, put the `retract` directive (with
  its reason) in the module's newest release and keep it in later ones. Publish the exact upgrade step
  for users. Never yank to signal a deprecation.
- Released tags never move.

### Tandem ports and upstream versions (ports only)

- The Rust and Go ports of one PHP package version independently.
- Each `parity.toml` records the upstream version it follows, and the README shows it ("follows
  mews/captcha 3.5").
- Each fixture set has one owner. The other port pins the owner's commit and copies the fixtures with
  `kit parity sync`; it never regenerates or edits them.
- A new upstream major is handled with `track-upstream`. If it changes behaviour, the port takes a
  breaking bump.

## 16. Trust and authority

A developer who opens a package should see within seconds that it is engineered, tested and maintained.
**Every signal must be true and backed by a check.** A badge that lies does more harm than no badge. The
`readme` skill teaches this section.

### Related packages

`kit readme` links the public Rust or Go twin and any related public Bowerbird packages named in `kit.toml`.
It links to their docs only when they are in the pinned catalogue.

### The badge row

One line under the title with at most seven signal badges, then the community link. Each signal links
to its evidence. `kit readme` generates the signals from the repository at that commit (`kit.toml`, the
manifests, `parity.toml`, the release tags). `oss-check` fails when the row is stale or has badges added
to it. All badges use the same shields.io style.

| # | Badge | Links to | Shown when |
| --- | --- | --- | --- |
| 1 | CI | the CI runs on `main` | always |
| 2 | Status: `pre-release`, `alpha`, `beta` or `stable`, plus `maintenance` or `unmaintained` when it applies | the README's status section | always |
| 3 | crates.io version (Rust) or pkg.go.dev reference (Go) | the registry page | released |
| 4 | docs.rs (Rust, released), otherwise the guide | the API docs, or the guide on the docs site once listed (`docs/index.md` before) | always |
| 5 | PHP parity, for example "parity: core · 412 fixtures" | the README's parity table | ports |
| 6 | MSRV (Rust) or Go version | the compatibility table | always |
| 7 | Licence: MIT | `LICENSE` | MIT-only packages, unless it gives way to stay within seven |
| 8 | `unsafe` forbidden (Rust), or OpenSSF Scorecard | the crate roots, or the published Scorecard report | Rust when every first-party library crate forbids `unsafe` (never for security-sensitive packages); Scorecard only once its report is published |
| | Community: Discord | https://bowerbird.si/community | always, outside the seven signal badges |

- `[package] status` in `kit.toml` is `pre-release` until `CHANGELOG.md` has a dated release section
  (`## [X.Y.Z] - YYYY-MM-DD`), and one of `alpha`, `beta` or `stable` from the release pull request that
  adds it. The registry badges appear from that pull request too, so the badges don't change when the tag
  is created. `oss-check` enforces that.
- Colours carry meaning: green for passing, stable and full parity; blue for facts; orange for
  pre-release and alpha.
- No download counts until they are worth showing, no star or social counts, no vanity badges, and
  never a badge for something that isn't checked. The static Discord badge shows no member or online count.

### Evidence in the README

- **(ports only)** The parity table: upstream package and version, the counts of covered, diverged and
  planned rows, fixture counts and the date last verified. Generated from `parity.toml` by `kit readme`.
- **(ports only)** "Differences from PHP": honest and specific. Admitted differences build more trust
  than claims.
- **Benchmarks** only with their method: hardware, the command that reproduces them, versions, date and
  raw numbers next to a named baseline (for a port, the PHP original). Generated by `kit bench`.
- **Counts** of tests, parity fixtures and fuzz targets, generated by `kit readme`.
- The quick start, the compatibility table, the maintenance status and the credits
  ([4](#4-readme)).

### Voice

- Plain, short sentences. Say what the package does and show it.
- No emoji in headings, and no promotional words in publisher-written prose. `oss-check` keeps the
  list (*blazing*, *seamless*, *robust*, *comprehensive*, *powerful*, *leverage* and similar) and checks
  README and docs prose, skipping code, link targets and quotations.
- No speed adjective without a benchmark.

### Repository presentation

- The GitHub description matches the crate or module description. Topics include `laravel`, `rust` or
  `go`, `laravel-rust` or `laravel-go`, and the package's domain. The homepage is the package's page on
  `https://oss.bowerbird.si`. Checked by `oss-check` when it can read the GitHub API.
- **Findability.** People and agents search for the PHP package's name, and the crate names don't contain
  it. So, for a port:
  - the crate or module description, the `kit.toml` description, the README's first sentence and the
    docs index lead with "Rust port of `vendor/package`" (or "Go port of …"), and the description ends with
    the disclaimer. An independent implementation leads with "Independent Rust implementation of the
    behaviour of `vendor/package`" (or "Independent Go implementation…") instead;
  - crates.io `keywords` (at most five) are `laravel`, the domain words and the PHP package's names (for
    `mews/captcha`: `captcha`, `mews`); `categories` are set;
  - GitHub topics are `laravel`, `laravel-rust` or `laravel-go`, `rust` or `go`, the domain words and the
    PHP package (`mews-captcha`).
  `kit new` writes all of this. `oss-check` warns about missing keywords or leads and fails if an
  independent implementation uses `port of <upstream>` in these descriptions.
- **Rust registry metadata:** `homepage` is the package's page on `https://oss.bowerbird.si`,
  `documentation` is its docs.rs page, `repository` is its GitHub repository; `description`, `keywords`,
  `categories`, `readme` and `rust-version` are set. **Go:** a package doc comment and the `go`
  directive. An application port's binary-only crate may omit `documentation` and skip docs.rs.
- A social preview image per package, generated by `kit social` in one design (name, description, parity
  level). It is set on the repository and used by the docs site.
- History shows the work: Conventional Commits, pull requests with a test section, a changelog entry per
  release. Start with a small scaffold, then add features in pull requests.
- **(ports only)** Once a port covers about 75% of its PHP package (covered rows divided by all rows), a
  maintainer adds it to the community port tracker ([package-port.laravel.cloud](https://package-port.laravel.cloud)).
