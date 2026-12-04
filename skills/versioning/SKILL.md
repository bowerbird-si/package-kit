---
name: versioning
description: Decide the version bump for a bowerbird-si package, write the changelog entry and migration note, deprecate an API, and design changes so they don't break. Use before every release, when a change might be breaking (API, defaults, output, MSRV, framework minor), and when removing or renaming anything public.
---

# Versioning and breaking changes

The policy is `STANDARDS.md` section 15. This skill is how to apply it.

## Decide the bump

Look at every change since the last release tag (`git log <last-tag>..HEAD`, the changelog's
Unreleased section, and the fixture diff). If **any** of these happened, it is a breaking release:

- public API removed, renamed or its signature changed; a new required trait or interface method; a
  public type made less general;
- a config key renamed or removed, or a **default value changed**;
- a route, URL, view name, template function, command or event name changed;
- a migration that isn't purely additive;
- **observable output changed**: HTML, formatted strings, JSON shapes, error messages;
- a re-pin to an upstream PHP version that changes output (ports);
- a supported framework minor dropped, or a new framework minor required;
- the MSRV or minimum Go version raised.

| Package version | Breaking | New features | Fixes only |
| --- | --- | --- | --- |
| `0.y.z` | `0.(y+1).0` | `0.y.(z+1)` | `0.y.(z+1)` |
| `x.y.z`, x ≥ 1 | `(x+1).0.0` (Go: new `/vN` path) | `x.(y+1).0` | `x.y.(z+1)` |

A bug fix that moves output closer to the documented behaviour (for a port, closer to PHP) is a fix,
not a break. List it under "Fixed" with a note that output changes.

`kit release` proposes the bump from Conventional Commits; check its proposal against the list above.
Commits don't always say what the diff does: a `fix:` that changes a default is breaking.

## Check it

```sh
scripts/kit ci semver    # cargo-semver-checks or gorelease against the last published version
```

The check catches API breaks. It can't see changed defaults or output: those are on you, and on the
fixture and golden-test diffs.

## Write the changelog entry

`CHANGELOG.md`, Keep a Changelog format, under `## [Unreleased]` while working:

```markdown
## [0.4.0] - 2026-12-20

Requires `laravel-rust` 0.3.

### Changed

- **Breaking:** `Config::length` defaults to 6 instead of 5, as in mews/captcha 3.5.
- **Breaking:** requires `laravel-rust` 0.3 (was 0.2).

### Deprecated

- `Captcha::check_api`; use `Captcha::verify` instead. Removed in 0.5.0.

### Fixed

- `str::limit` counts grapheme clusters like PHP's `mb_strimwidth`. Output changes for combining
  characters.

### Migration from 0.3

Before:

    let captcha = Captcha::new(config);

After:

    let captcha = Captcha::builder().config(config).build()?;
```

Every breaking line starts with **Breaking:**. Every breaking release has a migration section with before
and after code.

## Deprecate before removing

1. Add the replacement.
2. Mark the old item:
   - Rust: `#[deprecated(since = "0.4.0", note = "use `verify` instead")]`
   - Go: a paragraph in the doc comment: `// Deprecated: use Verify instead.`
3. Add a "Deprecated" changelog line naming the replacement and the planned removal.
4. Keep it for at least one minor release in `0.x` (until the next major after 1.0).
5. Remove it in a breaking release, with a "Removed" line and a migration note.

## Design so the next change doesn't break

- **Rust:** `#[non_exhaustive]` on public enums, error enums and structs that may grow; builders or
  `Default` plus struct update for options; sealed traits for traits users shouldn't implement; Cargo
  features only add API.
- **Go:** functional options or option structs; no exported fields that may change; small interfaces
  defined where they are used; errors as values with `errors.Is` sentinels.

## Commits and pull request titles

Conventional Commits: `feat: …`, `fix: …`, `docs: …`, `refactor: …`, `test: …`, `chore: …`, with a scope
when it helps (`fix(config): …`) and `!` for breaking (`feat!: …`, `fix(render)!: …`). Explain the
breaking change in a `BREAKING CHANGE:` footer.

## Supported versions

The latest minor gets fixes. When a framework minor forces a package minor, the previous minor gets
security fixes for three months: update the table in `SECURITY.md` in the release pull request.

## Yank or retract

Only for versions that are unsafe or badly broken, and only after a fixed version is out:

- Rust: `cargo yank --version 0.4.1`, and say why in the changelog.
- Go: a `retract` directive in `go.mod` with a comment, released in a new version.

Never yank to signal a deprecation. Never move a released tag.
