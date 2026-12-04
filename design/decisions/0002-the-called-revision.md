# 2. CI fetches the kit at the called revision

Date: 2026-12-04

## Context

A package's CI calls the kit's reusable workflow pinned by commit SHA. The checks it runs must come from
that same commit, not from the package's checkout (which a pull request can change) and not from the
kit's latest commit (which would turn unchanged packages red).

## Decision

`.github/workflows/package.yml` checks out `bowerbird-si/package-kit` at `job.workflow_sha`, the commit of
the called workflow, and refuses to run when that value is empty or not a SHA. It then requires
`kit.toml`'s `[kit] commit` to equal it, and `oss-check` requires the workflow's `uses:` pin to equal it
too. Vendored skills are compared with the kit at that commit.

## Consequences

- One SHA ties together the workflow, the tools, the vendored skills and the stamp. `kit upgrade` moves
  all of them in one change.
- A pull request can't weaken the checks by editing kit files in the package: the tools never come from
  the package's checkout. (It can change the pin, which is visible in review like any change.)
- Moving to another CI system means passing the same SHA to `scripts/kit ci`; nothing else changes.
