---
id: K-PRBODY
title: Pull request bodies
applies_to:
  artefacts: [pull-request]
---

A PR body holds the sections that apply:

1. A summary of what changed and why.
2. `Closes #<n>` for each issue it closes (at least one, except in repositories with
   `workflow: light` in the profiles file).
3. **Verification:** the commands run and their results, on the branch head (or say what changed
   since), and finally the CI result.
4. **Declined review findings:** each finding not fixed, with the reason.
5. **Open questions:** only questions for the owner's decision; while there are any, the PR stays
   a draft.
6. **Unrelated fixes:** fixes outside the task, each in its own commit.
7. The lane, if not the full review: "light lane" or "feather lane", and why; "light workflow" in
   repositories with that setting.
8. **Merge gate:** what a ready PR still waits for (another PR, a person, a release).

Check: every claim matches the diff and the commits; the closed issues exist and are about this
change; verification results could have come from the stated commands.

Source: moved from `rules/global.md` (coding workflow, steps 6 to 9), 2026-12.
