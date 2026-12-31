# Getting started

## Requirements

- Claude Code 2.1.275 or later for the one-step install (older versions: two steps, below)
- `bash` and `jq` for the status line; `gh` and `jq` for the `align-repo` scripts

## Install the plugin

In Claude Code:

```text
/plugin install lloping-llama --marketplace uniqueg/lloping-llama
```

Or in two steps:

```text
/plugin marketplace add uniqueg/lloping-llama
/plugin install lloping-llama@lloping-llama
```

Restart Claude Code. Check that the agents are there with `/agents`; the skills show up as
`/lloping-llama:<name>`.

Update later with `/plugin marketplace update lloping-llama`, then restart. Claude Code caches the
plugin by its version, which is bumped only at a release (see
[Contributing](contributing.md#versions)). Between releases, an update says "already at the latest
version" although `main` has newer changes. To get those too, reinstall the plugin, keeping its
data; the cached copy is in `<config dir>/plugins/cache/lloping-llama/lloping-llama/<version>/`
(default config dir `~/.claude`, or `CLAUDE_CONFIG_DIR`):

```text
claude plugin uninstall --keep-data lloping-llama@lloping-llama
claude plugin install lloping-llama@lloping-llama
```

## Install from a checkout

Instead of installing from GitHub, you can run the kit from your own clone. Sessions then load what
is checked out, whatever the version says:

```sh
git clone https://github.com/uniqueg/lloping-llama.git ~/.local/share/lloping-llama
claude plugin marketplace add ~/.local/share/lloping-llama
claude plugin install lloping-llama@lloping-llama
```

Update with `git -C ~/.local/share/lloping-llama pull --ff-only`, then restart Claude Code. Keep
the folder: if it is missing, sessions start without the kit and its guard hooks.

This install has no `<config dir>/plugins/marketplaces/lloping-llama/`: where these docs name
that folder, use your checkout.

## Add the base permissions

Merge the `permissions` of `templates/settings.example.json` (in the installed plugin under
`<config dir>/plugins/marketplaces/lloping-llama/`, or on GitHub) into `~/.claude/settings.json`
before you allow broad commands or switch to the mode `auto`: it denies force-pushes, risky `gh`
and `gh api` calls and reading secret files, and asks before edits to your agent config. See
[Rules](rules.md#base-settings) for what it covers, its trade-offs and what to adjust.

## Add the status line

Plugins can't set the status line, so add this to `~/.claude/settings.json` (merge it into the
existing object):

```json
"statusLine": {"type": "command", "command": "bash ~/.claude/plugins/marketplaces/lloping-llama/bin/claude-statusline", "refreshInterval": 5}
```

The path is the marketplace's clone, which `/plugin marketplace update` keeps current; installed
from a checkout, use `~/.local/share/lloping-llama/bin/claude-statusline`. If your
Claude Code configuration lives elsewhere (`CLAUDE_CONFIG_DIR`), adjust the path. The script also
saves the status JSON to `/tmp/claude-<uid>/statusline/` (or `$CLAUDE_STATUS_DIR`), so that Claude
can read its own usage and pace its agents, and the weekly and 5-hour usage to `quota-<profile>/`
and `quota5h-<profile>/` there, which the quota guard hook reads to refuse new agents at the
cutoffs (see [Reference](reference.md#quota-cutoffs)). Without the status line the guard can't
enforce the cutoffs and only warns.

## Select the output style

The plugin ships the `Terse` output style (see [Reference](reference.md#output-styles)). Plugin
styles are named `<plugin>:<style>`; `/output-style` without an argument lists them. Select it
with:

```text
/output-style lloping-llama:Terse
```

`/output-style` and `/config` (Output style) save the choice for the current project in
`.claude/settings.local.json`. To make it your default everywhere, set it in
`~/.claude/settings.json`:

```json
"outputStyle": "lloping-llama:Terse"
```

The value must match the name in the list exactly; an unknown name falls back to the default
style. Changes apply to new sessions.

## Review a branch

Once, before you mark the PR ready, ask Claude (work-in-progress pushes to a draft PR and
[light changes](reviewers.md#how-to-combine-them) need no reviewers):

```text
Review this branch against origin/main: run the adversarial-reviewer, the quality-reviewer and
the contract-reviewer in parallel, giving the adversarial and contract reviewers the PR number or
the draft PR body, and the contract-reviewer the path of the decision records, if the project has
any. Then fix confirmed high and medium findings.
```

The reviewers only read, apart from scratch clones of docs repositories: they never edit,
commit or push. See [Reviewers](reviewers.md) for what
each one checks and how they run together.

## Set up your overlay

Copy `templates/overlay/` from this repository into a new private repository and follow the
[Overlay guide](overlay.md). Skills such as `align-repo` read your policies from there.

Then tell the plugin's hooks where the overlay is, in `~/.claude/settings.json`:

```json
{
  "env": {
    "LLOPING_LLAMA_OVERLAY": "/home/you/path/to/agent-overlay",
    "AGENT_CLONES": "/home/you/agent-clones"
  }
}
```

Without it, the Slack send guard blocks every Slack send (drafts still work); see
[Messages](messages.md). The reviewers read your org's docs repositories from there too, and
clone them into a `pinned-<hex>` scratch directory below `AGENT_CLONES`, which they remove
afterwards (see [Reviewers](reviewers.md#docs-elsewhere-that-pin-a-release)).
