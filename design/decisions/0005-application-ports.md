# 5. Application ports

Date: 2026-12-06

Status: decided; not implemented yet. Until it is, an application uses `kind = "original"`.

## Context

Some ports are whole applications built on Laravel for Rust, such as a wiki or a CRM, not libraries.
They follow a PHP application pinned at a tag in its own repository rather than a Packagist package. People
run them; other crates rarely depend on them. The kit's rules for ports (parity, `NOTICE`, the licence
rules in `STANDARDS.md` section 2, upstream tracking) all still apply. Its library rules (docs on every
public item, semver checks) fit the application's library crates but not its binary.

## Decision

A Rust package can set `kind = "app-port"` in `kit.toml`. It is a port in every other respect.

**Distribution.** Every release ships three ways by default, from the same verified commit:

1. **crates.io.** Every crate is published, the binary crate included, so `cargo install <name>` works.
   This uses the same verify, tag, receipt, upload and trusted publishing as a library.
2. **GitHub Release binaries.** One archive per target (Linux x86_64 and aarch64 first), built in the
   read-only Verify job, bound by the receipt digest like the crate archives, and attested.
3. **An OCI image** on `ghcr.io/bowerbird-si/<name>`. It copies the verified binary into a base image pinned
   by digest, and is pushed and attested in Finalize.

A package can turn the binaries or the image off in `kit.toml`. It can't turn crates.io off.

**Checks.**

- The application's library crates keep every library rule.
- The binary crate keeps `#![forbid(unsafe_code)]`, the `unwrap_used` and `expect_used` lints, the
  privacy and wording checks and `NOTICE`. It drops the doc-comment rule for public items.
  `cargo-semver-checks` is optional for it.
- `[upstream]` in `parity.toml` may pin a GitHub repository at a tag and full commit SHA instead of a
  Packagist package. The licence rules and the two-session process for non-MIT-style code apply to the
  application and to every dependency the port reimplements.
- The application uses its own name (`oxshelf`, crates `oxshelf-*`), not the `laravel-rust-` prefix.

**README.** The registry badge stays, since the crates are published. The docs.rs badge is shown only when
a library crate exists. An Install section shows `cargo install <name>`, the release download and
`docker run ghcr.io/bowerbird-si/<name>`.

**Versions.** An application's public contract is its data, configuration, HTTP API and CLI, not its Rust
API. A change that needs a manual migration or breaks a documented API is breaking. The `versioning` skill
gets a section for applications.

## Consequences

- Finalize needs `packages: write` to push the image. That is the only new permission. The binaries and
  the image are built from verified bytes, never in a job holding a write token.
- Recovery (decision 0004) covers the binaries and the image the same way it covers the crate archives.
- The docs site lists applications separately from libraries.
