---
name: port-package
description: >-
  Port a PHP (Laravel) package to Laravel for Rust or Laravel for Go in a bowerbird-si repository.
  Use when starting or continuing a port, building its coverage matrix and parity.toml, deciding
  the build order, or porting the same PHP package to Rust and Go in parallel.
---

# Port a PHP package

A port promises PHP's behaviour in Rust or Go, proven by fixtures that PHP itself generates. The
rules are in `STANDARDS.md` (sections 2, 5, 15 and 16); this skill is the order of work.

## 1. Read the PHP package at a pinned commit

1. Pick the upstream version to follow (the latest stable release) and record its full commit SHA.
2. Read the source, the tests and the docs at that commit. Read the tests closely: they list behaviour
   the docs skip.
3. Check the licence. MIT or BSD code may be ported with attribution in `NOTICE`. Never port from
   php-src, ICU or other C sources; implement from behaviour.
4. List every ability: public methods, helpers, facades, config keys and their defaults, routes,
   commands, views, events, validation rules, translations, middleware. This list becomes the coverage
   matrix.

## 2. Generate the repository

```sh
git clone https://github.com/bowerbird-si/package-kit bowerbird-kit
bowerbird-kit/bin/kit new laravel-rust-<thing> --lang rust --kind port --upstream vendor/package@1.2.3
```

Use `--lang go` and `laravel-go-<thing>` for Go. The generator writes the workspace, `kit.toml`,
`parity.toml`, `conformance/`, the docs skeleton, the thin CI wrapper and the vendored skills. Commit the
scaffold on its own before any feature.

## 3. Write the coverage matrix

Fill `parity.toml` (format in the kit's `parity/README.md`): one `[[ability]]` row per item from step 1,
all `planned` at first. Mark the abilities a typical app uses as `core = true`; at least one row is core.
The matrix is the plan: nothing is dropped silently. Have someone check the inventory against the PHP
package before building on it. A row leaves `planned` only as `covered` (with tests) or `diverged` (with
a reason a reviewer accepted).

## 4. Design natively

- Read the framework's conventions (service providers, config, views, validation) and fit them. Don't
  copy PHP's class shapes when Rust or Go has a better idiom: traits and builders in Rust, functional
  options in Go.
- Keep PHP's names, in the language's case (`Str::limit` becomes `str::limit` in Rust, `str.Limit`
  in Go), so people can find the equivalent.
- Put framework-free logic in a core crate or package; keep the adapter thin.
- Design for change without breaking (the `versioning` skill): non-exhaustive enums, builders or
  options, typed errors.
- Record decisions in `design/decisions/`.

## 5. Build order

1. **The oracle first.** Set up `conformance/php` with the pinned package and write the first cases.
   The `php-parity` skill has the details.
2. **Core behaviour and one real flow, end to end.** For a captcha: generate, render, verify, in a
   route. One real flow finds design mistakes that unit work hides.
3. Then the remaining abilities, row by row. Each row lands with its cases, fixtures, Rust or Go code,
   tests and docs in one pull request.
4. Security-sensitive packages add the threat model in `design/threat-model.md` before the first
   feature, and fuzz targets for every parser of untrusted input.

## 6. Docs and README

- User docs in `docs/` (the `package-docs` skill).
- The README follows the contract and the badge rules (the `readme` skill). Run `scripts/kit readme`
  to regenerate the parity table and counts.
- Every public item has a doc comment naming the PHP equivalent, with an example.

## 7. The publish bar

Before the first release, all of these hold:

- `scripts/kit ci` passes, including `oss-check`;
- the parity level is at least `core`, and every `covered` row has tests;
- the quick start compiles in CI;
- "Differences from PHP" lists every `diverged` row;
- an independent `review-port` audit is done; security-sensitive packages also have an independent security
  review of the release candidate;
- the release follows the `release-package` and `versioning` skills.

## Porting one package to Rust and Go in parallel

Two sessions, one per language, working at the same time:

- **One fixture set, one owner.** One port owns `conformance/` (usually the one that started first).
  The other pins the owner's fixtures at a commit and reads the same files. Changes to the fixture
  format go through the owner.
- **Share findings, not code.** When one side learns how PHP behaves (an edge case, a default, an
  ordering), it tells the other side and adds a case to the shared fixtures.
- **Shared design, native code.** Security design (token format, verification, storage) is agreed once
  and written down in both `design/` folders; each port implements it natively.
- **Independent versions.** The ports release on their own schedules and version numbers; each
  `parity.toml` names the upstream version it follows.
- **Advisories cover both.** A security problem found in one port is checked in the other before either
  advisory is published.
