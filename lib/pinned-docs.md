# Pinned-docs check

Finds places in the org's docs repositories that pin the product (a release, an image tag, a chart
version) at a version older than the release, and checks that each repository with such a place
has a docs issue or PR. `pinned-docs procedure` prints this file.

Run each command below on its own: no `export ...;`, `cd` or other command before it, no pipes,
no `&&`, all paths written out in full. All of them only read, except the clones into the
scratch directory, which check out no files: `pinned-docs scan` reads them from git's objects.

1. **Inputs.** The version: the release version (pre-release review: from its context; if the
   context names none, stop and report one low finding, "docs elsewhere not checked: no release
   version"), or the version the PR sets (contract reviewer, or the author in the light
   lane; for a PR that only changes an upgrade path or deployment settings, the current version).
   The product names: the repository name and its image and chart names. The org: the owner of the
   repository's `origin` remote (read `.git/config`).
2. **Docs repositories:** `pinned-docs repos <org> --for <repository name> --release <version>`.
   It reads the overlay's `orgs/<org>/docs-repos.txt` and puts the clones under a fresh scratch
   directory below `AGENT_CLONES`, the agent clone root that the sweeper uses (see
   `docs/sweeper.md`). Per repository it prints a `REPO <owner>/<repo> <clone dir>` line, a
   `RUN <owner>/<repo> <clone command>` line and a `SEARCH <owner>/<repo> <command>` line; last,
   a `SCRATCH <path>` line.
   - If it exits with 1, stop and report one low finding, "docs elsewhere not checked:
     <reason>", with the reason of its last `NOT CHECKED` line; never report the check as passed.
   - Every other `NOT CHECKED` line is one low finding for that line or repository (not an
     `<owner>/<repo>`, or a name that a permission rule would block); check the others.
3. **Clones:** run each `RUN` line exactly as printed: a shallow clone without checkout.
4. **Docs issues and PRs:** run each `SEARCH` line exactly as printed (one `gh api search/issues`
   call per repository); it lists the open issues and PRs that mention the product and the
   version. One counts only if it names the release version (or says it updates the docs for it).
5. **Scan:** `pinned-docs scan --release <version> --name <name> [--name <name> ...]
   [--tracked <owner>/<repo>=<url> ...] <owner>/<repo>=<clone dir> ...`.
6. **Confirm.** Exit status 1 means a line says `BLOCKING`; it is advisory. Open each `BLOCKING`
   line's file and confirm that it pins this product's version (not a version constraint, a
   history note or another tool's version) before reporting it, with the location
   `<owner>/<repo>:<path>:<line>` and the pinned version; the fix is a docs issue or PR in that
   repository that names the release. For an upgrade-path or settings change, also report
   `CURRENT` places whose surroundings show the changed settings. Mention `TRACKED` places with
   their URL, and `NOT CHECKED` files as one low finding per repository. This confirmation is the
   verification: the pre-release review passes these findings on without a second verifier.
7. **Clean up:** `rm -rf -- <scratch>`, with the full path of the `SCRATCH` line. If it fails,
   report the path and the error; never retry it outside the sandbox or with other rights.
