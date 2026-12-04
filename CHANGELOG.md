# Changelog

All notable changes to the package kit. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and kit releases are tagged `kit-vX.Y.Z`.

## [Unreleased]

### Added

- `STANDARDS.md`: the rules for every package, including versioning and breaking changes (15) and trust
  and authority (16).
- Skills: `port-package`, `new-package`, `php-parity`, `review-port`, `track-upstream`,
  `package-docs`, `readme`, `versioning`, `release-package`, `adopt-kit`, `triage-contributions`,
  `upstream-contribution`.
- Standards after an independent review: a general definition of breaking changes, Rust and Go
  specifics, the rule for output fixes, release and backport mechanics for crates and Go modules,
  stricter parity rows, a human review for security-sensitive releases, an isolated central daily run,
  and no telemetry.
- No AI attribution in commits or pull requests; `oss-check` fails a commit that has it, and generated
  packages turn Claude Code's off in `.claude/settings.json`.
- Organisation defaults: profile, contributing guide, security policy, support, code of conduct,
  issue templates and the pull request template.
