# Repo policy engine

`repo-policy` checks the repositories of a GitHub organization against the organization's
repository policy: one machine-readable spec (YAML) with the items every repository must meet,
depending on its lifecycle status and what it builds. It only reads, and it reports one result per
repository and item, so that alignment work and release gates never depend on someone looking at
settings by hand.

The engine is generic: the kit holds the engine, the JSON Schema of the spec and a sample spec for
a fictional `example-org`; each organization keeps its own spec, for example in its `.github`
repository at `policy/repo-policy.yaml`.

## Install and run

The engine lives in `policy/` (Python 3.12 or later; dependencies: PyYAML and jsonschema). It
calls `gh api` for GitHub, so it uses the caller's `gh` login (or `GH_TOKEN` in GitHub Actions).

```sh
pip install ./policy            # from a clone of the kit; or: uv tool install ./policy
repo-policy validate --spec policy/examples/repo-policy.yaml
repo-policy check --spec gh:example-org/.github/policy/repo-policy.yaml@main --repo app
```

## Commands

```text
repo-policy validate --spec SPEC
    schema, unique IDs, known statuses and kinds, exception terms, regexes, no credentials;
    exceptions without a decision ID, and expired and soon-expiring exceptions and
    confirmations, as warnings
repo-policy check --spec SPEC [--repo R]... [--gate release|align|all] [--tier files|public|admin]
                  [--clone DIR] [--paths-from BASE] [--decisions gh:OWNER/REPO/PATH]
                  [--format md|json|github] [--public-only] [--out FILE]
    one result per (repository, item)
repo-policy plan --repo R --results FILE [--out FILE]
    instruction-set skeleton of one repository, from the JSON of check
repo-policy status-diff --spec FILE --base REF [--gaps [--tier public|admin]] [--format md|json]
                        [--out FILE]
    repositories whose status or kinds changed against a git ref, and the items that become
    required or are no longer required (for spec pull requests); with --gaps, how many of the
    newly required items are gaps now
```

All commands take `--date YYYY-MM-DD` before the command name (default: today); exception terms
and expiry are measured from it.

`SPEC` is a local file or `gh:<owner>/<repo>/<path>@<ref>`; reference files named in the spec
(for example ruleset references) are read relative to the spec file, in the same place.

Options of `check`:

- `--repo`: check only these repositories. Without it, the engine checks every repository of the
  spec and every repository of the organization (not archived) that the spec lacks (see
  [Built-in items](#built-in-items)).
- `--gate`: `release` checks only release-blocking items; `align` (default) every item that
  applies; `all` also lists the items that don't apply, as `n/a`.
- `--tier`: the highest credential the run has (see [Tiers](#tiers)); default `public`. Items of a
  higher tier are `not-checked`, never `ok`.
- `--clone DIR` with exactly one `--repo`: file checks read the files that git tracks in the clone
  (their working-tree content) instead of the API; untracked and ignored files don't count.
  `--tier files` needs a clone and makes no request at all (except for
  `--decisions`).
- `--paths-from BASE` (needs `--clone`): only the items whose `paths` match a file that the clone's
  `HEAD` changed against `BASE`: the soft gate on pull requests.
- `--decisions gh:<owner>/<repo>/<path>`: the owner's decision records (see
  [Exceptions](#exceptions)), read from the default branch of that repository. Without them no
  exception counts. If the spec names their place (`decisions`), any other is refused. This option
  makes requests at every tier, with a login that can read that repository.
- `--public-only`: leave out private items and every result of a repository that isn't public (or
  whose visibility the run couldn't read); count them instead, with all non-public repositories
  under one key, so that their names don't appear. `--format github` implies it, because
  annotations land in Actions logs, which may be public: hidden failing results then show as one
  error without names, and the closing notice counts them. At tier `files` the visibility is
  unknown, so every result is hidden; use `--format md` for the details.

Any output that goes to a public place (a public issue, the logs or artefacts of a public
repository) must be made with `--public-only`; without it, reports hold private items in full.

Exit status: 0 nothing in scope failed; 1 gaps (including expired exceptions); 2 invalid spec
(including one that can't be fetched), results file or arguments; 3 something in scope wasn't
checked (and no gaps), or listing the organization's repositories failed.

Options of `status-diff`:

- `--gaps`: also check the newly required items of each changed repository with the current spec
  and count them, so that a spec pull request shows what an elevation costs. The counts cover
  public items of public repositories only (as `check --public-only`), so the output can go to a
  public pull request: `gaps` (gaps and expired exceptions), `not_checked`, and `hidden` (newly
  required items that are private, or whose repository isn't public or has a visibility the run
  couldn't read; the engine doesn't check them). The Markdown output adds the total and one
  `gaps now` line per repository with new requirements; the JSON output adds the three counts to
  every change. It reads no decision records, so excepted items count as gaps. It reads the
  repositories through the API, so it needs a `gh` login (or `GH_TOKEN`); without `--gaps`,
  `status-diff` only reads git.
- `--tier` (needs `--gaps`): the highest credential the run has, `public` (default) or `admin`;
  items of a higher tier count as `not_checked`.

`status-diff` exits 0 whatever it finds, also with `--gaps`: it informs a pull request, it doesn't
gate it (2 for an invalid spec, ref or arguments).

## Spec format

The JSON Schema is `policy/repo_policy/schema/repo-policy.schema.json`; the sample spec
`policy/examples/repo-policy.yaml` uses every check type. Top-level keys:

- `version: 1` and `org` (the organization login).
- `lifecycle`: cumulative statuses, lowest first, for example `[prototype, testbed, production]`.
  An item for `testbed` also applies to `production`. Two statuses are built in: `dormant` (only
  items with `applies.dormant: true`, such as security items, plus the check for new activity) and
  `archived` (only the check that GitHub's archived flag is set).
- `kinds`: what repositories build (`python`, `image`, …), orthogonal to the status.
- `repos`: per repository `status`, `kinds`, optional `vars` (values for URL templates of
  `external` checks), `exceptions`, `confirmations` and `since` (the date the repository got its
  status, a real date not in the future; `lifecycle.dormant` uses it).
- `items`: the requirements.
- `decisions` (optional): the only place from which runs may read the decision records,
  `gh:<owner>/<repo>/<path>` (see [Exceptions](#exceptions)). The spec is public, so leave it out if
  the name of that repository is private.
- `release` (optional): how repositories release, for the built-in release items: `workflow`
  (default `.github/workflows/release.yml`), `environment` (`release`) and `tag_pattern`
  (`*v[0-9]*`, a glob that release and test tags match).

### Built-in items

Three lifecycle items exist in every run without being in the spec:

- `lifecycle.classify`: a repository that the organization has (or that `--repo` names) but the
  spec lacks. It is a release-blocking gap, and the repository is checked as the lowest lifecycle
  status until the spec classifies it.
- `lifecycle.archived`: for a repository with status `archived`, GitHub's archived flag must be
  set. It is `not-checked` at tier `files` and left out with `--paths-from` (it covers no file).
- `lifecycle.dormant`: for a repository with status `dormant`, a "revive?" finding when people
  are active on it again: commits on the default branch, and pull requests (any state) opened or
  merged, from the day after the repository's `since` date on (whole days, UTC; the `since` day
  itself doesn't count), or within the last 90 days when the spec has no `since`. Bots (accounts
  of type `Bot` or whose login ends in `[bot]`, such as Dependabot) don't count, because dormant
  repositories still get security updates. Merge commits don't count either: the merged pull
  request does, unless a bot opened it, so a person merging a security update isn't a finding. A
  finding is a gap with fix class `maintainer`: give the repository a lifecycle level in the spec
  (revive it), or keep it dormant and move `since` to the day of the decision. It isn't
  release-blocking, so the release gate leaves it out; it is `not-checked` at tier `files` and
  left out with `--paths-from`. The engine reads at most 5 pages of 100 commits and 100 pull
  requests (most recently updated first) per dormant repository, so counts stop at "500 or more"
  (also when there are exactly 500). If nothing by people was found and bots fill all pages of a
  list, the item is `not-checked`, because people's activity could hide behind them.

  ```yaml
  repos:
    old-lib:
      status: dormant
      since: 2026-06-01
  ```

Two release items also exist in every run, for every repository that isn't dormant or archived.
Both are release-blocking and need tier `public`; `--paths-from` leaves them out. Their IDs are
reserved. The owner can except a repository from them like from any item (see
[Exceptions](#exceptions)), for example one that never releases anything.

- `release.readiness`: while immutable releases are on, the release workflow and the release
  environment must exist, because a release published without them can't be fixed. It is checked
  whether or not there are tags yet, so it fails before the first one. If one of the two is missing
  and the run can't read the setting (it needs admin access), the item is `not-checked`. It is a
  private item.
- `release.dry-run`: a repository without a published release needs a recorded dry run of its
  release workflow in a fork, on a test tag (see [Releases](releases.md#dry-runs)). Record it as a
  confirmation of `release.dry-run` whose `evidence` holds the link of the workflow run. The engine
  reads that run and counts it only if it belongs to a fork of the repository, ran the release
  workflow, was started by a push of a tag that matches `tag_pattern` and is still on the run's
  commit, and succeeded: keep the fork, the run and the tag until the first release. GitHub doesn't
  tell a pushed tag from a branch of the same name on the same commit. The first published release
  closes the item.

  ```yaml
  repos:
    app:
      status: production
      confirmations:
        - item: release.dry-run
          by: alice
          date: 2026-11-20
          evidence: https://github.com/alice/app/actions/runs/1234567890
          expires: 2027-05-20
  ```

Item fields:

```text
Field             Meaning
----------------  -----------------------------------------------------------------------------
id                stable dotted ID, used in reports and issues (e.g. ci.gate)
title, why        one-line title; reason or a convention ID (optional)
applies           status (minimum lifecycle status), kinds (any of; optional), dormant (bool)
tier              files | public | admin: the least credential that can check the item
check             type and parameters (below)
fix               class: agent-pr (with lane: full, light, feather), owner-command (with command),
                  ui-only (with path: the click path), maintainer, exception; optional note
release_blocking  checked by the release gate (--gate release)
visibility        public | private: --public-only output (and --format github) leaves private
                  items out, so that they never reach public issues, logs or artefacts
paths             globs of the files the item covers (soft gate); optional
```

Templates in `fix.command`, `fix.path`, `endpoint` paths and `external` URLs get `{repo}`
(`<owner>/<repo>`), `{owner}`, `{repo_name}`, `{org}`, `{default_branch}` and the repository's
`vars`; other placeholders (such as `<sha>`) stay as they are.

The spec is meant to be public: it holds names only (logins, secret and variable names), never
values. `validate` refuses strings that look like credentials (GitHub tokens, private keys, cloud
and chat tokens).

### Exceptions

Only the owner of the policy decides on exceptions. An exception sits on the repository entry:
`item`, `reason`, `expires` and `decision`, the ID (letters and a number, such as `D-1`) or link of
the owner's decision. The spec only cites the decision; what was asked and answered is in the
**decision records**, a YAML file that the owner keeps in a GitHub repository, which may be private:

```yaml
version: 1
decisions:
  D-1:
    question: Is `ui` excepted from `branching.model` until the maintainers agree on a migration?
    repos: [ui]
    items: [branching.model]
    approved: true
    by: alice
    date: 2026-10-05
    expires: 2027-03-31
```

`check --decisions gh:<owner>/<repo>/<path>` reads the records. An exception counts only if:

- the records hold the cited ID or link (they are matched exactly);
- the question names the item's ID and the repository, both as whole words: a decision on a
  neighbouring topic, or for another repository, doesn't count;
- `items` and `repos` list them too, because a question can mention a name in passing (a decision
  covers each of its items for each of its repositories; otherwise record two decisions);
- the exception's `expires` isn't later than 6 months after the decision's `date`, or than its
  `expires` (optional) if that is earlier, so that extending an exception needs a new decision
  (records with a date in the future are refused as a whole);
- the owner approved it (`approved: true`).

Otherwise the gap stays a `gap`. If the owner declined, it keeps its own fix class. In every other
case it is **undecided**: the last detail starts with `undecided:` and says why, and the fix has the
class `exception` with the question for the owner, the options and a recommendation. A run without
`--decisions` can't check any decision, so every excepted gap is undecided there.

The records are read from the default branch only; a local file or another ref is refused, because
whoever wants an exception could write one in passing. The engine can't tell who wrote a record.
Reports therefore quote the question, who decided, the date and the source, so that a decision the
owner never made stands out, and the repository's history shows who added it. Protect that file as
the spec itself (for example with a code owner), and name its place in the spec (`decisions`), so
that a run can't be pointed at other records. As the records may be private, output made with
`--public-only` leaves out the quotes and why a recorded decision doesn't count (a declined
exception looks undecided there), and error messages never quote the records; it names the place
of the records only if the spec does, and otherwise says that it is withheld.

More rules:

- An exception lasts at most 6 months: `expires` must not be later than 6 calendar months after
  the validation date.
- An exception to a release-blocking item without `decision` makes the spec invalid. Other
  exceptions without `decision`, and any with free text in it (such as "the owner's decision"),
  stay valid but are undecided; `validate` warns about them.
- While an exception with a recorded decision holds, a gap of the item is `excepted`; after
  `expires` it is `exception-expired`, which counts as a gap. An item that is met despite its
  exception is `ok` with the note that the exception is no longer needed.
- Exceptions and confirmations that expire within 30 days are listed (`expiring` in the JSON, a
  section in the Markdown report, warnings of `validate`).

No other place (prose, issues, memory) can except a repository. The JSON Schema of the records is
`policy/repo_policy/schema/decisions.schema.json`, a sample `policy/examples/decisions.yaml`.

### Check types

```text
Type               Reads                                    Parameters
-----------------  ---------------------------------------  ------------------------------------------
repo_settings      repos/{r}                                equals: fields and values
endpoint           any GET path                             path; expect (subset of the JSON);
                                                            expect_status: present | absent (HTTP 404)
branches           branches, tags, compare                  models: [{branches, default, absent,
                                                            ancestors: [{branch, of}]}];
                                                            before_first_release (an extra model while
                                                            no tag matches release_tag_pattern, v*)
rulesets           rulesets, rulesets/{id},                 by_default_branch: expected names per
                   rules/branches/{default}                 default branch; reference: file per name,
                                                            compared as a subset; compare_bypass (exact
                                                            bypass actors; tier admin); required_checks
                                                            (the exact set on the default branch)
environments       environments/{name},                     name; reviewers [{type: User|Team, login|
                   deployment-branch-policies               slug}]; prevent_self_review;
                                                            deployment_policy {type: protected_branches
                                                            | branch | tag, names}
names_present      actions/{secrets,variables}, org and     secrets, variables (names); environment;
                   environment scopes (names only)          scopes (repo, environment, org: where a
                                                            name counts); forbid_repo_secrets
labels             labels, a labels source file             source {repo, path, ref}; sets;
                                                            require_listed; forbid_strays (default true)
issue_labels       open issues                              required_prefixes
file               files                                    path with exists, regex, forbid_regex,
                                                            yaml_has; absent_github_match (community
                                                            files in root, docs/ or .github/)
workflow           a workflow file                          path; name; forbid_paths_filters;
                                                            job_id_pattern; gate {job_id, name, if,
                                                            action}
dependabot         the Dependabot file, the file tree       path; labels; forbid_keys; ecosystems
                                                            [{accept, marker}]
dockerignore       the file tree, ignore files              dockerfile (regex); required_any
community_profile  community/profile                        require (keys of files, or top-level
                                                            keys); min_health
external           a public HTTPS API (GET)                 url (template); expect (subset)
confirmed          the spec only                            question; the repository's confirmations
                                                            {item, by, date, evidence, expires}
```

Comparisons "as a subset" (`endpoint` and `external` `expect`, ruleset references): every
expected key must match; every expected list element must match some actual element; an expected
empty list only matches an empty list (so `exclude: []` in a reference forbids exclusions).
Bypass actors (`compare_bypass`) are compared exactly; when the response lacks them (no admin
access), the item is `not-checked`, unless it has other gaps, which then carry the unchecked part
as a detail. `endpoint` with `expect_status: absent` trusts a 404 only if the repository itself is
readable and, for items of tier `admin`, the caller is an admin of it, because GitHub also answers
404 for what the caller can't see. `file` with `exists: false` counts a tracked file as present
even if it can't be read (e.g. a symlink that leaves the clone).

`file`, `workflow`, `dependabot`, `dockerignore` and `confirmed` read only files and the spec;
with `--clone` they run on the clone. `confirmed` is the only check that isn't automatic: it is
for facts no API shows (for example a package registry's trusted publisher) and is a gap when no
confirmation is recorded or it expired.

## Tiers

```text
Tier    Credential                          Can read
------  ----------------------------------  -----------------------------------------------------
files   a clone (no API)                    file checks and confirmations
public  unauthenticated or GITHUB_TOKEN     settings visible to readers, branches, rulesets and
                                            their rules, environments, labels, issues, community
                                            profile, files through the API, public APIs
admin   an admin token or a read-only App   admin-only settings, bypass actors, secret and
        with administration permissions     variable names, security settings
```

A request that fails, or data of an unexpected shape, makes the item `not-checked` with the reason;
the other items still run.

## Results JSON

`check --format json` writes the contract every consumer reads (the Markdown and annotation
renderers, `plan`, and tools that keep a table in an alignment issue current):

```text
Key             Meaning
--------------  -------------------------------------------------------------------------------
format, version "repo-policy-results", 1
org, spec       the organization; where the spec came from
date, gate,     the run's date, gate and tier; whether private items and non-public
tier,           repositories were left out
public_only
decisions       where the decision records came from, or null if none were read
results         per (repository, item): repo, item, title, status, details (gaps or the reason it
                wasn't checked), tier, release_blocking, visibility, fix (templates filled in),
                exception or null, note. exception: reason, decision, expires, record (question,
                by, date, expires, source; null if the run read none, and with --public-only). A
                recorded exception counts only if the status is excepted. The fix of an
                undecided gap has class exception with question, options, recommendation
private_counts  with --public-only: count per status of the left-out results: private items of
                public repositories by repository name, all results of non-public repositories
                (or of repositories whose visibility couldn't be read) under the single key
                "(private repositories)", never by name
expiring        exceptions and confirmations that expire within 30 days: repo, item, kind,
                expires, days_left, visibility
```

Statuses: `ok`, `gap`, `excepted`, `exception-expired`, `n/a`, `not-checked`.

To render a table for a public issue, run `check --public-only --format json` and render one row
per result (item, status, details); private items and non-public repositories appear only as the
counts in `private_counts`.

## Read-only by construction

Every GitHub request is `gh api --method GET`; public APIs are read with GET requests over HTTPS
only. Tests check that every call starts with `--method GET` and that no module names another HTTP
method. Reference files are read only inside the spec file's directory (symlinks that leave it are
refused), so a spec can't make the engine print local files. Fixes stay with people and
agents: `plan` turns the gaps into commands, click paths and pull requests to make, grouped by fix
class.

## Development

The checks to run locally are in [Contributing](contributing.md) (repo policy engine). Tests never
call GitHub: they serve responses from `policy/tests/fixtures/github/` (shapes of
GitHub's REST responses, trimmed) through a fake `gh` runner, and need 100 % line and branch
coverage. CI job `policy` runs them on the oldest and newest supported Python.

### Code layout

The check types live in the package `policy/repo_policy/checks/`, one module per family: `base` (the
context, `NotChecked`, `subset_mismatches` and the helpers `join`, `fmt` and `load_yaml`),
`repository` (`repo_settings`, `endpoint`, `community_profile`), `branches` (`branches`,
`rulesets`), `environments` (`environments`, `names_present`), `labels` (`labels`, `issue_labels`),
`contents` (`file`, `dependabot`, `dockerignore`), `workflows` (`workflow`), `release` (the
built-in release items), `external` and `confirmed`. A new check type goes into its family's module,
or a new one, and is registered in `CHECKS` in `checks/__init__.py`, and in `FILE_CHECKS` too if it
reads only files and the spec.
