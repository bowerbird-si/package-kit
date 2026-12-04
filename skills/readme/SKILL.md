---
name: readme
description: >-
  Write or review the README of a bowerbird-si package: the section order, the fixed badge row,
  the evidence sections (parity table, differences from PHP, benchmarks with method, counts), and
  the voice with its banned words. Use when creating a README, adding a badge, making a claim, or
  when oss-check flags the README.
---

# The README

The README decides in seconds whether a developer trusts the package. Every signal in it must be true
and backed by a check (`STANDARDS.md` sections 4 and 16).

## Section order

1. `# <package name>`, the badge row, then one paragraph: what it does and for whom. For a port, name
   the PHP package and the version it follows ("A port of mews/captcha 3.5 to Laravel for Rust").
2. **Quick start**: install plus a short program. It lives in the package's examples (a Rust example, a
   Go `Example` function) and compiles in CI; the README shows the same code. When it needs an app (a
   service provider, a route, a validation rule), it compiles but doesn't run on its own; say so.
3. **PHP parity** (ports): the generated table.
4. **Differences from PHP** (ports): each `diverged` row, plainly.
5. **Installation and configuration.**
6. **Compatibility**: the framework range, MSRV or Go version.
7. **Contributing**: a short, plain welcome. Contributions of every size are welcome, AI-assisted ones
   included ("please say what you checked"); run `scripts/kit ci`; link `CONTRIBUTING.md`; open an issue
   if unsure.
8. **Credits**: the PHP package and other upstream projects, by name and link. Legally required notices
   stay in `NOTICE`.
9. **Status and licence**: the maintenance status, "Community package, not affiliated with Laravel.",
   MIT, and the trust line only if `kit.toml` opts in.

Longer material goes in `docs/` (the `package-docs` skill).

## The badge row

One row, directly under the title, at most seven badges, always in this order. Leave out badges that
don't apply yet; never reorder or add others.

| # | Badge | Rust | Go |
| --- | --- | --- | --- |
| 1 | CI | ✓ | ✓ |
| 2 | Registry | crates.io version, once released | pkg.go.dev reference, once tagged |
| 3 | API docs | docs.rs, once released | — |
| 4 | PHP parity | ports listed on the docs site | ports listed on the docs site |
| 5 | Toolchain | MSRV | Go version |
| 6 | Licence | MIT | MIT |
| 7 | Safety | `unsafe` forbidden (every first-party library crate), or OpenSSF Scorecard once its report is published | OpenSSF Scorecard once its report is published |

`kit new` writes the row; `kit readme` keeps it in order. The exact Markdown per badge is in the kit's
`templates/`; copy it, don't invent styles. The parity badge reads its JSON from the docs site
(`https://oss.bowerbird.si/badges/<slug>/parity.json`), which builds it from `parity.toml` at the commit
the site publishes; add it once the port is listed there. Until then, the generated parity table is the
evidence.

Never: download counts (until they are worth showing), stars, "made with", social badges, or a badge for
something CI doesn't check.

## Generated sections

`kit readme` fills the parts between markers from `parity.toml`, the fixtures and the tests:

```markdown
<!-- kit:parity -->
… generated table …
<!-- /kit:parity -->

<!-- kit:counts -->
… tests, parity fixtures, fuzz targets …
<!-- /kit:counts -->
```

Don't edit inside the markers; edit the source and rerun `scripts/kit readme`. CI fails when the
generated parts are stale.

## Claims need evidence

- **Speed:** only with a `kit bench` result: hardware, command, versions, date, raw numbers next to a
  named baseline (for a port, the PHP original; for an original package, the measured alternative). No
  speed adjective without one.
- **Compatibility:** only versions CI tests.
- **Parity:** only `covered` rows with tests; the level comes from the matrix.
- **Security:** describe what the package does ("answers are hashed with …"), not adjectives.
- **Production use:** the line "Used in production across multiple projects" appears when
  `trust_line = true` in `kit.toml`, a maintainers' decision. Don't name the projects.

## Voice

- Plain, short sentences. Concrete before abstract: show the call and its output.
- Use the reader's words: "PHP's `Str::limit`", not internal names.
- No emoji in headings.
- No promotional words in prose. `oss-check` keeps the list (*blazing, seamless, robust, comprehensive,
  powerful, leverage, effortless, cutting-edge* and similar) and checks README and docs prose, skipping
  code, link targets and quotations. Say what the thing does instead.
- No email addresses or personal names. Credit projects by link.
- No UTM or other tracking parameters in links.

## Check

```sh
scripts/kit readme      # regenerate the generated sections
scripts/kit oss-check   # badge row, banned words, wording rules
```
