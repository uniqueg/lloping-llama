---
id: K-GHA
title: GitHub Actions workflows
applies_to:
  paths: [".github/workflows/*.yml", ".github/workflows/*.yaml"]
policy_items: [ci.gate]
---

# GitHub Actions workflows

Names are short, expressive and the same in every repository. Required status checks match job
names, so a renamed or re-parameterised job leaves a stale required check that blocks every PR;
the gate job avoids that. Where the org's repository policy holds the gate's exact name (policy
item `ci.gate`), that value wins over the example below.

- **Files and workflow names** (`.yml`, `name:` in Title case):
  - `ci.yml` / `CI`: everything that must pass on PRs and pushes to `dev`. No `paths:` filters
    (skip jobs with `if:` instead), so its gate always reports.
  - `release.yml` / `Release`: releases from version tags.
  - `scan.yml` / `Scan`: scheduled scans of released images.
  - Others: `<noun>.yml` / `<Noun>` for one purpose (e.g. `release-chart.yml` /
    `Release chart`). Before adding a workflow, check whether its jobs belong in `ci.yml`.
- **Job IDs:** kebab-case, one or two words, verb or noun: `lint`, `test`, `test-lowest`,
  `integration`, `docs`, `chart`, `chart-install`, `smoke`, `readiness`, `push`, `scan`,
  `publish`, `prepare`, `build`, `pypi`.
- **Job names** (`name:`): Sentence case, two or three words, no versions or tool names unless
  the job is a matrix entry: `Lint`, `Test`, `Docs`, `Chart`, `Smoke test`, `Release readiness`,
  `Push image`, `Scan image`, `Publish image`. Matrix jobs append the varying values in
  parentheses: `Test (Python 3.13, MongoDB 7.0)`. Names are unique across all workflows of a
  repository (e.g. release jobs say `Release image`, not `Publish image`).
- **One gate job per workflow with required checks:** `passed` / `CI passed` in `ci.yml`, with
  `needs:` on every other job and `if: always()`; it fails if any needed job failed or was
  cancelled, and allows only intended skips (e.g. image pushes on PRs). The repository's ruleset
  requires only the gates (source: GitHub Actions), plus external checks that report on every
  PR. Matrix changes, new jobs and renames then never touch the ruleset.
- **Renaming the gate or adding a required check** needs the maintainer to change the ruleset:
  open the PR, let the new check report once, ask the maintainer to switch the ruleset, then
  merge and update open PR branches.

Check: file, workflow, job ID and job names follow the schemes; `ci.yml` has no `paths:` filter;
every job of a workflow with required checks is in its gate's `needs:`; a renamed gate or new
required check comes with the ruleset hand-over.

Source: moved from the contract reviewer's "GitHub Actions conventions" and `rules/global.md`
("GitHub Actions"), 2026-12.
