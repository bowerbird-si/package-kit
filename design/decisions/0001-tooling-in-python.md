# 1. The kit's tooling is Python, standard library only

Date: 2026-12-04

## Context

The plan sketched `oss-check` as a Rust crate built at the kit revision. The kit serves Rust and Go
packages, runs in every package's CI and on contributors' machines, and must be fetched at the exact
revision a package pins. The docs site's validator, which `oss-check` reuses, is Python.

## Decision

`kit` and `oss-check` are Python 3.11+ scripts using only the standard library. They run straight from a
checkout of the kit at the pinned commit (`scripts/kit` in each package fetches it), with no build step
and no dependencies to install.

## Consequences

- A Go package's CI and contributors need no Rust toolchain, and no package waits for a build before its
  checks run.
- Fetching the kit at a revision is a shallow git fetch; nothing is cached across revisions but the
  checkout itself.
- The kit can import the docs site's validator directly instead of keeping a second one.
- Contributors need Python 3.11 or newer, which current Linux distributions and macOS with Homebrew ship.
- If `oss-check` gains consumers outside the organisation, it can move to its own repository and, if
  speed matters then, to a compiled language.
