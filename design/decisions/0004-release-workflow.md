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
- GitHub enforces the `release` environment's branch policy on every job that names it, before the
  job starts. `kit release --setup` checks the environment's configuration. Release runs don't read
  it: the workflow token can't reliably read the environments API, and a run on another ref
  could skip such a check anyway, because it carries that ref's workflow and kit.
  A successful release therefore doesn't confirm that `release` still allows only `main`: if the
  environment is deleted, GitHub recreates it without protection rules. Run `kit release --setup`
  after changing or recreating the environment.
- A writer who changes `main` can alter the CI or release workflow, kit pin or build and
  satisfy a check with changed code. Review those files before fast-forwarding. Administrators
  can change the environment and rules. The kit, pinned actions, GitHub runners and registries
  are trusted. Verification executes package code on a read-only runner. Archive hashes
  bind later jobs to its output and cannot protect against a compromised verifier.
- The Tag job uploads its receipt before claiming the annotated release tags. It records
  the upload action's artifact ID and ZIP SHA-256 in each tag message. A matching existing
  tag can be reused. A replacement receipt gets a different ID even if its bytes are identical.
- The Rust upload job checks out the pinned kit. A normal upload checks the existing tag's
  receipt line against the Tag job's outputs without checking out the package. A recovery
  upload also checks out the tagged tree with full history and no persisted credentials.
  It checks the current dispatch and its kit pin, tag ancestry, and the bound original
  receipt and verification bundle. It reads package manifests without executing package
  tools. The receipt binds repository, commit, version, run ID and attempt,
  bundle ID, manifest digest and the publishable crate names read at the checked commit.
  Go records the checked module paths and their digest. Rust jobs fetch raw ZIPs by
  artifact ID, cap verifier ZIP downloads at 60 MiB, and check the digest, allowed files and
  entry sizes before extraction. Go Verify passes the module digest as a job output.
  The Rust uploader checks each archive's
  compressed size, aggregate compressed size, decompressed size, member count and
  metadata before upload. It hashes and sends one archive at a time and waits for the
  registry index checksum before sending a dependent crate. It polls after an ambiguous
  PUT and leaves further upload attempts to a retry of the release. It runs no package tools.
  The short-lived registry token is scoped to the upload step and excluded from child environments. A separate runner attests
  the crate archives and publishes the GitHub release. The job uploads assets in process
  by release ID. Immediately before publishing, it fetches that ID again and checks the tag,
  notes, draft state and complete asset list. A concurrent writer can still make changes
  between the final reads and the publish PATCH. Setup reports immutable releases where available.
- Rust bootstrap runs with isolated Python from outside the package, using a fresh checkout
  of the official kit verified against the package pin. It checks the canonical workflow,
  the annotated tag via the public GitHub API and the original Verify and Tag jobs
  under the same rules as recovery, including step checks if Tag failed. It downloads the receipt by the ID
  in the tag and checks the ZIP against the SHA-256 in that same tag before trusting
  the approved names or opening a mode-0600 token file. It also checks the receipt and
  bundle IDs against the original run's artifact list, even when it uses a local bundle.
  A scoped first-publish token exists temporarily outside GitHub. Enable Trusted Publishing
  Only on each new crate and revoke the bootstrap token.
- Go verification and the public-proxy consumer each run on read-only runners without
  OIDC. They allow about 30 minutes for exact versions to propagate. A checksum lookup can
  confirm that the version is indexed while a proxy edge still returns a cached miss.
  The tag job has contents write access and runs no Go toolchain. The finalize job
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

Before a tag is claimed, re-run all jobs if Verify and Tag ran in different attempts.
After a tag is claimed, its receipt ID and digest are fixed. Bootstrap new Rust crates
using the run that produced the tag, then re-run failed jobs with the original
successful Verify and Tag outputs. Bootstrap can still use the original receipt
after a downstream retry. A full rerun creates a different receipt and cannot reuse the tag.
If the original receipt is deleted or expires, prepare a new version. When a crate is
already uploaded, the uploader skips the identical unyanked version after confirming its
index checksum. Finalize can continue a draft with matching notes and assets. Retries enforce the same main check.

A recovery dispatch uses the current `main` and its kit pin. Every required annotated tag
must point to the tagged commit in that history and bind the same receipt. The receipt identifies
the repository, version, tagged commit, and original run attempt. Verify must have completed
successfully in that attempt. Tag must have completed successfully or failed after reaching the
claim step. For a failed Tag job, the API must show that **Prepare the tag receipt** and
**Upload the tag receipt** completed successfully and that **Claim and verify the release tags**
completed with success or failure. Missing, skipped, or ambiguous steps fail recovery.
Recovery checks the original run's paginated artifact list for one
receipt and, for Rust, one verifier bundle with the expected names for that attempt. It
compares their IDs, run IDs and source SHAs, and checks their ZIP digests. Recovery checks the
Rust registry checksums or all bound Go tags and exact versions on the proxy. If verified
Rust versions are missing, the protected upload job uses trusted publishing for existing
crate names and skips versions whose checksums already match. New crate names still need
bootstrap. Image publication and finalization wait for any scheduled upload to succeed.
The Go consumer
then builds against those public versions in a read-only job that checks out the tagged commit
with credentials disabled and has no OIDC access. Finalize requires that build to succeed.

Finalize uses the tagged commit for the release notes and artifact subjects. It checks for
drafts with its write token before attesting because a read-only token may not see them.
Recovery creates no tags. If a matching release is already published,
recovery fetches its attestation bundles and uses `gh attestation verify --bundle` without
passing credentials. GitHub CLI verifies each asset's digest, signature, signing workflow,
source ref and predicate type. The kit compares the verified SLSA source commit with the tag,
or compares the verified recovery predicate with the tag and original receipt.

The finalize job in a recovery run signs the verified subjects with the custom predicate type
`https://github.com/bowerbird-si/package-kit/attestations/release-recovery/v1`.
`source.repository` and `source.commit` identify the tagged source and `tag` names its release
tag. `verification.run_id` and `verification.run_attempt` identify the original attempt that passed Verify and the Tag checks described above. `verification.receipt` contains its receipt's `artifact_id` and ZIP
`sha256`. `signer.run_id`, `signer.run_attempt` and `signer.commit` identify the recovery
dispatch whose workflow signs the attestation. The kit matches the predicate's signer commit
against the certificate's signer and source digests. The predicate's tagged source commit
can differ from the dispatch commit on `main` and must be its ancestor. The regular release
continues to use SLSA build provenance.

Verify the signature, subject digest and exact workflow identity with
`gh attestation verify --source-ref refs/heads/main` as shown in the
[release-package skill](../../skills/release-package/SKILL.md#recover-a-stopped-release).
Compare the signed source and tag against the annotated tag and the verification fields
against its receipt and the referenced run.

## Cargo compatibility

On toolchain updates, capture Cargo's publish request for a dependency-free fixture using
a temporary Cargo home and an alternate registry bound to loopback. Compare the parsed
metadata with the kit uploader's metadata for the exact archive from that request. Extend
the fixture with renamed, target-specific and optional dependencies using a local index.
