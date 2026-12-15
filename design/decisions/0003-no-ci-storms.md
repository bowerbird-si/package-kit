# 3. Nothing in the kit starts CI across repositories

Date: 2026-12-04

## Context

There will be over a thousand package repositories. A bot that opens one pull request per repository, a
scheduled workflow in each, or automerged dependency bumps would start hundreds of CI runs at once, and
the organisation's CI moves to its own runners later.

## Decision

- Packages have no scheduled workflows, no Renovate or Dependabot, and no automerge. `oss-check` fails a
  package that has any of them.
- The kit repository has the only scheduled job: one daily run that tests every package against the
  framework (lowest, latest, head), checks advisories in every lockfile and reports kit lag. It writes
  issues in the kit repository only, one per problem, grouped by cause.
- Kit lag is one checklist issue, updated in place. A package is on it when a newer kit minor exists, or
  when any newer kit release has waited more than 14 days, so patch releases do not churn every package.
- Packages take kit releases and dependency updates when someone next works on them (`kit upgrade`).

## Consequences

- Kit releases never start CI anywhere; lag is visible in the daily run's issues instead.
- A security advisory reaches a package through an issue in the kit repository, and someone acts on it.
