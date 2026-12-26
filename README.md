# lloping-llama

A Claude Code plugin with skills, agents, hooks, workflows and templates for agent-assisted software
and project work: reviewers that check a branch before its PR is marked ready, a skill that aligns
repositories with an organization's policy, a status line that shows your usage limits, and a
template for a private **overlay** that holds everything about you, your organizations and your
projects. The kit stays generic; your overlay makes it yours.

Documentation: <https://lloping-llama.readthedocs.io/>

## Install

In Claude Code (2.1.275 or later):

```text
/plugin install lloping-llama --marketplace uniqueg/lloping-llama
```

Or in two steps, which also works in older versions:

```text
/plugin marketplace add uniqueg/lloping-llama
/plugin install lloping-llama@lloping-llama
```

Then restart Claude Code. Updates: `/plugin marketplace update lloping-llama`. To run the kit from
your own clone instead, see
[Install from a checkout](https://github.com/uniqueg/lloping-llama/blob/main/docs/getting-started.md#install-from-a-checkout).

The plugin's hooks need `bash` and `jq`: without jq, the `.env` guard blocks every file tool
call (and says so). The push checks need `xargs` too and want `semgrep` (and `ast-grep` in repositories with
an `sgconfig.yml`); without them they only warn.

### Status line

Plugins can't set the status line, so add it to your `~/.claude/settings.json` yourself (needs
`bash` and `jq`; installed from a checkout, use the path of your checkout):

```json
"statusLine": {"type": "command", "command": "bash ~/.claude/plugins/marketplaces/lloping-llama/bin/claude-statusline", "refreshInterval": 5}
```

The quota guard hook reads the weekly and 5-hour usage the status line saves: without the status
line it can't enforce the cutoffs and only warns.

## What's inside

```text
.claude-plugin/   plugin.json and marketplace.json
agents/           adversarial-reviewer, quality-reviewer, contract-reviewer
skills/           align-repo, architect, code-reviewer, implement-issue, message-drafts,
                  software-engineer, wind-down
hooks/            slack_send_guard.py (blocks Slack sends the people file doesn't allow),
                  exit_plan_guard.py (holds ExitPlanMode while a question or offer is open),
                  profile-gate (applies the repository profiles to gh, glab and git commands),
                  pre-push-checks.sh (semgrep and ast-grep before git push), deny-env-files.sh
                  (no file tools on .env files), quota_guard.py (refuses new agents at the
                  weekly and 5-hour quota cutoffs; the readings at session start),
                  precompact_instructions.py (summary instructions on /compact and
                  auto-compaction); a Notification hook runs
                  bin/claude-notify
workflows/        Workflow tool scripts: pre-release-review
output-styles/    Terse: short replies, context only for decisions, minimal to-dos
bin/              claude-statusline, agent-sweep, agent-ledger, claude-notify, pinned-docs, pr-reply,
                  pr-mergeable, quota-limit (on the Bash tool's PATH while the plugin is enabled)
lib/              pinned_docs.py, pr_reply.py, pr_mergeable.py: the modules behind bin/pinned-docs,
                  bin/pr-reply and bin/pr-mergeable
sweeper/          Python package of agent-sweep and agent-ledger, with its tests
policy/           repo-policy: checks repositories against an org's repository policy (read-only)
rules/            global.md: generic global rules to import
conventions/      the kit's conventions library (formats and naming schemes), read by
                  conventions-for and the contract reviewer
templates/        overlay/: the structure of your private overlay, with fill-in instructions;
                  systemd/: the sweeper's user units; settings.example.json: base permissions
docs/             the documentation (MkDocs Material)
```

## Use

- **Before you mark a PR ready** (except in the light and feather lanes), ask Claude to run the
  reviewers once on your branch, e.g. "review this branch against origin/main: the adversarial,
  quality and contract reviewers in parallel". The contract reviewer checks the conventions library
  (`conventions/`). They read the diff, verify each finding and report; they never edit, commit or
  push.
- **Align a repository** with your org's policy: `/lloping-llama:align-repo example-org/example-repo`
  (the policy lives in your overlay, see below).
- **Clean up after agents**: `agent-ledger` records each agent's clone and resources, and
  `agent-sweep` (hourly, systemd user timer) removes what is finished, after rescuing any unpushed
  work. See the [Agent sweeper](https://lloping-llama.readthedocs.io/en/latest/sweeper/) page.
- **Import the global rules** (`rules/global.md`) from your user memory; see
  [Rules](https://lloping-llama.readthedocs.io/en/latest/rules/).
- **Set up your overlay**: copy `templates/overlay/` into a new private repository, fill it in and
  import its `CLAUDE.md` from `~/.claude/CLAUDE.md`. See the
  [Overlay guide](https://lloping-llama.readthedocs.io/en/latest/overlay/).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Citation

If you use lloping-llama in your work, please cite it using the metadata in
[CITATION.cff](CITATION.cff).

## License

[Apache License 2.0](LICENSE)
