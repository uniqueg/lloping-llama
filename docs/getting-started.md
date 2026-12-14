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
plugin by its version, and every release that changes the plugin bumps it (see
[Contributing](contributing.md#versions)). If an update still says "already at the latest
version" although the cached copy
(`<config dir>/plugins/cache/lloping-llama/lloping-llama/<version>/`, default config dir
`~/.claude`, or `CLAUDE_CONFIG_DIR`) lacks recent changes, reinstall it, keeping its data:

```text
claude plugin uninstall --keep-data lloping-llama@lloping-llama
claude plugin install lloping-llama@lloping-llama
```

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

The path is the marketplace's clone, which `/plugin marketplace update` keeps current. If your
Claude Code configuration lives elsewhere (`CLAUDE_CONFIG_DIR`), adjust the path. The script also
saves the status JSON to `/tmp/claude-<uid>/statusline/` (or `$CLAUDE_STATUS_DIR`), so that Claude
can read its own usage and pace its agents.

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

Before you mark the PR ready, ask Claude (work-in-progress pushes to a draft PR need no
review):

```text
Review this branch against origin/main: run the adversarial-reviewer, the quality-reviewer and
the contract-reviewer in parallel, giving the adversarial and contract reviewers the PR number or
the draft PR body. Then fix confirmed high and medium findings.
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
