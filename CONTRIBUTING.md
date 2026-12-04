# Contributing

Thank you for helping. This guide applies to every `bowerbird-si` package. A package's own
`CONTRIBUTING.md` adds what is specific to it (for example, how to regenerate its PHP fixtures).

The rules are in the [package standards](https://github.com/bowerbird-si/package-kit/blob/main/STANDARDS.md).
This page is the short version.

## Before you start

- **Bugs:** open an issue with the version, a minimal reproduction, and the expected and actual
  output. For a port, say what PHP does.
- **Security problems:** don't open an issue. Report them privately: see `SECURITY.md`.
- **Features and larger changes:** open an issue first so the design is agreed before the code.
- **Small fixes** (typos, docs, a failing edge case): a pull request is enough.

## Make the change

1. Fork the repository and create a branch.
2. Make one change per pull request, with tests.
   - **Ports:** start with a conformance case that shows PHP's behaviour, then regenerate the fixtures
     with the package's command. Never edit generated fixtures by hand.
   - Update the docs in `docs/` when behaviour changes.
   - Every public item has a doc comment.
3. Run the checks:

   ```sh
   scripts/kit ci
   ```

   This runs formatting, lints, tests, docs, the licence and wording checks (`oss-check`) and, for
   ports, the parity check. It needs Python 3.11 or newer plus the package's toolchain (Rust or Go).
   Individual steps run with `scripts/kit ci <step>`; `scripts/kit ci --list` lists them.

4. Commit with a [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) message:
   `fix: keep trailing zeros in number_format`, `feat(config): add a length option`. Mark a breaking
   change with `!` (`feat!: …`) and explain it in the pull request.

Commit messages carry no AI co-author trailer and no "Generated with …" line; describe the change
instead. CI checks this.

Use your own Git identity. We don't require a CLA; by contributing you agree to license your work
under the repository's MIT licence.

## Open the pull request

- Title in Conventional Commits form.
- Describe the change, why, and how you tested it.
- For a breaking change, add a `CHANGELOG.md` entry under "Unreleased" starting with **Breaking:**.
- Pull requests from forks run CI with read-only permissions and no secrets. That's expected.

A maintainer reviews it. We aim to respond within a week.

## Code of conduct

Everyone taking part follows the [code of conduct](https://github.com/bowerbird-si/package-kit/blob/main/CODE_OF_CONDUCT.md).
