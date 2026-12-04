---
name: release-package
description: Release a bowerbird-si package to crates.io or as a Go module tag. Use when a maintainer has decided to release: preparing the version and changelog with kit release, checking the packaged archive, trusted publishing, attestations, release notes, and the docs site update afterwards.
---

# Release a package

A maintainer decides to release; a merge never does. Versioning rules: the `versioning` skill.

## 1. Before

- `main` is green and up to date; you release from `main`.
- **Ports:** `scripts/kit parity check` passes and `parity.toml` is current. The README claims only rows
  with tests.
- **Security-sensitive packages:** the threat model is current, fuzz targets have run, and a maintainer
  who didn't write the code reviewed it.
- A `review-port` (or design review) is done for a first release and for 1.0.

## 2. Prepare

```sh
scripts/kit release            # proposes the version, drafts the changelog, shows the plan
scripts/kit release --apply    # writes the version and changelog on a release branch
```

`kit release` reads Conventional Commits since the last tag. Check its proposal with the `versioning`
skill and edit the changelog draft: plain sentences, **Breaking:** markers, a migration note for a
breaking release. Open a pull request titled `chore(release): vX.Y.Z` and merge it when CI is green.

## 3. Check the package

**Rust:**

```sh
cargo package --list -p <crate>   # LICENSE, NOTICE, README and assets are in; nothing stray
cargo publish --dry-run -p <crate>
```

Publish dependencies first (the core before the adapter). One version for every crate in the
repository.

**Go:** the tag matches the module path; a submodule's tag is prefixed with its path
(`adapter/v0.3.0`). From `v2` the module path ends in `/v2`. Test from a clean consumer module:

```sh
cd "$(mktemp -d)" && go mod init example.test/consumer && go get github.com/bowerbird-si/<module>@vX.Y.Z
```

## 4. Publish

- Tag the merged release commit: `git tag -s vX.Y.Z` (or annotated), and push the tag.
- The release workflow publishes with **crates.io trusted publishing** over OIDC (no stored token) and
  attaches **artifact attestations** to release artifacts.
- The GitHub release notes are the changelog section, migration note included.
- Released tags never move. A bad release is fixed by a new release, then yanked or retracted
  (the `versioning` skill).

## 5. After

- Check the crate page (crates.io, docs.rs) or `pkg.go.dev` shows the new version.
- Update `SECURITY.md`'s supported versions when a minor was added.
- Update the package's entry on the docs site (`bowerbird-si/docs`, `packages.toml`): the pinned
  commit and status.
- **Ports** covering about 75% or more of their PHP package: list them on the community port tracker.
