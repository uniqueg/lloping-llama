# Releases

The release procedures of the global rules (`rules/global.md`, "Releases"). The
rules keep the principles (when to release, what goes into a release, how dependent repositories
stay compatible) and point here for the steps. Read this page before you propose a version, hand
over tag commands, run a release dry run or push a test tag, or suggest any manual step in a
running or failed release, and after a release is published.

## Release notes

The format of GitHub release notes is the convention `K-RELNOTES`, in the kit's conventions
library ([`conventions/release-notes.md`](https://github.com/uniqueg/lloping-llama/blob/main/conventions/release-notes.md);
see [Conventions](conventions.md)). Before you draft notes, run
`conventions-for <repo> --artefact release-notes`, which also lists your org's and the
repository's own entries; check the notes against them yourself (light lane).

## Before you propose a version

Tags and published releases can't be fixed afterwards (immutable releases, tag rulesets, package
registries).

- List the repository's existing tags and release docs: an old tag in another scheme (e.g. `v0.2`
  against `0.2.0`) or a documented version floor can rule a version out.
- Check that every environment a release workflow names still exists and is protected: GitHub
  creates a missing environment on the first run, unprotected and without its secrets.
- If immutable releases are on, the release workflow and the release environment must exist before
  the first tag. Never replace them with a script that publishes the release directly. The repo
  policy engine checks this as `release.readiness` (see
  [Built-in items](policy.md#built-in-items)).

## Citation metadata

Citation metadata needs two PRs per release:

- Before the tag, a release-prep PR sets the version and date in `CITATION.cff` (feather lane).
- After the release is published, a follow-up PR adds or updates the README's DOI badge and
  Citation section.

Their format (concept DOI, what the Citation section says before the first DOI) is the convention
`K-CITATION`
([`conventions/citation.md`](https://github.com/uniqueg/lloping-llama/blob/main/conventions/citation.md)).

## Plugin version

A release of a Claude Code plugin (this kit, for example) bumps `version` in
`.claude-plugin/plugin.json` before the tag, in the release-prep PR, and the tag is `v<version>`.
Nothing in CI catches a missing bump, and without it nobody who installed the plugin from GitHub gets
the release: `claude plugin update` compares versions only. Check it at the release commit:

```sh
git show <sha>:.claude-plugin/plugin.json | jq -r .version
```

## Before you hand over tag commands

Hand over tag commands only after the pre-tag checks:

- For a service or library, the `pre-release-review` skill has run and its findings are dealt
  with.
- Every open issue of the repository is done or explicitly deferred.
- Pending doc fixes are folded in.
- Any check left to the user is a numbered step before the commands, saying plainly that it must be
  done before pushing the tag.
- Check the open code scanning alerts for the release commit yourself (as a standalone command
  with the sandbox off, see the rules), and state which of them would fail the release's image scan
  (e.g. only fixable critical and high findings) and which would not; fix the blocking ones before
  handing over the commands.

## Dry runs

- Before handing over the tag commands for a repository's first release, or after changes to its
  release workflow, dry-run the release: run the release scripts locally against the release
  commit, and test the workflow end to end in a fork on a test tag. After changes to the workflow of
  a repository that has released before, the fork run is needed only where the scripts can't cover
  them.
- Record the fork run of a first release: its link goes into the organization's policy spec as a
  confirmation of `release.dry-run` (see [Built-in items](policy.md#built-in-items)), or, without a
  spec, into the instruction set of `align-repo`. Until then "first-release dry run" is an open
  item, and no tag commands are handed over.
- Fork dry runs: set the fork's `DOCKERHUB_ORG` (or the equivalent namespace variable) before
  pushing the test tag, because the workflows fall back to the real namespace, and check the target
  in the job logs.

## Running or failed releases

Never suggest a manual step in a running or failed release (e.g. creating or publishing a release
by hand, re-tagging) until you have checked the repository settings that make steps irreversible
and traced every remaining step of the workflow. Prefer reversible options (drafts, re-runs) or a
new version, and say plainly what you haven't verified.
