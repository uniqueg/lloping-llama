# Reviewers

The plugin ships three reviewer agents. Each one reads a branch's diff from a different angle, so
that together they catch what a single reviewer misses. They only read, apart from scratch clones
of docs repositories (below): they never edit, commit, push or post.

## The three reviewers

```text
Agent                 Model    Asks                                     Input
--------------------  -------  ---------------------------------------  ---------------------------
adversarial-reviewer  inherit  How does this change break or get        repository path, base ref,
                               abused?                                  PR number or draft PR body
quality-reviewer      sonnet   Is this change easy to maintain, tested  repository path, base ref
                               and documented?
contract-reviewer     inherit  Does this change keep the promises the   repository path, base ref,
                               repository already makes?                PR number or draft PR body,
                                                                        decision records (optional)
```

All three have the tools `Read`, `Grep`, `Glob` and `Bash` (for `git diff` and for running checks
read-only), review only `git diff <base>...HEAD`, verify each finding before they report it and
report at most 10 findings with a severity (high, medium, low).

### adversarial-reviewer

Tries to break the change: wrong results, failure modes, concurrency, security, resource
exhaustion, secrets in build artefacts, behaviour that disagrees with specs or docs, breaking
changes, tests that can't fail. A deliberate choice with a clear, serious security cost is always
high unless the PR body cites the user's decision on that risk (decision id or link); the finding
names a mitigating alternative. Each finding comes with a concrete failure scenario and how it was
verified (code path, test run, script). Ignores style.

### quality-reviewer

Reviews maintainability, similar to automated PR reviewers: duplication, dead code, missing or
weak tests, consistency with the surrounding code, missing docs, needless complexity, commit
hygiene. Runs on a smaller model, because it needs less depth than the other two.

### contract-reviewer

Checks the change against what the repository and its ecosystem already promise. Each finding names
both sides: the existing contract (with its source: a convention ID such as `K-GHA`, or a
repository guide) and the changed line that breaks it.

```text
Area                   Checks
---------------------  ----------------------------------------------------------------------
Conventions            the entries of the conventions library that `conventions-for` lists for
                       the changed paths and for commits and the PR body, across the kit,
                       org, person and repository layers (see Conventions), e.g. API and
                       spec style (K-API), GitHub Actions names and gate jobs (K-GHA),
                       Conventional Commits (K-COMMIT), Helm values keys (K-HELM); for tools
                       without an entry, their own documented conventions
Breaking changes       removed or renamed fields, endpoints, config keys, flags, variables;
                       changed types, defaults, status codes; stricter validation; each one
                       called out as breaking (commit type `!`, upgrade notes)
Docs coverage          every change of behaviour, configuration, API, CLI, UI, deployment or
                       upgrade path has matching docs in the same branch
Pinned docs elsewhere  when the diff changes a version, an upgrade path or deployment
                       settings: places in the org's docs repositories that pin the product
                       and have no docs issue or PR (see below)
PR-body claims         title and body match the diff: what changed, how it was verified (and
                       on which commit), Closes #<n>, findings declined earlier, scope
Cited decisions        each decision ID cited in the PR body or an added line covers the claim
                       by its literal wording and newest amendment; no newer decision waives
                       the merge gate the body names (see Cited decisions)
```

Give it the PR number (it reads the body with `gh pr view`, read-only) or, before the PR exists,
the path of the draft PR body. Without either it skips the PR-body checks.

It reads only the convention files that
[`conventions-for <repo> <base> --artefact commit --artefact pull-request`](conventions.md#conventions-for)
lists, so its context stays small however large the library grows. If the command fails or reports
invalid entries, that is a low finding, and it reviews against the entries that were listed.

#### Cited decisions

A decision is easily cited from memory for more than it says. The contract reviewer therefore reads
each decision ID that the PR body or an added line (e.g. a policy exception, an audit file) cites in
the decision records of the repository's project: at the path you give it (the most reliable way),
else where the policy spec's `decisions` key, the repository, `projects/` of your
[overlay](overlay.md) or the instructions its session loads (your memory file) keep them.

```text
Result                                                                  Finding
----------------------------------------------------------------------  -------------------------
the decision doesn't cover the claim (its fullest wording and newest    medium
amendment count) or is superseded; its ID is missing from the records;
the branch changes the decision to fit its claim
a newer decision waives or changes the merge gate that the body names   medium
not checked: no records, an unknown series, an ID above the newest      one low finding for all
record, a decision that the branch adds, a source it can't open
```

The records may be private while the PR is public, so findings give the ID and what is wrong with
the claim, never what the record says. They end with the date of the records' last commit: a stale
local copy can miss a newer decision.

## Docs elsewhere that pin a release

Docs in the same repository are covered by the docs-coverage check. Docs in other repositories,
for example operator tutorials in a central docs repository that name a release, an image tag or a
chart version, fall behind silently. Two checks catch them:

- The `pre-release-review` workflow has a `pinned-docs` reviewer. Each place that pins the product
  at a version older than the release is a **high, release-blocking** finding until the repository
  that holds it has a docs issue or PR that names the release.
- The contract reviewer does the same for PRs that change the product's version, an upgrade path
  or deployment settings, and reports such places as medium findings. In the light lane, which
  runs no reviewer, the author runs the procedure.

Both follow one procedure, which `pinned-docs procedure` prints (source: `lib/pinned-docs.md`), with
commands that only read, apart from shallow clones into a scratch directory:

1. `pinned-docs repos <org> --for <repository> --release <version>` reads the docs repositories
   from your overlay's `orgs/<org>/docs-repos.txt` (one `<owner>/<repo>` per line, `#` starts a
   comment; found via `LLOPING_LLAMA_OVERLAY`) and prints, per repository, the exact commands to
   run: a shallow clone without checkout
   (`git clone git@github.com:<owner>/<repo>.git <dir> --depth 1 -q --no-checkout`) into a fresh
   scratch directory below `AGENT_CLONES` (the agent clone root, see
   [Agent sweeper](sweeper.md)), and one
   `gh api "search/issues?q=repo:<owner>/<repo>+is:open+<name>+<version>"` call for its open
   docs issues and PRs. Without the file, `AGENT_CLONES` or any usable repository, the check
   reports "not checked" as a low finding; it never passes silently. A line that isn't
   `<owner>/<repo>`, or a name that a `gh api` deny rule or a `git` ask or deny rule of
   `templates/settings.example.json` would match (`merge`, `hooks`, `secrets`, `..`, `-nc` ...),
   gets a "not checked" line instead of commands.
2. The reviewer runs the printed commands; a docs issue or PR counts if it names the release.
3. `pinned-docs scan` reads HEAD's files from each clone's git objects (`git ls-tree`,
   `git cat-file --batch`; locally, without fetching) and prints one line per pinned place:

    ```text
    BLOCKING  example-org/docs  deploy/example-service.md:5  0.6.1  helm install ... --version 0.6.1
    TRACKED   example-org/docs  deploy/values.yaml:3         0.6.1  tracked by <url> (...): tag: "0.6.1"
    CURRENT   example-org/docs  quickstart.md:12             0.7.0  docker pull ...:v0.7.0
    ```

    A pin is a key or variable named after the product (`EXAMPLE_SERVICE_VERSION=`,
    `example_service_tag:`), the nearest version after a product name on the same line with only
    connector words such as `--version` or `release` between them, or a `tag:`, `version:`,
    `appVersion:`, `targetRevision:` or `ref:` key next to a mention in the same block (Helm
    values, in either order). Constraints (`>=`, `^`, `~`), versions after "since", "added in" or
    "requires", Markdown headings, history folders (`blog`, `news`, `releases`, `release-notes`,
    `changelog`) and changelog files don't count; `.env` files, symbolic links and submodules are
    never read, and a file that can't be read is listed as "not checked". Versions compare by
    SemVer precedence; a shorter pin covers its prefix (`0.7` is current for `0.7.3`). Exit
    status 1 means a line is blocking: that is advisory, the reviewer confirms each `BLOCKING`
    line in its file before it reports it.
4. The scratch directory (`pinned-<hex>` below `AGENT_CLONES`), which holds only git's objects,
   is removed by its full path; a failed removal is reported, never retried with other rights.

The workflow takes the release version from its `context` argument; without one, the check
reports one low "not checked" finding. Its findings skip the workflow's adversarial verifier:
the reviewer has confirmed each place at its file and line, and the clones are gone by then.

### Permissions

`templates/settings.example.json` allows the issue search, and none of its ask or deny rules
match the printed commands. To run the check without prompts, also allow the clone and the
plugin command, with `<clones>` replaced by the absolute path in `AGENT_CLONES`:

```json
"Bash(git clone git@github.com:* <clones>/pinned-* --depth 1 -q --no-checkout)",
"Bash(gh api \"search/issues?q=*\" --jq \".items[].html_url\")",
"Bash(pinned-docs *)"
```

Leave the removal of the scratch directory (`rm -rf -- <clones>/pinned-<hex>`) to a prompt
or to the [agent sweeper](sweeper.md): `*` in a rule matches spaces too, so a wildcard `rm`
rule would allow removing other paths.

## How to combine them

Start **all three at once**, and go on only when all are back:

```text
adversarial-reviewer  ────────────────────────────────►
quality-reviewer      ─────────────────────►
contract-reviewer     ──────────────────────────►
```

The adversarial reviewer is the long pole: it traces code paths and runs tests. In measurements on
a small diff (1 file) and a large one (48 files), it took 20 to 55 minutes, while the quality and
contract reviewers took 15 to 25 minutes together, so running them in parallel costs one agent slot
more than chaining them, but no wall time. On the large diff, the contract reviewer was the only
one to find spec and PR-body problems (2 medium findings); it uses the most tokens of the three,
about 1.2 to 2 times the quality reviewer's. These numbers come from one run per arrangement; the
variance between runs is large.

The lanes of the coding workflow (see [Rules](rules.md)) decide which reviewers run:

```text
Lane     PRs                                              Reviewers
-------  -----------------------------------------------  ---------------------------------
full     anything with logic, security, release           all three in parallel
         workflows, Helm charts, Dockerfiles, ...
light    only docs or text, defaults or configuration,    none: you read the diff yourself
         removed files, CI without secrets or             (see Light lane)
         permissions
feather  only metadata text (e.g. CITATION.cff version)   none
```

Where [Workflow tiers](profiles.md#workflow-tiers) apply `workflow: light`, every PR takes the light
lane, except that changes to security or to what agents may do (the list is there) get the
adversarial-reviewer alone. The rules for fixes ([After the review](#after-the-review)) apply to
them as usual.

Ask Claude, for example:

```text
Review this branch against origin/main: run the adversarial-reviewer (PR #12), the
quality-reviewer and the contract-reviewer (PR #12) in parallel. Then fix confirmed high and
medium findings.
```

### Light lane

No reviewer agent runs (except for a script handed over before its merge, see [Broken
scripts](rules.md#broken-scripts)), so the author checks the diff:

- against the entries that `conventions-for <repo> <base> --artefact commit --artefact pull-request`
  lists: release notes, READMEs and changelogs are where conventions matter most;
- that the docs match the change, and the PR body matches the diff;
- with `pinned-docs procedure`, if a product version, an upgrade path or a deployment setting
  changes.

## After the review

- Fix confirmed high and medium findings, and low ones that affect behaviour or take minutes.
- There is no second round. The adversarial reviewer alone checks two kinds of fixes, once, with
  the last reviewed commit as base ref: fixes of confirmed high findings, and fixes that change
  logic in auth, access control, input validation, security, release workflows or the setup's
  hooks, also when CI or an automated review led to them. If it finds another problem, fix it or
  make it an open question.
- One exception: for tools that delete data, the adversarial reviewer first reviews the design (a
  threat model and the states to preserve) before there is code, and later reviews fixes until it
  confirms no high or medium finding (see the `implement-issue` skill).
- Other fixes need no review. New logic beyond fixes gets its own round.
- List findings you decline, with reasons, in the PR body; the main session checks the reasons when
  the agent hands back. A finding of an undecided security risk is declined only with evidence that
  the risk isn't there; otherwise it becomes a security decision for the user.

## Who waits

A subagent whose context sits idle pays for it: its prompt cache expires (after five minutes by
default, see [Cache lifetime](https://code.claude.com/docs/en/prompt-caching#cache-lifetime)), and
the next wake-up writes the whole context again. So an agent waits only for its reviewers:

1. The work agent acts when all reviewers are back, fixes, pushes and hands back READY or BLOCKED.
2. The main session watches CI, marks the PR ready and waits for the automated reviews.
3. What comes up goes back in one go: one wake-up, or a fresh agent with a short brief. New tasks
   always go to a fresh agent.
