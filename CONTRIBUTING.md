# Contributing

Thank you for helping. Every kind of contribution is welcome, from a one-line typo fix to a new feature,
and so are contributions written with AI coding agents. This guide applies to every `bowerbird-si`
package; a package's own `CONTRIBUTING.md` adds what is specific to it, such as how to regenerate its
PHP fixtures.

The rules are in the [package standards](https://github.com/bowerbird-si/package-kit/blob/main/STANDARDS.md).
This page is the short version.

## What you can contribute

All of these help, and none needs permission first:

- **A bug report** with the version, a minimal reproduction, and the expected and actual output. For a
  port, say what PHP does.
- **A failing test** that shows a bug, even without a fix.
- **A parity case** (ports): a PHP call whose output the port doesn't match yet.
- **Docs:** a clearer sentence, a missing example, a typo.
- **A fix or a feature.** For a larger change, open an issue first so the design is agreed before you
  write the code.
- **A question or an idea:** open an issue.

Small pull requests are fine. So is a pull request that only adds a test.

Security problems are the exception: don't open an issue, report them privately (see `SECURITY.md`).

## AI-assisted contributions

Pull requests written with AI coding agents are welcome, on the same bar as any other pull request (below).
You don't need to hide how the code was written, and you can leave AI attribution in your commit messages.

## Make the change

1. Fork the repository and create a branch.
2. Make one change per pull request. A behaviour change includes a test; a docs change says how you
   checked it; a failing regression test is welcome on its own (say which test fails).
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
   `scripts/kit ci --list` lists the steps, and `scripts/kit ci <step>` runs one.
4. Commit with a [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) message, for
   example `fix: keep trailing zeros in number_format` or `feat(config): add a length option`. Mark a
   breaking change with `!` (`feat!: …`) and explain it in the pull request.

Use your own Git identity. We don't require a CLA; by contributing you agree to license your work under
the repository's MIT licence.

## Open the pull request

- Title in Conventional Commits form.
- Say what you changed and why, and what you checked and what happened: the commands you ran, what you
  read, anything you're unsure about.
- `scripts/kit ci` must pass before merge. It doesn't have to pass when you open the pull request: a
  failing test that shows a bug is a fine way to start.
- For a breaking change, add a `CHANGELOG.md` entry under "Unreleased" starting with **Breaking:**.

If your first CI run is waiting for approval, a maintainer will review it; you don't need to resubmit.
GitHub asks for that on first-time contributors' pull requests. Pull requests from forks run with
read-only permissions and no secrets.

A maintainer reviews every pull request, and we aim to respond within a week. When we merge, we may tidy
commit messages, for example removing AI attribution; your authorship and any human co-authors stay.

## Code of conduct

Everyone taking part follows the [code of conduct](https://github.com/bowerbird-si/package-kit/blob/main/CODE_OF_CONDUCT.md).
