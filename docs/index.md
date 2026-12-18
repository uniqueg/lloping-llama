# lloping-llama

lloping-llama is a [Claude Code](https://code.claude.com/docs/) plugin for agent-assisted software
and project work. It ships:

- **Agents** that review a branch before its PR is marked ready: an adversarial reviewer
  (correctness, security), a quality reviewer (maintainability, tests, docs) and a contract reviewer
  (API and spec style, the [conventions library](conventions.md), docs coverage, PR-body claims).
- **Skills** for recurring jobs: `align-repo` audits a repository against its organization's
  policy and writes one instruction set; `message-drafts` turns messages for people into unsent
  Slack drafts (see [Messages](messages.md)); `wind-down` ends a session so that the next one
  needs only "Catch me up".
- **An output style**, `Terse`: short terminal replies, full context only for decisions, minimal
  to-dos, fixed-width tables.
- **Hooks** that block Slack messages to channels, groups and anyone you haven't allowed, apply
  your repository profiles to pushes and merges, run semgrep and ast-grep before every `git push`,
  keep file tools off `.env` files, refuse new agents and workflows at the weekly and 5-hour quota cutoffs,
  and send a push notification when Claude waits for a permission.
- **Global rules** to import into your user memory (see [Rules](rules.md)).
- **A status line** that shows the model, the directory, activity and your usage limits.
- **An overlay template**: the structure of a private repository for everything that is yours
  (preferences, machine, people, organizations, projects, to-dos), so the kit itself stays
  generic and shareable.

Start with [Getting started](getting-started.md), then read [Concepts](concepts.md) for the
vocabulary and the [Overlay guide](overlay.md) to make the kit yours.
