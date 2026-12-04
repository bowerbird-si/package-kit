---
name: track-upstream
description: Follow a new release of the PHP package a bowerbird-si port is based on. Use when the upstream package or Laravel releases: re-pin, regenerate fixtures, triage the differences, update parity.toml and decide the version bump. Ports only.
---

# Track a new upstream release

## 1. Read the release

Read the upstream changelog and the diff between the pinned commit and the new release. List what
changed: new abilities, changed behaviour, removed abilities, changed defaults.

## 2. Re-pin

1. Update `conformance/php/composer.json` and run `composer update` for the package, in the pinned
   image, so the lock file pins the new version.
2. Update `[upstream]` in `parity.toml`: version and full commit SHA.

## 3. Regenerate and triage

```sh
scripts/kit parity regenerate
git diff --stat conformance/
```

For each changed fixture:

- **PHP's behaviour changed:** follow it in the port. This changes the port's output, so it is a
  breaking change for the port (the `versioning` skill).
- **A bug fix upstream** the port already had right: no code change; note it.
- **Noise:** make the case deterministic.

## 4. Update the matrix

- Add a `planned` row for each new ability.
- Remove rows for removed abilities only in a breaking release; deprecate first.
- Update `fixtures` and `verified`.

## 5. Release

Open one pull request: the re-pin, the fixtures, the code changes, the matrix, the changelog entry
("follows vendor/package 1.3"). Decide the bump with the `versioning` skill. If the Rust and Go ports
share fixtures, tell the other port; the fixture owner re-pins first.
