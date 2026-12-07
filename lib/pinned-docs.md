# Pinned-docs check

Finds places in the org's docs repositories that pin the product (a release, an image tag, a chart
version) at a version older than the release, and checks that each repository with such a place
has a docs issue or PR. `pinned-docs procedure` prints this file.

Run each command below on its own: no `export ...;`, `cd` or other command before it, no pipes,
no `&&`, all paths written out in full. All of them only read, except the clones into the
scratch directory.

1. **Inputs.** The version: the release version (pre-release review), or the version the PR sets
   (contract reviewer; for a PR that only changes an upgrade path or deployment settings, the
   current version). The product names: the repository name and its image and chart names. The
   org: the owner of the repository's `origin` remote (read `.git/config`).
2. **Docs repositories:** `pinned-docs repos <org> --for <repository name> --release <version>`.
   It prints one `REPO <owner>/<repo> <search call>` line per repository in the overlay's
   `orgs/<org>/docs-repos.txt` and a `SCRATCH <path>` line. If it prints only
   `NOT CHECKED <reason>`, stop and report one low finding, "docs elsewhere not checked:
   <reason>"; never report the check as passed. A `NOT CHECKED <owner>/<repo> <reason>` line is
   one low finding for that repository (its name holds a word that a `gh api` deny rule
   matches, so the search would be denied); check the others.
3. **Clones**, one per `REPO` line:
   `git clone git@github.com:<owner>/<repo>.git <scratch>/<owner>/<repo> --depth 1 -q`.
4. **Docs issues and PRs:** run the search call from each `REPO` line exactly as printed
   (`gh api "search/issues?q=repo:<owner>/<repo>+is:open+<name>+<version>" --jq ".items[].html_url"`;
   it finds open issues and PRs). One counts only if it names the release version (or says it
   updates the docs for it).
5. **Scan:** `pinned-docs scan --release <version> --name <name> [--name <name> ...]
   [--tracked <owner>/<repo>=<url> ...] <owner>/<repo>=<scratch>/<owner>/<repo> ...`.
6. **Confirm.** Exit status 1 means a line says `BLOCKING`; it is advisory. Open each `BLOCKING`
   line's file and confirm that it pins this product's version (not a version constraint, a
   history note or another tool's version) before reporting it, with the location
   `<owner>/<repo>:<path>:<line>` and the pinned version; the fix is a docs issue or PR in that
   repository that names the release. For an upgrade-path or settings change, also report
   `CURRENT` places whose surroundings show the changed settings. Mention `TRACKED` places with
   their URL.
7. **Clean up:** `rm -rf -- <scratch>`, with the full path from step 2.
