# Conventions

Conventions are rules about the **form of an artefact** that lands in a repository or on GitHub:
workflow and job names, release notes, changelogs, commit messages and PR bodies, API and config
style, docs wording. They live in a **conventions library**, not in the global rules: every
session loads the rules, while a convention is only needed when a change touches what it covers.
The contract reviewer checks a branch against the entries that apply, and authors read them
before they write such an artefact.

The library's format, precedence and how to add an entry are in
[`conventions/README.md`](https://github.com/uniqueg/lloping-llama/blob/main/conventions/README.md).

## Layers

```text
Layer       Where                                    Wins over
----------  ---------------------------------------  ---------------------
repository  the repo's CONTRIBUTING.md, AGENTS.md,   org, person, kit
            CLAUDE.md, docs/contributing/
org         overlay: orgs/<org>/conventions/         person, kit
person      overlay: me/conventions/                 kit
kit         conventions/ of this plugin              -
```

An entry replaces a less specific one by naming its ID in `overrides:`. Org and person entries
live in your [overlay](overlay.md); the kit holds only generic ones.

## Kit entries

```text
ID           File               Applies to
-----------  -----------------  ----------------------------------------------------------
K-API        api-style.md       OpenAPI, JSON Schema, Protobuf and GraphQL files
K-BULK       bulk-changes.md    scripts in scripts/ folders; artefact bulk-change
K-CHANGELOG  changelog.md       CHANGELOG.md and similar; artefact changelog
K-CITATION   citation.md        CITATION.cff, .zenodo.json, README.md
K-CLAIMS     repo-claims.md     Markdown and docs; artefacts changelog, issue,
                                pull-request, release-notes
K-COMMIT     commits.md         artefacts commit, pull-request (title)
K-GHA        gha-workflows.md   .github/workflows/
K-HELM       helm.md            Chart.yaml, values files, charts/
K-PRBODY     pull-requests.md   artefact pull-request (body)
K-PY         python.md          Python files, pyproject.toml, requirements files
K-RELNOTES   release-notes.md   docs/releases/; artefact release-notes
K-RUNBOOK    runbooks.md        runbooks/ folders, *runbook*.md; artefacts runbook,
                                command-block
K-TS         typescript.md      TypeScript files, tsconfig, ESLint config
```

## conventions-for

`conventions-for` (in `bin/`, on the Bash tool's `PATH` while the plugin is enabled; Python 3.10+,
standard library only) prints the entries that apply:

```sh
# a branch: entries for the changed paths, plus commit and PR artefacts
conventions-for ~/src/example-repo origin/main --artefact commit --artefact pull-request
# files or an artefact you are about to write
conventions-for --path .github/workflows/ci.yml --path src/app.py
conventions-for --artefact release-notes
```

```text
# kit: /path/to/lloping-llama/conventions
# overlay: /path/to/agent-overlay
# person: /path/to/agent-overlay/me/conventions
# org: example-org (/path/to/agent-overlay/orgs/example-org/conventions)
# changed paths: 3 since origin/main in /home/you/src/example-repo (commits, uncommitted and untracked)
# fields: id, layer, file, matched by; most specific layer first
-           repo  /home/you/src/example-repo/CONTRIBUTING.md                  repository guide
EXAMPLE-CI  org   /path/to/agent-overlay/orgs/example-org/conventions/ci.md  path .github/workflows/ci.yml
K-COMMIT    kit   /path/to/lloping-llama/conventions/commits.md              artefact commit, pull-request
```

(The fields are separated by tabs.) Changed paths are those of `git diff <base>...HEAD` plus
uncommitted (deleted ones included) and untracked files, so path-based entries show up before
the first commit; a path inside the checkout counts as its root. A repository guide the branch
changes or deletes is marked: the branch is judged by the guide's version at the base; one it
adds is marked as not binding for it. It finds:

- the **overlay** from `--overlay`, else `LLOPING_LLAMA_OVERLAY`, else the overlay that an `@`
  import of your user memory file (`$CLAUDE_CONFIG_DIR/CLAUDE.md` or `~/.claude/CLAUDE.md`) lies
  in (a folder with `profiles.yaml` and `me/`: the imported file's folder or one of the two
  above it). A configured overlay that doesn't exist is an error; without any overlay it reads
  only the kit and the repository and says so;
- the **org** from `--org`, else the owner in the repository's `origin` URL (for nested GitLab
  groups, the top-level group); its folder `orgs/<org>/` matches in any case. An org that still
  has the old single `conventions.md` gets a header line saying it isn't read.

Exit status: 0; 1 if an entry is invalid (listed on stderr as `INVALID <file>: <reason>`; the
valid entries are still printed) or the repository, base or overlay can't be read; 2 for usage
errors, including an artefact kind that no entry declares.

## Who uses it

- The [contract reviewer](reviewers.md#contract-reviewer) runs it on every review and reads only
  the listed files; each finding cites a convention ID or the repository guide.
- Which lanes run it: see [Reviewers](reviewers.md#how-to-combine-them).
- Authors run it before they write code (`--path`), release notes, commit messages or PR bodies
  (see [Releases](releases.md)), so the reviewer confirms rather than corrects.
- A new rule about the form of an artefact becomes a library entry (a PR to the layer that owns
  it), not a line in the global rules.
