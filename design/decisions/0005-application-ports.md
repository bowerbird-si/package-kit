# 5. Application ports

Date: 2026-12-06

Status: decided.

## Context

Some ports are whole applications built on Laravel for Rust, such as a wiki or a CRM, not libraries.
They follow a PHP application pinned at a tag in its own repository rather than a Packagist package. People
run them; other crates rarely depend on them. The kit's rules for ports all still apply. Its library rules
(docs on every public item, semver checks) fit the application's library targets but not its binary.

## Decision

A Rust package can set `kind = "app-port"` in `kit.toml`. It is a port in every other respect.

### Distribution

Every release ships three ways from the same verified commit:

1. **crates.io.** Every crate is published, the binary crate included, so `cargo install <name>` works.
   This uses decision 0004's verify, tag, receipt, upload and trusted publishing unchanged. It can't be
   turned off.
2. **GitHub Release binaries.** One archive per supported target, named in `kit.toml` (Linux
   `x86_64-unknown-linux-gnu` and `aarch64-unknown-linux-gnu` first). Each archive holds the executable,
   `LICENSE`, `NOTICE` and the licences of bundled assets.
3. **An OCI image**, `ghcr.io/bowerbird-si/<name>:<version>`, one multi-platform index over the same
   targets, with the same licence files.

A package can turn the binaries or the image off; the image still needs the executables, so Verify builds
them whenever either is on.
Release binaries and the image are built with the binary crate's default features; put everything users need in `default`.

**Everything is built in the read-only Verify job.** Verify builds the executables, smoke-tests each one on
a matching runner or emulator, and assembles the image as an OCI layout. The kit checks digest pins for
literal Dockerfile frontends and external image sources in `FROM`, `COPY --from`, and `RUN --mount`.
This does not pin downloads made by build commands. The package's Dockerfile and build scripts run only
in Verify. The verified manifest records every archive's
file name and digest, the image's index digest and its destination, and the enabled channels. The tag
receipt binds that manifest, as it binds the crate archives today. Binary and image artifacts are uploaded
separately from the crate bundle, with their own size limits, so the crates.io uploader and bootstrap keep
their 60 MiB bound.

**Publishing only copies verified bytes.** Finalize checks the archives against the receipt, attests
them by name and digest, and uploads them. When images are enabled, a separate job checks the OCI layout
against the receipt, pushes it to GHCR, checks the remote digest, and pushes the image attestation. Only
this job gets `packages: write`. ORAS receives a GHCR bearer token scoped to the image repository through
an anonymous file descriptor. The workflow token is not written to a Docker config. The job does not
create a storage record.

**Recovery** (decision 0004) checks every enabled channel against the original receipt before it reports
success: crates.io checksums, the release archives and the image digest, each with a matching
attestation. Before allowing an image push or reporting completion, the Recover job uses
`contents: write` to detect matching drafts and ambiguous releases, which a read-only token may
not see. It runs no package code. Finalize checks again, since another writer can still change
the release between jobs. Recovery may finish a missing upload or push from the original verified
bytes, signing with the recovery predicate when it runs from a later `main`. It stops if the version
tag on GHCR points at a different digest. Recover an image release from a release workflow with the
image channel enabled.

### Checks

- The exemptions apply to the binary **target**, not the package. The binary target drops the doc-comment
  rule for public items and the Rust API comparison. Every library target, including one in the same
  package as the binary, keeps every library rule.
- The binary target keeps `#![forbid(unsafe_code)]`, the `unwrap_used` and `expect_used` lints, the
  privacy and wording checks and `NOTICE`.
- `Cargo.lock` is committed and shipped in the binary crate. Verify inspects the packaged `.crate` for the
  lockfile and runtime assets, and runs a clean `cargo install --locked` at the declared MSRV.
- `[upstream]` in `parity.toml` may pin a GitHub repository at a tag and full commit SHA instead of a
  Packagist package. The kit checks that the tag resolves to that commit when the pin is set or updated,
  and parity runs against the commit.
- The licence rules and the two-session process for non-MIT-style code apply to the application and to
  every dependency the port reimplements. `design/` records each reimplemented dependency's pinned source,
  licence, and whether it was translated or implemented independently.
- The application uses its own name (`oxshelf`, crates `oxshelf-*`), not the `laravel-rust-` prefix.

### README

The registry badge stays, since the crates are published. The docs.rs badge is shown only when a library
crate exists. An Install section shows only the enabled channels: `cargo install --locked <name>`, the
release download, and `docker run ghcr.io/bowerbird-si/<name>:<version>`.

### Versions

`STANDARDS.md` section 15 applies across the application's operator-facing contract and all its published
library APIs. That contract is its data and schema, configuration, HTTP API, CLI and MSRV. A change that
isn't backward compatible for any of them, including an automatic schema change that older versions can't
read, is breaking. The largest bump any part needs governs the shared release. The `versioning` skill gets
a section for applications.

## Consequences

- Only the image publishing job gains `packages: write`. Nothing that runs package code holds a write
  token.
- Releases take longer: each target is built and smoke-tested in Verify.
- The docs site lists applications separately from libraries.
