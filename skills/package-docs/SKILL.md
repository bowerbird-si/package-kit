---
name: package-docs
description: Write the user documentation of a bowerbird-si package in docs/, in the format the docs site at oss.bowerbird.si publishes. Use when adding or changing a docs page, the docs index, the package home page (docs/home.toml), or when docs checks fail.
---

# Package docs

The docs site (`https://oss.bowerbird.si`, repository `bowerbird-si/docs`) publishes each package's
`docs/` folder at a pinned commit. The docs live in the package; the site never edits them.

## The format

- `docs/index.md` is the overview and the entry point. It links every page, in reading order: that
  order is the site's navigation. A page that isn't linked from the index isn't published (unless the
  docs site lists it in `extra_pages`).
- One `# Title` per page, first line. Plain Markdown, relative links (`[Strings](strings.md)`,
  `[the limit section](strings.md#limit)`).
- Files and folders whose names start with `_` or `.` are drafts and never published.
- Code examples are literal: `{{ … }}` and `{% … %}` stay as written.
- No email addresses, `mailto:` links or personal names. Credit projects, not people, except in
  third-party notices.
- Laravel packages say "Community package, not affiliated with Laravel." on the index page.
- `docs/home.toml` (optional) is the package's home page on the site: tagline, lead, install, features
  and examples. Every claim and example must be true in the package's README.

## What goes where

| Where | What |
| --- | --- |
| README | The front page: what it does, quick start, evidence (the `readme` skill) |
| `docs/` | Guides and reference for users: getting started, each feature, configuration, migrating from PHP, FAQ |
| `design/` | Specs, decisions, threat models, plans: for maintainers, not published |
| rustdoc / Go doc | The API, with the PHP equivalent and an example on every public item |

A good port's docs include "Migrating from PHP": each PHP call and its equivalent.

## Check

```sh
scripts/kit oss-check      # runs the docs site's validator over docs/
```

It checks that the index links every page, each page has one title and relative links resolve. It uses
the docs site's own validator at the commit the kit pins, so a page that passes here publishes there.

## Publishing

A package appears on the site once it is approved for publication and its repository is public: a
maintainer adds it to the docs site's `packages.toml` with a pinned commit. After a docs change, the
site picks it up when that pin moves.
