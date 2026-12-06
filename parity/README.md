# The PHP parity contract

A port promises a PHP package's behaviour. This contract fixes the parts every port shares: how the PHP
side is pinned, how fixtures are regenerated and compared, how their origin is recorded, and how
`parity.toml` describes coverage. What fixtures contain and how a port asserts them stays with each
package: tagged values and exact float bits for a formatting library, byte-exact HTML for a template
engine, step-by-step scenarios for a captcha.

`oss-check` validates `parity.toml`; `kit parity` runs the contract; the `php-parity` skill teaches the
workflow.

For a GitHub upstream, set `[upstream] package` to `github.com/owner/repo`, `version` to
the tag, `commit` to the full commit SHA and `url` to the repository's HTTPS URL.
`oss-check --network` checks the tag and peels annotated tags if needed. The regeneration
command receives the pinned repository and commit as `KIT_UPSTREAM_REPOSITORY` and
`KIT_UPSTREAM_COMMIT`. Run the oracle against the commit, not the tag.

## 1. The pinned environment

The **normative** PHP environment is a container image pinned by digest, named in `parity.toml`:

```toml
[environment]
image = "dunglas/frankenphp:1.13.1-php8.4-bookworm@sha256:433c1d21…"   # name:tag@sha256:<64 hex>
php = "8.4"

[environment.packages]       # what the lock file resolves, for people reading the file
"mews/captcha" = "3.5.1"
"laravel/framework" = "v13.45.0"
```

- The PHP side is a Composer project in `conformance/php/` with a committed `composer.lock`. The lock
  file, not `[environment.packages]`, is what pins the versions; the table repeats them for readers and
  must agree with it.
- Fixtures generated outside the image (a local PHP, another version) may be used while developing, but
  are never committed. A port may check extra runtimes (another PHP or ICU version) as long as the
  normative set comes from the image.
- Moving the image or the lock file is a re-pin: the `track-upstream` skill.

## 2. One regeneration command

```toml
[regenerate]
setup = "install-php-extensions gd intl @composer >/dev/null"   # optional, runs first, as root
command = "conformance/generate.sh"                              # from the repository root
outputs = ["conformance/fixtures"]                               # everything the command writes
hand_maintained = ["conformance/fixtures/differences.json"]      # optional: see below
```

`scripts/kit parity regenerate` runs `setup` and `command` in the image, with the repository mounted at
`/work`, and hands the files back to the caller's user. The command:

- is deterministic: the same inputs give byte-identical outputs. Freeze clocks, seed randomness, fix the
  locale and timezone, sort keys and lists whose order PHP doesn't define;
- changes no tracked file outside `outputs`. Ignored files (Composer's `vendor/`, test caches) are fine;
- may share an output directory with **hand-maintained** files listed in `hand_maintained`, such as an
  agreed list of differences that a follower needs next to the fixtures. The command never writes them,
  provenance doesn't cover them, and the diff check still requires them unchanged;
- exits non-zero when PHP throws where a case doesn't expect it.

## 3. Provenance

Every fixture set records where it came from, in one of two ways:

- **per file:** a top-level `generated_by` object in each JSON fixture;
- **per set:** a `manifest.json` at the root of an output directory, covering every file in it.

Both carry at least:

| Field | Meaning |
| --- | --- |
| `generator` | The script that wrote the file, relative to the repository root |
| `php` | The full PHP version (`8.4.27`) |
| `packages` | Every Composer package that shapes the output, with its installed version |

Add what else changes output: `icu`, `tzdata`, `unicode`, `extensions` (with versions, for example
`{"gd": "2.3.3"}`), a seed.

An output may also hold **design vectors**: data the generator computes for the ports' shared design
(for example known-answer vectors for a verifier), not upstream behaviour. Mark them in the provenance
(`"design": ["verifier.json"]` in a manifest, or `"kind": "design"` in a file's `generated_by`). They don't
count as PHP fixtures and aren't evidence for an ability row. Generated tables in
source code (not fixtures) carry the same facts in a header comment, plus the upstream's licence.

## 4. The diff contract

In a fixture owner, `scripts/kit parity check` (part of `kit ci`) regenerates in the image and then
requires that git sees **no change** under `outputs`: no modified, deleted or new file. The comparison is
byte for byte, so the generator's formatting is part of the contract (stable key order, a final newline).

When it fails, it prints the changed files and the `git diff --stat`. Read the diff with the
`php-parity` skill: either the committed fixtures are stale (commit the regenerated ones in the same
pull request as the change that explains them) or the generator is not deterministic (fix it).

The port's own tests then compare its output with the committed fixtures, in whatever form suits the
package. That comparison is not part of this contract, with one rule: **a fixture's case id appears in
the test output when it fails**, so a failure points at a case.

## 5. Shared fixtures between ports

When a Rust and a Go port of one PHP package share fixtures, one repository owns them:

```toml
# In the owner
[fixtures]
count = 412
source = "self"

# In the follower
[fixtures]
count = 412                            # copied from the owner by `kit parity sync`; never edited
source = "github.com/bowerbird-si/laravel-rust-captcha@<40-hex commit>:conformance/fixtures"
path = "testdata/conformance"          # the follower's copy
```

- Only the owner regenerates. The follower has no `[environment]` and no `[regenerate]`: it inherits both
  from the owner at `source`, so the two can't drift.
- The follower copies with `scripts/kit parity sync`. It fetches the owner at the pinned commit, replaces
  `path` with the owner's files, writes `path/SOURCE` (the owner, commit and path; written only by
  `sync`), and copies the owner's `[fixtures] count` into the follower's `parity.toml`. If the owner's
  provenance carries a `format_version` that differs from the previous copy, `sync` says so, so the
  follower can update its runner.
- In a follower, `scripts/kit parity check` and `kit ci` both check the copy against the pinned owner.
  The files (excluding `SOURCE`), upstream pin, fixture count and ability ids must match. A leading
  `v` in the upstream version does not affect the comparison. The check needs the network, not Docker.
- **The ability ids are shared.** The follower's `[[ability]]` ids equal the owner's at the synced commit
  (checked by `kit ci`), so the docs site can show both ports side by side. Each port keeps its own
  status and tests.
- Moving `source` to a newer owner commit is how the follower takes new fixtures. Format changes are
  agreed with the owner first.
- The owner defines `count`: the number of cases its fixtures hold, by one rule it states in
  `conformance/README.md`.

## 6. `parity.toml`

```toml
schema = 1

[upstream]
package = "mews/captcha"                                   # the Composer name
version = "3.5.1"
commit = "7154a930e88bdb7b02630b14105c5b7b3ecc7fb4"         # full SHA of that release
license = "MIT"                                            # SPDX; decides the porting rules (STANDARDS.md section 2)
url = "https://github.com/mewebstudio/captcha"

[environment]                                              # section 1
[regenerate]                                               # section 2 (owners only)
[fixtures]                                                 # section 5; count = cases across all fixture files

[parity]
level = "core"                                             # partial | core | full
verified = 2026-12-04                                      # the last date `kit parity check` passed in full

[[ability]]
id = "captcha.create"                                      # stable, lowercase
upstream = "Captcha::create($config = 'default', $api = false)"
status = "covered"                                         # covered | diverged | planned
core = true
tests = [
  "crates/captcha/tests/create.rs::default_profile_matches_php",
  "conformance/cases/api.json#create-default",
]

[[ability]]
id = "captcha.check.timing"
upstream = "Captcha::check() compares with ==="
status = "diverged"
reason = "Compared in constant time; PHP's === leaks the length of the common prefix."

[[ability]]
id = "captcha.config.fonts"
upstream = "config('captcha.fontsDirectory')"
status = "planned"
```

Rules (checked by `oss-check` unless noted):

- **Every upstream ability has a row:** public methods and helpers, facades, config keys and their
  defaults, routes, commands, views, events, validation rules, translations, middleware. Completeness is
  checked in review (`review-port`), not by a machine.
- A `covered` row must name tests. Tests are optional on other rows. When any row names tests,
  `kit parity validate` and `oss-check` check that each reference exists:
  - `path::name`: a test function declared in that file: `fn name` in Rust (`crates/x/tests/a.rs::limit_ascii`),
    `func Name(` in Go, where `Test*`, `Fuzz*`, `Example*` and `Benchmark*` all count. A subtest is
    written `path::TestName/sub/case`; the check finds `TestName`.
  - `path#case-id`: a conformance case: the file contains that id as a JSON string. Ids are the fixture
    owner's, in whatever style it uses (`create-default`, `correct_once`).
  - A bare file name is not enough.
- A `diverged` row has a `reason` of at least a sentence, and the README's "Differences from PHP" lists
  it.
- At least one row has `core = true`.
- The claimed `level` may not exceed what the matrix supports: `full` when no row is `planned`; `core`
  when no core row is `planned`; otherwise `partial`.
- `verified` is not in the future.

## 7. What the docs site shows

The docs site reads `parity.toml` at the commit it publishes and builds:

- the parity table on the package's page;
- the badge JSON at `https://oss.bowerbird.si/badges/<slug>/parity.json`, a shields.io endpoint:

  ```json
  {"schemaVersion": 1, "label": "PHP parity", "message": "core · 412 fixtures · mews/captcha 3.5", "color": "green"}
  ```

  Colours: `full` brightgreen, `core` green, `partial` yellow. The site builds it with `badge()` from
  `kit/parity.py` at the kit commit the package pins, and `scripts/kit parity badge` prints the same JSON
  from a checkout, so both sides agree.
- a section with the id `php-parity` on the package page, which the README badge links to.

Coverage, for a port tracker, is covered rows divided by all rows.
