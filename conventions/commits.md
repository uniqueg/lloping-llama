---
id: K-COMMIT
title: Commit messages and PR titles
applies_to:
  artefacts: [commit, pull-request]
---

# Commit messages and PR titles

- [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):
  `<type>[(scope)]: <description>`, e.g. `fix: secure permissions API`; `!` after the type or
  scope marks a breaking change.
- Subject strictly 50 characters or less (count them), imperative mood, no trailing period.
- Details in the body, wrapped at 72 characters.
- Mark AI assistance where the project requires it (e.g. a trailer).
- PR titles follow the same format and limit.

Check: each commit subject and the PR title parse as Conventional Commits, are at most 50
characters, imperative and without a final period; body lines are at most 72 characters (URLs
excepted); breaking changes carry `!`.

Source: moved from `rules/global.md` (coding workflow, steps 5 and 7), 2026-12.
