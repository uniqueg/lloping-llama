---
id: K-RELNOTES
title: Release notes
applies_to:
  paths: ["docs/releases/*.md"]
  artefacts: [release-notes]
---

# Release notes

Draft GitHub release notes in exactly this format, the same for every repository; never change it
without asking the user:

1. An intro paragraph saying what the release brings, with a link to the migration guide if there
   is one.
2. Grouped sections, empty ones left out, in this order: `## Breaking changes`, `## Features`,
   `## Security`, `## Fixes`, `## Documentation`, `## Maintenance`. Each bullet ends with its issue
   and PR numbers.
3. `## Commits`: GitHub's generated notes, copied verbatim (including "New Contributors"), without
   their `## What's Changed` header, because they credit the authors.
4. Last line: GitHub's generated `**Full Changelog**: …` line; don't add one of your own.

Check: headings in this order, empty ones left out, no others; each grouped bullet ends with issue
and PR numbers; the commits section is GitHub's text without its header; exactly one
`**Full Changelog**` line, GitHub's, at the end.

Source: moved from `rules/global.md` ("Release notes") and `docs/releases.md`, 2026-12.
