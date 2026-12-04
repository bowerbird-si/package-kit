# bowerbird-si/package-kit: the package kit

The package kit for the `bowerbird-si` open-source packages (see [README.md](README.md)). The repository is
public. It serves package repositories only: those with a `kit.toml`, and the docs site. It never sets
defaults for other repositories in the organisation, so nothing here may rely on GitHub's
organisation-wide community files.

## Rules

- Everything here is public and must be followable by outside contributors. Nothing about private
  projects, internal tools, issue trackers or people.
- **No personal names and no email addresses** in any file or commit message. Copyright holder and
  commit author are "Bowerbird SI". Tests of the name check use a made-up name.
- MIT licence for everything.
- Changes to `STANDARDS.md` and `skills/` change what every package does at its next kit upgrade. Keep
  them generic, short and consistent with each other; record notable changes in `CHANGELOG.md`.
- Nothing in this repository may start CI in other repositories: no fleet bots, no automated pull
  requests across repositories, no automerge. The only scheduled workflow is the central daily run.
- Workflows pin actions by full commit SHA with a version comment and set `permissions` explicitly.
- A change to an action pin in `templates/` or in a reusable workflow packages call
  (`.github/workflows/package.yml`) gets a `CHANGELOG.md` line naming the new pin: organisations that
  allowlist actions by commit must add it before packages upgrade, or the workflow using it fails at startup.
- Work on a branch and open a pull request. Commit messages follow Conventional Commits.
- No AI attribution in maintainers' commits or pull requests: no `Co-Authored-By:` trailer naming an AI tool
  and no "Generated with …" line (`.claude/settings.json` turns Claude Code's off). Outside contributions are
  welcome however they were written.
