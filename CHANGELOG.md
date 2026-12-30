# Changelog

All notable changes to the package kit. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and kit releases are tagged `kit-vX.Y.Z`.

## [Unreleased]

### Changed

- The kit's own checks and the central daily run use Bowerbird runners. The daily run starts in the evening and
  checks three packages at a time.

### Fixed

- The central daily run checks more than 256 packages in separate batches and reconciles issues once.

- Local and pull request checks accept completed Go comparisons on older support lines
  when gorelease cannot suggest a version. Changes that require more than a patch fail.

## [0.3.32] - 2026-12-30

### Added

- Go and Rust packages can publish the next patch of an older line from a protected
  `release/X.Y` branch. See the release skill for branch and environment setup.

### Fixed

- Release preparation updates versioned app image references in Markdown guides.
- Generated licence notices cover third-party code and data.
- Go push checks accept a completed comparison when the release tag lands during the run.

- The central daily run removes the shared Cargo build output after each check, so a large package no longer
  fills the runner's disk and ends without a result.

## [0.3.31] - 2026-12-20

### Fixed

- Release preparation moves hand-written Unreleased entries verbatim and drafts entries from commits
  only when Unreleased is empty.
- App-port releases check that the published GHCR version tag can be pulled anonymously. If the
  package is private, the workflow links to its settings and can resume after it is made public.

## [0.3.30] - 2026-12-19

### Added

- Packages link to Discord through a static README community badge, a Questions and help contact link
  in the issue chooser, and a `SUPPORT.md` guide. `kit upgrade` refreshes the issue chooser configuration
  and adds the support guide where it is missing. After upgrading, run `scripts/kit readme` to refresh
  the badge row.

## [0.3.29] - 2026-12-17

### Changed

- When the Rust framework head is a newer minor than a package requires, the fleet no longer builds that
  package at the head (Cargo would ignore the patch). The package goes on one checklist issue per minor
  ("framework head is 0.4; packages still require an older minor"), which shrinks as packages move and
  closes when empty. Before, every package got its own "Framework head was not selected" issue.

## [0.3.28] - 2026-12-17

### Changed

- New packages target Laravel for Rust 0.4 (`laravel-rust = { version = "0.4", default-features = false }`)
  and Laravel for Go v0.4.0 (`require go.laravel.com v0.4.0`). STANDARDS and the skills name 0.4. Existing
  packages move with `kit outdated` and their next minor release.

## [0.3.27] - 2026-12-15

### Changed

- The fleet reports kit lag as one checklist issue, updated in place and closed when empty, instead of one
  issue per package. A package is overdue when a newer kit minor exists, or when any newer release has
  waited more than 14 days. Patch releases no longer open an issue in every package at once.

### Fixed

- The fleet report spaces its GitHub writes and waits out secondary rate limits, so a run no longer stops
  halfway through its issues. Its job timeout is 30 minutes.

## [0.3.26] - 2026-12-15

### Fixed

- The fleet removes each case's checkout and build output before the next case starts. Large packages such
  as oxblade ran a hosted runner out of disk, which left the whole fleet run incomplete.

## [0.3.25] - 2026-12-15

### Fixed

- The fleet's framework-head check patches every framework crate the package uses (`laravel-rust-core`,
  `laravel-rust-http` and the rest), not only `laravel-rust`. Mixed git and crates.io copies of the same
  crate caused false failures.

## [0.3.24] - 2026-12-15

### Added

- `kit new --license <SPDX expression>` for packages that bundle third-party material.

### Changed

- `oss-check` requires every non-MIT licence text in `LICENSES/`, and every licence a third-party
  section of `NOTICE` states, to appear in the package's licence expression (`kit.toml` for Go,
  `Cargo.toml` for Rust). **Breaking:** released packages with undeclared bundled licences fail
  `oss-check` after upgrading until they declare them.

## [0.3.23] - 2026-12-14

### Fixed

- Go release checks skip retracted and permanently unfetchable base tags, and bound retries for older tags.

## [0.3.22] - 2026-12-14

### Added

- `kit ci modzip` catches Go module zip errors in committed files before release.

## [0.3.21] - 2026-12-12

### Fixed

- Generate independent-implementation leads for Rust and Go, and report older "port of" wording with
  the replacement in `oss-check`.

## [0.3.20] - 2026-12-11

### Fixed

- The Rust release workflow's `verify` job gets 90 minutes, as Go's does. Multi-crate workspaces ran out of
  the 60-minute cap after verifying, before uploading the verified artifacts.

## [0.3.19] - 2026-12-11

### Added

- `kit outdated` reports framework minor freshness for Rust workspace crates and Go modules. It supports
  JSON output and an opt-in strict exit code. Network-enabled `oss-check` warns when a requirement is behind.

### Changed

- New Laravel package scaffolds show how to opt into Laravel for Rust 0.3 or Laravel for Go v0.3.0.

## [0.3.18] - 2026-12-10

### Fixed

- Check crates.io manifest limits before tagging, suggest publishable port keywords, and show bootstrap upload rejection details.

## [0.3.17] - 2026-12-10

### Fixed

- First releases set `[readme] listed = true` so the docs site can list the package. `oss-check` warns
  when a released package still sets it to false.

## [0.3.16] - 2026-12-09

### Fixed

- First releases switch the package's own git install snippets to registry installs. `oss-check`
  rejects stale installs in `docs/home.toml` and warns about them in the README.

## [0.3.15] - 2026-12-09

### Fixed

- Release verification and PR CI pass the GitHub read token so package builds and tests do not inherit it.

## [0.3.14] - 2026-12-09

### Added

- Go modules can exclude individual packages from `kit ci test-386` with `[ci] test_386_exclude`.

## [0.3.13] - 2026-12-08

### Added

- Go packages now run 32-bit tests in the `kit ci test-386` step. To opt out, set
  `test-386 = "Reason for skipping."` under `[ci.skip]` in `kit.toml`.

## [0.3.12] - 2026-12-08

### Added

- Commit messages can use a `Changelog: skip` trailer to leave that commit out of the release draft.

### Fixed

- Public GitHub API reads use a signed-in `gh` session if the anonymous quota is exhausted.
- First release drafts leave out ordinary pre-release fixes and still flag breaking changes.

## [0.3.11] - 2026-12-08

### Fixed

- Release jobs retry artifact downloads that return HTTP 404 while GitHub makes newly uploaded artifacts available.

## [0.3.10] - 2026-12-08

### Fixed

- `kit release --apply` refreshes secondary Cargo lockfiles that also pin older published versions of the same crates.

## [0.3.9] - 2026-12-08

### Fixed

- `kit release --apply` updates the supported-versions table in `SECURITY.md` for new release lines,
  and `oss-check` flags empty or unreleased tables in released packages.

## [0.3.8] - 2026-12-07

### Fixed

- Generated README links to docs, parity, Rust lint evidence and Rust bundled-data notices
  now point to GitHub so they work from packaged crates.

## [0.3.7] - 2026-12-07

### Fixed

- Pass `GH_TOKEN: ${{ github.token }}` to the release workflow's `Verify the release` step in both
  Rust and Go templates (keeping the `verify` job at read-only `contents: read`) so `oss-check`
  avoids anonymous GitHub API rate limits on hosted runners.

## [0.3.6] - 2026-12-07

### Fixed

- Release jobs retry briefly when GitHub has not yet exposed a newly created tag. Recovery can
  finish after a failed Tag job if every required tag and original verification artifact checks out,
  and uploads any remaining verified Rust crates before finalizing.
- `kit parity validate` and `kit oss-check` validate test references on every parity row that names them.

## [0.3.5] - 2026-12-06

### Fixed

- `kit readme` links the `unsafe forbidden` badge to the crate root that forbids unsafe code.
- `kit readme` reports the lowest supported and latest tested framework releases. For Rust it uses the
  Cargo requirement and `Cargo.lock`; for Go both values come from the requirement in `go.mod`.
- `kit parity regenerate --local` and `kit parity check --local` skip the image-only `[regenerate] setup`.

## [0.3.4] - 2026-12-06

### Added

- Rust crates can declare bundled-data licences alongside MIT and generate a matching README badge and licence line.
- `kit release --setup` checks whether an app port's GHCR image is public without using GitHub credentials.

## [0.3.3] - 2026-12-06

### Fixed

- App release smoke tests pin Ubuntu manifests per architecture so Docker can run both targets without
  an image-store digest collision. The OCI build still uses the multi-platform base.

## [0.3.2] - 2026-12-06

### Added

- Related packages: `kit readme` renders a "Related packages" section that links the package's Rust or Go
  twin (paired by name, or set with `[readme] twin`) and up to six `[[readme.related]]` entries (`package`, a
  bowerbird-si repository name, and `why`, one plain line of at most 80 characters). Docs links come from the
  docs site's catalogue. `oss-check` checks the schema and, with the network, that each package is public.

### Changed

- `oss-check` pins the docs site's checker at `5b5284b`. Docs code fences must use a language the docs site
  can highlight (`env` becomes `dotenv`, otherwise `text`), and a released package's docs and `home.toml` must
  not call it pre-release or install it only from git or a path.

## [0.3.1] - 2026-12-06

### Added

- `scripts/kit upgrade --to` takes an official kit release tag or full commit SHA without a local kit checkout.

### Changed

- `STANDARDS.md` section 1 names Blade companion packages (`oxblade-<thing>`) and application ports
  (`ox<name>`). `kit new` accepts an `oxblade-<thing>` name for a Laravel package without `--no-laravel`.
- Documented that app-port release builds use the binary crate's default features.

### Fixed

- Ordinary `scripts/kit` commands validate cache ancestors before creating or using a cached checkout.
- `kit upgrade` rejects symlinked or out-of-package skill paths before changing the pin.
- Upgrading a port after changing its kind to `app-port` adds the missing README install section and starter Dockerfile.
- `oss-check` compares upstream names against Cargo keywords case-insensitively and suggests lowercase keywords.
- GitHub upstream topics use lowercase `owner-repository` in both `kit new` and `oss-check`, without the host prefix.

## [0.3.0] - 2026-12-06

### Added

- Implemented application ports (`kind = "app-port"`), published to crates.io and as attested
  release binaries and a multi-platform OCI image. Verify builds and smoke-tests the application.
  Finalize and recovery use the original receipt-bound bytes.
- App releases use the existing `actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6` (v4.2.2)
  pin for binary and image attestations. No new action pins are required. The kit pins the ORAS 1.4.0
  download by SHA-256 and the BuildKit, Ubuntu and QEMU images by digest.
- Ports can pin GitHub upstreams and preserve their literal tags. Packagist pins still omit the leading
  `v`, and shared fixture checks and sync accept either form for Packagist.

### Changed

- `oss-check` pins the docs site's checker at `20b81c3`, which accepts application ports and rejects
  versioned GHCR install examples for an app that has not been released.

## [0.2.9] - 2026-12-06

### Added

- Decision 0005: application ports (`kind = "app-port"`), published to crates.io and as attested
  release binaries and an OCI image. Not implemented yet.
- Go packages can declare bundled data under other licences with `[package] license` in `kit.toml`, an
  SPDX expression that includes MIT (for example `MIT AND ODbL-1.0`). `kit readme` uses it for the badge and
  licence line, and `oss-check` requires each extra licence's text in `LICENSES/` and a mention in `NOTICE`.

### Changed

- Expanded the `package-docs` skill and `STANDARDS.md` section 6 to define the standard for package
  documentation: required and recommended page types (getting started, concepts and guides, `cookbook.md`
  task recipes, reference, PHP migration, troubleshooting/FAQ, security notes, `docs/home.toml`),
  compiled/tested example rules, clean Markdown without leaked rustdoc `# ` lines, and cross-links.

### Fixed

- `kit new --kind port` avoids duplicate description prefixes and writes upstream versions without a leading `v`. Shared fixture checks and sync accept either form.
- `kit parity check` verifies a follower's fixtures against the pinned owner, just like `kit ci`.
- Fleet Rust head checks pass the framework patch to nested Cargo invocations.
- Fleet reports check kit lag with the report job’s token, keeping package checks token-free.
- `kit readme` adds missing Laravel disclaimers to the README and docs index and prints Cargo description edits.

## [0.2.8] - 2026-12-05

### Added

- Original Rust workspaces can prepare, verify, publish and recover an independent crate release.
  Each crate has its own changelog, version baseline, tag and verified release bundle.

## [0.2.7] - 2026-12-05

### Added

- Generated icon data crates can declare approved asset licences alongside MIT. The kit checks the
  SPDX expression and requires the asset licences and notices in the packaged crate.

### Fixed

- `kit release --apply` also refreshes other lockfiles that pin the workspace's crates by path, such as
  `fuzz/Cargo.lock`, with `cargo update -p` for those crates only. `--locked` builds of a fuzz workspace no
  longer fail after a version bump.

### Changed

- `oss-check` pins the docs site's checker at `fa83006`. A package with no released version now fails when its
  docs pages or `home.toml` show registry install lines for its own artifacts (`cargo add name@version`,
  `go get module@v…`). Use bare names, `--git` or `--path`, `@latest` or a commit until the first release.

## [0.2.6] - 2026-12-04

### Fixed

- `kit release` no longer adds a version to a path-only dev-dependency on a workspace crate. Cargo drops
  such a dev-dependency from the published manifest, and versioning it made `cargo package` look it up on
  crates.io, which broke a dev-dependency cycle (a crate's tests using the crate that depends on it) on a
  first publish. A dev-dependency that already has a version is still updated; remove that version by hand
  to break such a cycle.

## [0.2.5] - 2026-12-04

### Fixed

- The generated `AGENTS.md` follows the upstream licence: an independent port tells implementers never to read
  or translate the upstream source. `oss-check` fails an independent port whose `AGENTS.md` says the code may be
  ported. Fix an existing `AGENTS.md` by hand (it isn't managed by `kit upgrade`).

### Changed

- The `release-package` skill says a recovered release needs `--predicate-type` to verify.

## [0.2.4] - 2026-12-04

### Added

- Upstream licence rules for ports (`STANDARDS.md` section 2). `oss-check` reads `[upstream] license` in
  `parity.toml` as an SPDX expression.
  - MIT-style upstreams (MIT, BSD, ISC and similar) may be translated. `NOTICE` must keep their
    licence text below their name.
  - Every other licence, Apache-2.0 included, needs an independent implementation. The README needs a
    `Provenance` section, and `NOTICE` must say so and claim no translated code.
  - An expression the kit can't classify fails until a maintainer records `porting = "independent"`.
  - `kit new` writes the matching `NOTICE`, README and `CONTRIBUTING.md` text, and fetches the upstream
    licence text at the pinned commit. It reads every licence Packagist lists, including releases that
    inherit it in Packagist's minified data. It writes `NOASSERTION` instead of guessing MIT when the
    lookup fails.
  - `kit upgrade --adopt` reads an existing `parity.toml` and adds `NOTICE` to ports.
  - Existing ports whose `NOTICE` still holds the "Copy the upstream LICENSE text here" placeholder now fail.
- The `port-package` skill checks the licence before anyone reads the source, describes the two-session
  process for independent implementations, and adds a provenance review to the publish bar. The
  `track-upstream` skill re-checks the licence at every re-pin and keeps the upstream diff with the spec
  writer.
- Release recovery (`gh workflow run release.yml -f version=X.Y.Z -f recover=true`) finishes a GitHub
  release from a newer `main` once the original tag and every package version exist. It binds the
  receipt and verified bundle to the original run, checks the registry checksums (Rust) or the proxy
  versions against the tagged commit (Go), and signs a recovery provenance statement naming the tagged
  commit and the original run. Run `kit upgrade` to take the new workflow.
- Rust and Go release recovery sign verified assets with
  `actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6` (v4.2.2). Organisations that
  allowlist actions by commit need this pin before packages upgrade.

### Fixed

- Rust bootstrap checks that the receipt and crate bundle belong to the original run.
- Finalize revalidates the draft just before publishing and requires a stable release.

### Changed

- A maintainer adds ports to the community port tracker; package sessions don't open those pull requests.
- `kit ci` prints the Go toolchain that builds each pinned Go tool and the exact toolchain of the
  `minimum` step, so a flaky run is easier to tell from a real failure.

## [0.2.3] - 2026-12-04

### Fixed

- Release runs no longer read the GitHub environments API, which still returned `HTTP 403` in jobs after the
  tag. GitHub enforces the `release` environment's branch policy on each job that names it, and
  `kit release --setup` checks its configuration. Runs still check that `main` points to the verified commit.
- `kit release --setup` also checks the actions inside the kit's reusable workflow (for example
  `Swatinem/rust-cache`), read at the pinned commit, including workflows it calls. GitHub checks them against
  the caller's allowlist. A workflow that can't be read at its pin is reported as unchecked.

### Changed

- The `release-package` skill says that an Actions allowlist must include every action the package's
  workflows use, at its pinned commit, and that a kit release which changes a pinned action says so in
  this changelog. Today the Rust `release.yml` uses
  `rust-lang/crates-io-auth-action@63a7064947ceca9989005e118db3a5fecdc9259f`.

## [0.2.2] - 2026-12-04

### Fixed

- `release.yml` no longer fails in `verify` with `HTTP 403` from the GitHub API. The kit's public API reads
  were anonymous, and hosted runners share the anonymous rate limit per IP address.
  - `verify` writes nothing, so it no longer reads the `release` environment. The tag and publish stages
    still check it before they write.
  - Public reads send the job's read-only token (`KIT_GITHUB_READ_TOKEN`). The kit removes it from its
    environment at startup, so builds and other child processes never see it. If the token lacks access,
    the read falls back to anonymous.
  - Rate-limited reads are retried, and the error now shows GitHub's message and the remaining limit.
  - Jobs that read the environment have `actions: read`. Run `kit upgrade` to take the new `release.yml`.

## [0.2.1] - 2026-12-04

### Fixed

- `kit release --setup` checks that every action and reusable workflow the package's workflows use is allowed
  by the effective Actions policy (repository or organisation), and prints the exact pinned line an
  organisation admin adds. A blocked action made the first `release.yml` runs fail at startup.

## [0.2.0] - 2026-12-04

The release system: unattended, verified releases for Rust and Go packages. See the `release-package`
skill and `design/decisions/0004-release-workflow.md`.

### Added

- `release.yml` for every package, started with `gh workflow run release.yml -f version=X.Y.Z` on `main`
  after the release pull request is merged and green. No required reviewer; the `release` environment is
  limited to `main`.
  - **Verify** (read-only): `kit ci`, the version against the manifests, a dated changelog section, the
    required semver bump, and the packaged archives.
  - **Rust:** the tag job claims an annotated tag bound to a receipt (commit, run attempt, artifact digest,
    crate names); a fresh upload job with no package checkout sends the verified `.crate` bytes to crates.io
    through trusted publishing (OIDC). A retry skips crates already published with the same checksum.
  - **Go:** separate tag, consumer (read-only clean build through the proxy, tolerating its cached 404s)
    and finalize jobs; the source archive is made from the tagged commit and attested.
  - Artifact attestations and a GitHub release with the changelog section.
- `kit release verify`, `kit release publish`, and `kit release bootstrap --token-file` for a crate's first
  crates.io publish, which can't use trusted publishing yet. Bootstrap runs from a separately verified kit
  checkout and opens the mode-0600 token file only after checking the run, the receipt, the tag and the
  digests.
- `kit release --setup [--apply]`: the `release` environment, a `main` ruleset requiring the `kit / kit ci`
  check with no force pushes, deletions or bypass, and immutable `v*` tags.
- `oss-check` fails when `release.yml` differs from the kit's template; `kit upgrade` rewrites it and
  re-pins the package's kit links.

### Changed

- `oss-check` runs the docs site's `check-package` at `a8fab6e`: a Go proxy 404 right after a first publish
  falls back to `sum.golang.org` before failing, and renamed framework dependencies count.

### Known gaps

- Anyone with write access can create a version tag; for a Go module that is a release. Grant write access
  only to people trusted to release. To be revisited with a release GitHub App before outside maintainers
  get write access.

**Upgrading:** run `kit upgrade` (it adds `release.yml`), then `kit release --setup` to check the repository
settings; `--apply` creates what's missing.

## [0.1.8] - 2026-12-04

### Fixed

- `[readme] listed` comes before the listing, not after: set it to `true` once the package's listing on the
  docs site is approved, in the release pull request, because the site lists only packages that say
  `true`. The template comment, the `readme` and `release-package` skills and `STANDARDS.md` §11 say so.
- `kit upgrade` renames the old `parity_badge` key to `listed`, with the new comment.
- `oss-check --network` warns when the docs catalogue lists the package but `listed` is false.

## [0.1.7] - 2026-12-04

### Changed

- `oss-check` runs the docs site's `check-package` at `165d0cf`, which checks that each docs page's description
  (its first paragraph) is 40 to 200 characters.

### Fixed

- Docs pages generated by `kit new` open with a full sentence, which the docs site uses as the search
  description (40 to 200 characters); the `package-docs` skill says so.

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
