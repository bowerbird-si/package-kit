# 4. Release from the verified tip of main

Date: 2026-12-04

## Decision

A maintainer or agent dispatches `release.yml` on `main` after the reviewed release PR is
merged and green. The checked-in workflow is rendered from the pinned kit. `oss-check`
enforces the template and `kit upgrade` replaces it. The `release` environment allows
deployments only from `main` and has no required reviewer.

The default main ruleset blocks force pushes and deletion and requires the GitHub Actions
`kit / kit ci` check on the commit being pushed. It has no bypass actors. GitHub's required
PR rule restricts direct pushes and can reject a fast-forward from the CLI even after a PR
has passed CI. The required-check ruleset permits a fast-forward when the check is green
on that exact SHA. Opening and reviewing the PR remains a maintainer procedure. A writer
can push any fast-forward commit that satisfies the required check. A repository that
enforces PRs with fresh approving reviews also needs the exact GitHub Actions CI check to
pass setup. Use a GitHub-supported PR merge path for that configuration. Check for the SHA that actually received the reported status before pushing.
See [ruleset options](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)
and [required check troubleshooting](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks).

## Threat model

- A writer can dispatch a release. The input selects a stable version whose manifests and
  changelog are checked at the dispatch SHA. The branch policy blocks other refs. Tagging,
  registry upload and release publication check the verified SHA against the live `main`
  tip. GitHub ref checks and registry writes are separate API operations. Keep `main` at
  the dispatched commit until the release finishes.
- A writer who changes `main` can alter the CI or release workflow, kit pin or build and
  satisfy a check with changed code. Review those files before fast-forwarding. Administrators
  can change the environment and rules. The kit, pinned actions, GitHub runners and registries
  are trusted. Verification executes package code on a read-only runner. Archive hashes
  bind later jobs to its output and cannot protect against a compromised verifier.
- Rust claims the verified annotated tag before publishing. The upload job checks out only
  the pinned kit and downloads the verified bundle and the trusted tag job's immutable
  receipt by artifact ID. The receipt binds repository, commit, version, run ID and attempt,
  bundle ID, manifest digest and the publishable crate names read at the checked commit.
  Go records the checked module paths and their digest. The uploader checks each archive's
  compressed size, aggregate compressed size, decompressed size, member count and
  metadata before upload. It hashes and sends one archive at a time and waits for the
  registry index checksum before sending a dependent crate. It polls after an ambiguous
  PUT and leaves further upload attempts to a retry of the release. It runs no package tools.
  The short-lived registry token is scoped to the upload step and excluded from child environments. A separate runner attests
  the crate archives and publishes the GitHub release. The job checks the draft's complete
  asset list immediately before publishing. GitHub's separate asset and publish API calls
  leave a race for a concurrent writer. Setup reports immutable releases where available.
- Rust bootstrap runs with isolated Python from outside the package, using a fresh checkout
  of the official kit verified against the package pin. It checks the canonical workflow,
  the exact attempt's successful Verify and Tag jobs, the immutable tag receipt, the
  annotated tag and the approved names and bytes before opening a mode-0600 token file.
  The receipt artifact uses a fixed name per attempt and upload fails on a name collision.
  A scoped first-publish token exists temporarily outside GitHub. Enable Trusted Publishing
  Only on each new crate and revoke the bootstrap token.
- Go verification and the public-proxy consumer each run on read-only runners without
  OIDC. The tag job has contents write access and runs no Go toolchain. The finalize job
  has contents and attestation write access and OIDC. It builds the attested source archive
  with `git archive` at the checked dispatch commit on its own runner. It runs no Go toolchain.
- The tag ruleset forbids updates and deletions with no bypass. **Accepted for now (4 Dec
  2026):** anyone with write access can create a version tag. For a Go module the proxy
  serves that tag as a release. For a Rust crate a stray tag can block the intended
  release, but registry publication still requires registry authorization. A conflicting
  tag stops the workflow before uploading.
- The built-in GitHub Actions token cannot bypass a creation rule because its app is
  not installed in the organisation. **Revisit trigger:** before anyone outside the
  maintainers gets write access, install a release GitHub App, restrict tag creation
  for `v*` and `*/v*` to it, and create tags using its token.
  See [ruleset creation](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository)
  and the [integration API failure](https://github.com/oras-project/oras-go/issues/1361).

## Recovery

Re-run all jobs on the original dispatch when bootstrap needs a fresh receipt or when
Verify and Tag ran in different attempts. A tag with no registry upload can be reused
if it is annotated and peels to the verified SHA. Bootstrap new Rust crates if needed.
When a crate is uploaded and the release has yet to finalize, the uploader skips identical
unyanked versions after confirming their index checksums. Finalize can continue an existing
draft with matching notes and assets. After a main advance, inspect existing tags and versions
before preparing the next release. Retries enforce the same main check.


## Cargo compatibility

On toolchain updates, capture Cargo's publish request for a dependency-free fixture using
a temporary Cargo home and an alternate registry bound to loopback. Compare the parsed
metadata with the kit uploader's metadata for the exact archive from that request. Extend
the fixture with renamed, target-specific and optional dependencies using a local index.
