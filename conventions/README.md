# Conventions library

Conventions are rules about the **form of an artefact** that lands in a repository or on GitHub:
file and job names, the formats of release notes, changelogs, commit messages and PR bodies, API
and config style, docs wording. Process (when to review, who merges), hard rules and how agents
talk to you stay in the rules. Repository state (settings, rulesets, environments) is repository
policy (see the Repo policy engine docs); where a convention has a value in repository state, the
entry names the policy item that holds it (`policy_items`), so the value is written once.

## Layers and precedence

```text
Layer       Folder                                   IDs (by custom)
----------  ---------------------------------------  ---------------
repository  the repo's CONTRIBUTING.md, AGENTS.md,   none
            CLAUDE.md, docs/contributing/
org         <overlay>/orgs/<org>/conventions/        <ORG>-…
person      <overlay>/me/conventions/                ME-…
kit         this folder                              K-…
```

The more specific layer wins: repository over org over person over kit. A more specific entry
replaces a less specific one by naming its ID in `overrides:`. When entries of two layers
override the same ID, the more specific one wins and replaces the other too; two entries of one
layer overriding the same ID are an error. An overriding entry without its own `applies_to`
inherits that of the most specific entry it replaces. A silent contradiction between layers is
itself a finding of the contract reviewer.

## Selecting entries: `conventions-for`

```sh
conventions-for <repo> [<base>] [--path <path>]... [--artefact <kind>]... [--org <org>] [--overlay <dir>]
conventions-for [--path <path>]... [--artefact <kind>]...
```

It lists the entries whose `applies_to` match the paths changed in `git diff <base>...HEAD`, the
uncommitted (staged, modified or deleted) and untracked files, the paths named with `--path` (files
about to be written) or a named artefact, across the layers, most specific first, one tab-separated
line each: ID, layer, file, what matched. Comment lines (`#`) say where each layer was read from.
The overlay is `--overlay`, else `$LLOPING_LLAMA_OVERLAY`, else the overlay that an `@` import of
your user memory file (`$CLAUDE_CONFIG_DIR/CLAUDE.md` or `~/.claude/CLAUDE.md`) lies in; the org is
`--org`, else the owner in the repository's `origin` URL (the org folder matches in any case). The
repository's own guides are listed, and marked when the branch changes, deletes or adds them: a
changed or deleted guide binds the branch in its version at the base, an added one doesn't. Exit
status: 0; 1 if an entry is invalid (reported on stderr as `INVALID <file>: <reason>`; the valid
entries are still listed) or the repository, base or overlay can't be read; 2 for usage errors,
including an artefact kind no entry declares.

Who calls it:

- the `contract-reviewer`, with `--artefact commit --artefact pull-request`, and reads only the
  listed files;
- authors, before writing an artefact a convention covers, e.g.
  `conventions-for --artefact release-notes` or `conventions-for --path .github/workflows/ci.yml`.

Artefact kinds of the kit: `commit` (commit messages), `pull-request` (PR title and body),
`release-notes`, `changelog`, `issue` (issue texts), `runbook`, `command-block` (commands for a
person to run), `bulk-change` (scripts that report, then apply). Overlay entries may add kinds.

## Format

One Markdown file per topic, with YAML front matter for selection and prose for people:

```markdown
---
id: K-RELNOTES
title: Release notes
applies_to:
  paths: ["docs/releases/*.md"]
  artefacts: [release-notes]
policy_items: []
overrides: []
---

The convention, written for people … (no `#` heading: the front matter's `title` is the title)

Check: what a reviewer checks.

Source: where the convention comes from, and when it moved here.
```

```text
Key           Required  Value
------------  --------  ----------------------------------------------------------------------
id            yes       upper-case words joined by hyphens, unique across all layers
title         yes       a short name
applies_to    yes [1]   paths: globs of repository paths; artefacts: artefact kinds
policy_items  no        IDs of repository policy items that hold this convention's values
overrides     no        IDs of less specific entries this one replaces
```

[1] An entry with `overrides` may leave `applies_to` out to inherit it.

Globs are relative to the repository root. `*` and `?` don't cross `/`; `**` does, and `**/` also
matches no folder. A glob without `/` matches the file name in any folder (`*.py`).

The front matter uses a subset of YAML, so that the script needs nothing beyond Python's standard
library: `key: value` lines, values as plain or quoted strings or one-line flow lists
(`[a, "b c"]`), and one level of indented keys under a key without a value. No block lists
(`- a`), no numbers or booleans. Every `*.md` file in a conventions folder is an entry, except
`README.md`.

## Adding or changing a convention

- A new rule about the form of an artefact becomes an entry here, or in the overlay layer that
  owns it, never a new line in the global rules.
- Pick the most general layer that is still true: generic conventions go to the kit (no names of
  people, organizations or hosts), an org's to `orgs/<org>/conventions/`, yours to
  `me/conventions/`.
- Keep `applies_to` narrow, so the reviewer reads only what a change needs.
- End the prose with a `Check:` line (what the reviewer verifies) and a `Source:` line.
- Run `conventions-for` on a branch that touches the entry's paths and check that it is listed.
