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
    expired and soon-expiring exceptions and confirmations as warnings
repo-policy check --spec SPEC [--repo R]... [--gate release|align|all] [--tier files|public|admin]
                  [--clone DIR] [--paths-from BASE] [--format md|json|github] [--public-only]
                  [--out FILE]
    one result per (repository, item)
repo-policy plan --repo R --results FILE [--out FILE]
    instruction-set skeleton of one repository, from the JSON of check
repo-policy status-diff --spec FILE --base REF [--format md|json] [--out FILE]
    repositories whose status or kinds changed against a git ref, and the items that become
    required or are no longer required (for spec pull requests)
```

All commands take `--date YYYY-MM-DD` before the command name (default: today); exception terms
and expiry are measured from it.

`SPEC` is a local file or `gh:<owner>/<repo>/<path>@<ref>`; reference files named in the spec
(for example ruleset references) are read relative to the spec file, in the same place.

Options of `check`:

- `--repo`: check only these repositories. Without it, the engine checks every repository of the
  spec and lists the organization's repositories (not archived) that the spec lacks.
- `--gate`: `release` checks only release-blocking items; `align` (default) every item that
  applies; `all` also lists the items that don't apply, as `n/a`.
- `--tier`: the highest credential the run has (see [Tiers](#tiers)); default `public`. Items of a
  higher tier are `not-checked`, never `ok`.
- `--clone DIR` with exactly one `--repo`: file checks read the clone's working tree instead of
  the API. `--tier files` needs a clone and makes no request at all.
- `--paths-from BASE` (needs `--clone`): only the items whose `paths` match a file that the clone's
  `HEAD` changed against `BASE`: the soft gate on pull requests.
- `--public-only`: leave out private items; count them per repository and status instead.

Exit status: 0 nothing in scope failed; 1 gaps (including expired exceptions); 2 invalid spec,
results file or arguments; 3 something in scope wasn't checked (and no gaps).

## Spec format

The JSON Schema is `policy/repo_policy/schema/repo-policy.schema.json`; the sample spec
`policy/examples/repo-policy.yaml` uses every check type. Top-level keys:

- `version: 1` and `org` (the organization login).
- `lifecycle`: cumulative statuses, lowest first, for example `[prototype, testbed, production]`.
  An item for `testbed` also applies to `production`. Two statuses are built in: `dormant` (only
  items with `applies.dormant: true`, such as security items) and `archived` (only the check that
  GitHub's archived flag is set).
- `kinds`: what repositories build (`python`, `image`, …), orthogonal to the status.
- `repos`: per repository `status`, `kinds`, optional `vars` (values for URL templates of
  `external` checks), `exceptions` and `confirmations`.
- `items`: the requirements.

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
visibility        public | private: private items never go into public issues, logs or artefacts
paths             globs of the files the item covers (soft gate); optional
```

Templates in `fix.command`, `fix.path`, `endpoint` paths and `external` URLs get `{repo}`
(`<owner>/<repo>`), `{owner}`, `{repo_name}`, `{org}`, `{default_branch}` and the repository's
`vars`; other placeholders (such as `<sha>`) stay as they are.

The spec is meant to be public: it holds names only (logins, secret and variable names), never
values. `validate` refuses strings that look like credentials (GitHub tokens, private keys, cloud
and chat tokens).

### Exceptions

An exception sits on the repository entry: `item`, `reason`, `expires` and, for release-blocking
items, `decision` (a decision ID or link). Rules:

- An exception lasts at most 6 months: `expires` must not be later than 6 calendar months after
  the validation date.
- An exception to a release-blocking item needs `decision`.
- While it holds, a gap of the item is `excepted`; after `expires` it is `exception-expired`,
  which counts as a gap. An item that is met despite its exception is `ok` with the note that the
  exception is no longer needed.
- Exceptions and confirmations that expire within 30 days are listed (`expiring` in the JSON, a
  section in the Markdown report, warnings of `validate`).

No other place (prose, issues, memory) can except a repository.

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
date, gate,     the run's date, gate and tier; whether private items were left out
tier,
public_only
results         per (repository, item): repo, item, title, status, details (gaps or the reason it
                wasn't checked), tier, release_blocking, visibility, fix (templates filled in),
                exception {reason, decision, expires} or null, note
private_counts  with --public-only: count per status of the left-out private items, by repository
expiring        exceptions and confirmations that expire within 30 days: repo, item, kind,
                expires, days_left, visibility
```

Statuses: `ok`, `gap`, `excepted`, `exception-expired`, `n/a`, `not-checked`.

To render a table for a public issue, run `check --public-only --format json` and render one row
per result (item, status, details); private items appear only as the counts in `private_counts`.

## Read-only by construction

Every GitHub request is `gh api --method GET`; public APIs are read with GET requests over HTTPS
only. A test fails the build if any module names another HTTP method. Fixes stay with people and
agents: `plan` turns the gaps into commands, click paths and pull requests to make, grouped by fix
class.

## Development

```sh
cd policy
python3 -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest
```

Tests never call GitHub: they serve responses from `policy/tests/fixtures/github/` (shapes of
GitHub's REST responses, trimmed) through a fake `gh` runner, and need 100 % line and branch
coverage. CI job `policy` runs them on the oldest and newest supported Python.
