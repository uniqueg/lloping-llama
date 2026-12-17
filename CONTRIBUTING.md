# Contributing

Thanks for helping improve lloping-llama. Issues and pull requests are welcome.

## Ground rules

- **Generic only.** The kit must work for anyone. No names of people, organizations' internals,
  project names, host names, e-mail addresses or machine details. Examples use placeholders such as
  `example-org`, `example-repo` and `alice`. Anything personal belongs in an overlay, never here.
- **No secrets**, not even in examples: no tokens, passwords, kubeconfigs or `.env` files.
- **One issue per pull request.** Open or pick an issue first; the PR body says `Closes #<n>`.
- **Conventional Commits** for commit messages and PR titles: `<type>[(scope)]: <description>`,
  subject at most 50 characters, imperative mood, no trailing period.
- **Docs in the same PR.** Every change of behaviour updates the docs under `docs/` and the
  README where they describe it.
- **Leave the plugin version alone**: it is bumped at a release (see "Versions").

## Versions

The `version` in `.claude-plugin/plugin.json` (`MAJOR.MINOR.PATCH`, no pre-release suffix) is bumped
at a release, in the release-prep PR, not in every PR: patch for fixes, minor for new or changed
components, major for breaking changes (e.g. a removed or renamed skill, agent or hook) since the
last release. Releases come at milestones.

- Installed from GitHub, a plugin is cached by its version: `claude plugin update` reports "already
  at the latest version" until a release bumps it, so users get changes release by release.
- Added as a marketplace from a local checkout, the plugin
  [loads in place](https://code.claude.com/docs/en/plugins/loading.md#in-place-and-copied-plugins):
  sessions run what is checked out, whatever the version says.
- The version never goes down. CI job `version` (`tests/check-plugin-version.sh <base-ref>`) checks
  this against the PR's base. Run it locally with
  `bash tests/check-plugin-version.sh origin/main`.

The marketplace entry carries no version, so the plugin manifest is the only place to bump.

## Layout

```text
agents/<name>.md          subagents: frontmatter name, description, tools, model
skills/<name>/SKILL.md    skills, with reference files and scripts in the same folder
hooks/hooks.json          event hooks; scripts next to it, via ${CLAUDE_PLUGIN_ROOT}
workflows/<name>.js       Workflow tool scripts
bin/<name>                executables, on the Bash tool's PATH while the plugin is enabled
lib/                      Python modules behind bin/ executables (standard library only), tested
                          in tests/
sweeper/                  Python package behind bin/agent-sweep and bin/agent-ledger, with tests
policy/                   the repo-policy engine (Python package), its JSON Schema, sample spec and tests
rules/                    global rules users import (not loaded by the plugin)
conventions/              the conventions library's kit layer: one entry per topic, read by
                          bin/conventions-for (README.md has the format)
templates/                files users copy (not loaded by the plugin)
tests/                    smoke tests, the shell lint script, and the tests of the Python hooks
                          and skill scripts (not loaded)
```

Only plugin components go into `agents/` and `bin/`: every Markdown file in `agents/` is loaded as
an agent and every file in `bin/` lands on the PATH, so these folders have no README. Describe
components in `docs/reference.md` instead.

## Checks

CI (`.github/workflows/ci.yml`) runs these; run them locally before you push. The tool versions CI
uses are pinned in the `env` block of `ci.yml`; use the same ones locally:

```sh
# Markdown
npx --yes markdownlint-cli2@<MARKDOWNLINT_CLI2_VERSION>
# Shell scripts: every tracked file with a sh, bash or zsh shebang
bash tests/lint-shell.sh
# Smoke tests of the shell scripts (status line, align-repo scripts, Linux collector)
bash tests/smoke.sh
# Plugin and marketplace manifests
npx --yes @anthropic-ai/claude-code@<CLAUDE_CODE_VERSION> plugin validate --strict .
npx --yes @anthropic-ai/claude-code@<CLAUDE_CODE_VERSION> plugin validate --strict .claude-plugin/marketplace.json
# Sweeper (Python): lint, types, tests with 100 % coverage
cd sweeper && python3 -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/ruff check . \
  && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest; cd ..
# Repo policy engine (Python): lint, types, tests with 100 % coverage
cd policy && python3 -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/ruff check . \
  && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest; cd ..
# Docs
python3 -m venv .venv && .venv/bin/pip install '.[docs]' && .venv/bin/mkdocs build --strict
# Python hooks and skill scripts: lint, format, types, tests with 100% coverage; the tests also
# keep rules/global.md within its character budget (tests/test_rules_budget.py) and its
# pointers resolvable (tests/test_rules_pointers.py)
.venv/bin/pip install '.[test]'
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest
```

PowerShell scripts are checked with PSScriptAnalyzer in CI, and the machine-file collectors run on
Linux, macOS and Windows runners (job `smoke`).

The collectors in `templates/overlay/me/collect-machine/` share their helpers and tool list by
copy, because each must run on its own (a user copies one file): change all three together.

## Reviews

Docs, text and scaffolding changes are reviewed by a maintainer. Anything with logic (hooks,
scripts, workflows) also gets the plugin's own reviewers (`adversarial-reviewer`,
`quality-reviewer`, `contract-reviewer`) before it is merged.
