---
name: release-package
description: >-
  Release a bowerbird-si package to crates.io or as a Go module tag. Use when a maintainer has
  decided to release: preparing the version and changelog with kit release, checking the packaged
  archive, trusted publishing, attestations, release notes, and the docs site update afterwards.
---

# Release a package

A maintainer decides to release; a merge never does. Versioning rules: the `versioning` skill.

## 1. Before

- `main` is green and up to date; you release the latest line from `main`. A fix for an older supported
  line is released from that line's branch (the `versioning` skill).
- **Ports:** `scripts/kit parity check` passes and `parity.toml` is current. The README claims only rows
  with tests.
- **Security-sensitive packages:** the threat model is current, fuzz targets have run, and the release
  candidate's commit has an independent review: a maintainer, or independent agent reviews (a `review-port`
  audit and a security review) that didn't author the change, recorded in the release pull request.
  Anything they can't settle goes to a maintainer.
- A `review-port` (or design review) is done for a first release and for 1.0.

## 2. Prepare

```sh
scripts/kit release            # proposes the version, drafts the changelog, shows the plan
scripts/kit release --apply    # writes the version and changelog on a release branch
```

`kit release` reads Conventional Commits since the last tag and the semver report, and refuses a version
smaller than the required bump. Check its proposal with the `versioning` skill and edit the changelog draft: plain sentences, **Breaking:** markers, a migration note for a
breaking release. In the same pull request:

- set `[package] status` to `alpha`, `beta` or `stable` for the first release (`oss-check` requires it
  once the changelog has a dated section);
- set `[readme] listed = true` if the package's listing on the docs site is approved, so the tagged commit
  is one the site can list;
- run `scripts/kit readme`.

Open a pull request titled `chore(release): vX.Y.Z` and merge it when CI is green.

## 3. Check the package

**Rust:**

```sh
cargo package --list -p <crate>   # LICENSE, NOTICE, README and assets are in; nothing stray
cargo publish --dry-run -p <crate>
```

One version for every crate in the repository, and the crates' requirements on each other name it
(check the packaged `Cargo.toml`). Publish dependencies first (the core before the adapter).

**Go:** before tagging, build a clean consumer against the candidate checkout:

```sh
cd "$(mktemp -d)" && go mod init example.test/consumer
go mod edit -replace github.com/bowerbird-si/<module>=/path/to/checkout && go mod tidy && go build ./...
```

For major version N ≥ 2, the module path and every import end in `/vN`.

## 4. Publish

- Tag the merged release commit: an annotated tag for every released module, all at the same commit
  (`v3.0.0` for the root module, `adapter/v3.0.0` for a submodule). Push the tags.
- **Go:** build the clean consumer again, now against each pushed tag, with no `replace`:
  `go get github.com/bowerbird-si/<module>@vX.Y.Z && go build ./...`.
- The release workflow publishes with **crates.io trusted publishing** over OIDC (no stored token) and
  attaches **artifact attestations** to release artifacts.
- The GitHub release notes are the changelog section, migration note included.
- **Rust:** if a publish fails halfway, compare the crates already on crates.io with the release commit and
  resume with the first unpublished crate. Never publish a different commit under the same version.
- Released tags never move. A bad release is fixed by a new release, then yanked or retracted
  (the `versioning` skill).

## 5. After

- Check the crate page (crates.io, docs.rs) or `pkg.go.dev` shows the new version.
- Update `SECURITY.md`'s supported lines and their end dates when a breaking release was made.
- Update the package's entry on the docs site (`bowerbird-si/docs`, `packages.toml`): the pinned
  commit and status.
- **Ports** covering about 75% or more of their PHP package (covered rows divided by all rows): list
  them on the community port tracker.
