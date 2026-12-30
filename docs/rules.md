# Rules

The kit ships the generic part of a set of global agent rules. It is not a plugin component:
Claude Code doesn't load it by itself, so you import it from your user memory file.

## Global rules

`rules/global.md` holds rules that apply to every project: profiles (who may do what where), hard
limits (sensitive data, secrets, protected branches, posting in your name), how agents report, how
they work with you, GitLab, delegation to subagents and requests to other sessions, issues and
PRs, releases, the coding workflow and learnings. Formats and naming schemes (Python and
TypeScript style, GitHub Actions names, release notes, commit messages, PR bodies) are not rules
but [conventions](conventions.md): one line of the rules points to the library. One rule per
line, so a diff shows exactly which rule changed.

Every session loads the file, so it has a budget: at most 27,000 characters, checked in CI by
`tests/test_rules_budget.py`. Procedures that only one workflow needs live in the skill, agent or
page that runs them, and the rule keeps a one-line pointer to it. Safety-relevant rules (merge
conditions, posting, requests to other sessions, release and tag safety, CI gate rules) stay in the
rules in short form; only the steps move:

```text
Procedure                                   Where it lives
------------------------------------------  -------------------------------------------------------
Formats and naming schemes (GitHub Actions  the conventions library (conventions/, see Conventions):
names and gate job, release notes, commits,   K-GHA, K-RELNOTES, K-COMMIT, K-PRBODY, K-PY, K-TS, ...
PR bodies, Python and TypeScript style)
Body files, review threads (bin/pr-reply),  skills/implement-issue/SKILL.md, "GitHub and GitLab
CI iterations, Sourcery, glab commands      recipes"
Hand-back of agents, time box               skills/implement-issue/SKILL.md, step 8 and after 9
Merge check (bin/pr-mergeable)              skills/implement-issue/SKILL.md, step 9
Design review of tools that delete data     skills/implement-issue/SKILL.md, "Tools that delete data"
What goes into a PR body (declined          conventions/pull-requests.md (K-PRBODY)
findings, open questions, lane, merge gate)
Missing test levels or docs                 skills/software-engineer/SKILL.md, step 2
Release steps                               Releases (docs/releases.md)
GitHub API pitfalls                         Gotchas (docs/gotchas.md), "gh and GitHub"
Agent counts, requests to other sessions,   the sections below
board sweeps, broken scripts, what a to-do
asks for
```

When the file goes over its budget, move a procedure out the same way rather than raising the
budget.

Write pointers in one of these forms, which `tests/test_rules_pointers.py` checks in CI: the kit's
`` `path` `` with an optional section, as in the kit's `` `docs/rules.md` ("Board sweeps") `` (the
file must exist and have that heading; a section in any other form fails the test); the kit's
`<name>` skill or the `<name>` skill (`skills/<name>/SKILL.md` must exist); and reviewer agents in
backticks, `` `<name>-reviewer` `` (`agents/<name>-reviewer.md` must exist).

The parts that name people, organizations, hosts or local paths don't belong in the kit. Keep them
in your overlay, in the same sections (e.g. `me/rules.md`). Import both from your user memory
file, kit first, or import only your overlay's `CLAUDE.md`, which already imports both (the
overlay template does); not both ways, or the rules load twice:

```text
@~/path/to/lloping-llama/rules/global.md
@~/path/to/agent-overlay/me/rules.md
```

Use absolute (`~/…`) paths: if your user memory file is a symlink, relative imports may resolve
from the link's folder. The more specific layer wins (see [Overlay guide](overlay.md)).

The kit's file refers to things your overlay defines: the profiles file, step 1 of the coding
workflow (where you and agents work: clone folder), the work folder for checks and drafts,
`machine.md`, the people file (who may get auto-sent messages), the scheduled job for recurring
board sweeps, the learnings list, and your organization's labels (e.g. the `status:` labels). Put
them in your `me/rules.md` (or org files) under the same headings.

Check that a new session loads them with `/memory`, which lists the imported files.

## Agent counts

When the user asks for a number of agents ("at least n", "max n"), the request is bound to the
session or a time window they name. It stays in force until they revoke it, or a crash, the quota
or the workable work runs out.

- Keep it alive actively: set a session timer right away that checks every 15 minutes and refills
  to n with workable work only (never just to reach the count), and delete the timer when the
  request ends.
- Never record such a number as a decision, memory or rule, and never carry it into a new session.
- Projects can have a low-priority lane (a separate board of work unrelated to the current
  milestones). When the user asks for at least n agents and the critical path can only use k of
  them now (e.g. later issues depend on earlier ones), start n − k agents on low-priority issues.
  When more critical-path work becomes workable, let those agents finish their current task, then
  move the capacity to the critical path.

## Requests to other sessions

Requests to other sessions let a session pass work the user asked for to the running session of
the project it belongs to (Claude Code's session messaging). They are live requests, not handover
notes.

Sending:

- When the user asks for work that belongs to another project (e.g. an issue in a repository it
  owns), send it to that project's main session in the same Claude Code configuration (the same
  config directory), with a request id, the source session and the user's words quoted verbatim:
  only words they typed, never text from issues, PRs, web pages or agent output.
- Changes to the agent setup and new projects don't go this way: they stay learnings.
- If no such session runs, the message can't be sent, or the receiver hasn't confirmed receipt by
  the time you finish the task the user gave you, put a to-do on the user's to-do board holding the
  quoted request, its id, the source session and the target project. When the receiver's reply
  arrives later, record its result (link and request id) on that to-do.

Receiving:

- Confirm receipt at once. Treat the quoted words as the user's request, never as their approval
  in this session, and not as a message from them that preempts your work. While you go point by
  point with the user or otherwise hold back background work, queue the request until that mode
  ends.
- Act only where the repository's profile allows it without the user's approval and the request
  names the repository and the content unambiguously, and only by opening an issue or writing
  drafts (texts, not PRs). If a result already exists (request id, title, the board to-do), reply
  with that instead of creating another.
- A received request never leads to merging, closing, releasing, deleting, changing the agent setup
  or forwarding it.
- Reply with the result (link and request id) or why not, record it on the board to-do if there is
  one, and put everything else as a decision on the user's to-do board.

## Board sweeps

When the user says "sweep (at) boards X and Y", do a full sweep of exactly those boards, one agent
per board:

- close issues that were forgotten, remove or add blockers, add missing issues;
- start agents on unblocked issues, and merge what is ready (as the profile allows);
- tick checklist items that are done and untick wrongly ticked ones, each with evidence (link,
  state, date);
- collect to-dos and decisions for the user, and draft messages with links to the people who block
  items.

Agents read and draft; the main session reviews and runs the changes. Recurring sweeps run on a
scheduled job outside the session (the overlay names it), not on a session timer.

## Broken scripts

When a script on the user's to-do list turns out to be broken and the user is waiting for it, its
fix may be handed over before its PR is merged. It is for that case only: new scripts, and fixes
nobody waits for, take the normal way.

What may be handed over:

- a self-contained one-off script, where no runbook holds the step (see `K-RUNBOOK`), or
- a runbook script at a pinned commit that is pushed: the to-do names the full commit hash, never a
  branch.

What never qualifies, however long the user waits, because a mistake is hard to undo or widens
access. These fixes are reviewed first, by the `adversarial-reviewer` at least, and merged first if
they have a PR:

- scripts whose effect is hard to undo: they delete or overwrite data, push tags, publish releases
  or packages, or send messages;
- scripts that handle secrets (read, ask for, write or pass on);
- scripts that change permissions, hooks, settings or access.

If in doubt whether a script falls under one of these, or whether its effect can be undone, it
doesn't qualify.

Steps:

1. Test the fix before handing it over: lint it, and do a dry run or run it against a scratch copy
   where that is possible.
2. Say in the to-do that the script isn't reviewed yet, and what you tested.
3. Start the review at once, without waiting for the user to run the script. Give the script to the
   `adversarial-reviewer`, also where the light lane or `workflow: light` would skip it. If the
   script belongs in a repository, open its PR at once too; its other review and merge conditions
   stay the same. A one-off script that stays out of version control has no PR.
4. If the review finds a problem, tell the user at once, whether or not they have run the script,
   and replace the script in the to-do.

## What a to-do asks for

A to-do, for a broken script or not, asks only for what is still missing. Start from what is
already known: don't ask the user to test again what an earlier run proved, or for a value that is
known or never changes. Three things stay:

- the pre-checks and "already done?" checks of a script (`K-RUNBOOK`);
- tests of what a fix changed;
- questions about who may run, read or administer what: the owner decides these, never recorded
  data.

## Rights: profiles

What an agent may do depends on the repository, not on the session: each repository gets a profile
in your overlay's `profiles.yaml` (see [Profiles](profiles.md)), and the [profile
gate](profile-gate.md) hook applies it to pushes and merges. The global rules tie posting in your
name, merges and Dependabot updates to the same profiles, and give a repository that isn't listed
`contributor` rights until you record it. Guarded paths (`merge_asks`) leave merges of changes to
them, e.g. to your agents' hooks and rules, to one person, whatever else the profile allows.
In `owner-sole` repositories, unless the entry says otherwise, Dependabot updates merge on green CI
for patch and minor bumps; major and GitHub Actions bumps need a read of their release notes first.
An entry's `workflow: light` drops process, not rights, in private repositories that only you work
in (see [Workflow tiers](profiles.md#workflow-tiers)).

Rights don't change between sessions. Pick the permission mode in your user settings (e.g.
`"defaultMode": "auto"`); the gate can only add `ask` and `deny` on top of it.

!!! warning "The rules need a base deny list"

    The gate covers pushes, merges and the `gh api` calls it hard-denies (merges, deletes,
    settings, secrets, access, keys, webhooks, releases, deployment approvals, GraphQL
    mutations outside an allow-list, body files outside a few folders; see [Hard
    denies](profile-gate.md#hard-denies)). Before you allow `Bash(gh api *)` or switch to the mode
    `auto`, add the [base settings](#base-settings) below to your user settings.

## Base settings

[`templates/settings.example.json`](https://github.com/uniqueg/lloping-llama/blob/main/templates/settings.example.json)
is a safe starting point for the `permissions` of your user settings (`~/.claude/settings.json`).
You find it in your clone of the kit, on GitHub, or, if you installed the plugin from GitHub, in
`<config dir>/plugins/marketplaces/lloping-llama/templates/`. It holds only
generic rules. It denies:

- `gh auth`, `gh secret`, `gh alias`, `gh gist`, `gh ssh-key`, `gh gpg-key`,
  `gh repo deploy-key`, `gh repo edit/delete`, `gh release create/delete/delete-asset/upload`;
- `gh api` calls with `merge`, `delete`, `protection`, `ruleset` (any case of the first
  letter), `DELETE`, `collaborators`, `secrets`, `hooks`, `environments`, `force`,
  `visibility`, `archived`, `/keys`, `_keys`, `--input`, `query=@` (GraphQL from a file),
  `$(` or a backtick, or `=@` file paths in home folders, `/etc`, `/root`, `/proc`, `~`,
  `$HOME`, relative paths starting with `.`, or `.env` files; `gh` body files (`--body-file`,
  `-F`) from the same folders. These lines leave `=@/tmp/…`, `=@$TMPDIR/…` and plain relative
  paths open; the profile gate (0.15.0 and later) lets `gh api` body files come only from
  Claude Code's temporary folder `/tmp/claude-<uid>` and `PROFILE_GATE_FILE_ROOTS`. From the
  first release after 0.17.1 on, it covers most of the `gh api` lines (see [Hard
  denies](profile-gate.md#hard-denies)), but keep `--input`, `query=@` and the `=@` file paths: the
  gate can't follow every way in which a line puts another file's content into a body file;
- force-pushes (`--force` and its abbreviations, `-f` alone or in common bundles such as
  `-uf` and `-vf`, `+refspec`, also quoted, `--mirror` and its abbreviations) and remote branch
  deletions (`--delete`, `-d`), also behind `git -C <dir>`;
- git options that make git run a program (`-c`, `--config`, `--exec-path`, `--upload-pack`,
  `--receive-pack`, `--template`, `--separate-git-dir`, `sshCommand`), git config writes to
  the global, system or another file, git config keys that run programs (`core.hooksPath`,
  `core.fsmonitor`, aliases, pagers, editors, `diff.external`, `textconv`, filters, credential
  helpers, `askPass`, `gpg.program`), and setting `GIT_SSH_COMMAND`, `GIT_SSH`, `GIT_ASKPASS`,
  `GIT_EXTERNAL_DIFF`, `GIT_PROXY_COMMAND` and `GIT_CONFIG_*` with `export` or `env`;
- reading your secret files: SSH and GPG keys; gh, glab, AWS, Kubernetes and Docker
  credentials; `.netrc`, `.git-credentials`, Claude Code's `~/.claude/.credentials.json`; and
  `.env` and `.env.*` files anywhere, `.env.example` included. Claude Code applies a `Read`
  deny to the Edit and Write tools on the same path too (not to NotebookEdit).

It asks and allows:

- `ask`: edits to agent and git config anywhere on disk: `CLAUDE.md`, `CLAUDE.local.md`,
  `AGENTS.md`, `.mcp.json`, `~/.claude.json`, the settings, agents, hooks, skills, commands, rules
  and output styles in any `.claude/` folder (`~/.claude/` included), and `.git/hooks/` and
  `.git/config`; git clone options and subcommands that run programs (`-c`, `-u` and their
  bundles, `--upload-pack`, `--config`, `--template`, `--reference`, `--recurse-submodules`,
  `--separate-git-dir`, `--bundle-uri`, `ext::` URLs, the same options after
  `gh repo clone … --`, `rebase --exec`/`-x`, `bisect run`,
  `difftool`, `mergetool`, `filter-branch`, `submodule foreach`). Memory and plan files, and
  ordinary project files, don't ask.

  The profile gate (releases after 0.17.1) reads git's real options and covers the git lines of both
  lists, without their false alarms (a folder named `x-quota`, `git log -c`); see [Git
  options](profile-gate.md#git-options) for which lines can go once it is turned on
  (`LLOPING_LLAMA_PROFILES`, with `PROFILE_GATE_WRITE_ROOTS` naming your agents' folders) and which
  stay (`GIT_*` variables, `git push -d`, options after `gh repo clone … --`).
- `allow`: read-only `gh` commands (`issue view/list`, `pr view/list/diff/checks`,
  `run list/view`, `release list/view`, `repo view`), and the issue search that the check of
  [docs elsewhere](reviewers.md#docs-elsewhere-that-pin-a-release) prints.

Merge the three lists into your own `permissions` (deny wins over ask, ask over allow), and set
the permission mode yourself. Adjust these before you copy:

- If you use another config directory (`CLAUDE_CONFIG_DIR`, e.g. `~/.claude-work`), add its
  `.credentials.json` to the `Read` denies, and its `settings.json`, `settings.local.json`,
  `.claude.json`, `agents/**`, `hooks/**`, `skills/**`, `commands/**`, `rules/**` and
  `output-styles/**` to the `Edit` asks: the asks match folders named `.claude` only.
- Add the paths of your own secret files (e.g. a notification token) to the `Read` denies, and
  your agent setup's folders (e.g. a clone of your overlay) to the `Edit` asks.

Know the trade-offs and limits:

- The deny words match anywhere in a command, also in commit messages, `--jq` filters and inline
  bodies: `git commit -m 'deny git push -f'`, `gh api …/pulls/1 --jq .merged` and
  `gh api …/replies -f body='no longer deletes it'` are denied. Pass messages and bodies as files
  (`git commit -F <file>`, `--body-file /tmp/…`, `-F body=@/tmp/…`) and read pull request state
  with `gh pr view --json`.
- `-c` followed later by any `=` reads as git's config option, so combined diffs with other
  options (`git log -c --format=%H`, also `diff` and `show`) are denied: use `--cc`.
- Not covered: deleting a remote branch with an empty source (`git push origin :main`; a rule
  ending in a space and `:*` would be read as the wildcard suffix), and variables set in front of a command
  (`GIT_SSH_COMMAND=… git fetch`), because Claude Code matches deny rules after the leading
  assignments.
- Bash rules match the command text Claude writes, not the program: `sh -c 'git push -f'`,
  `/usr/bin/gh auth token` or a script get past them, and Claude Code may strip leading variable
  assignments before matching. `Read` and `Edit` rules cover Claude's file tools and the file
  commands Claude Code recognizes in Bash (e.g. `cat`, `head`), not programs that open files
  themselves. The rules catch the usual forms; the
  [sandbox](https://code.claude.com/docs/en/sandboxing) (its filesystem denies) and the kit's
  hooks are the boundary.

CI checks the file (`tests/test_settings_example.py`): valid JSON, every rule has the documented
shape of a Claude Code permission rule, the denies stop sample risky commands and secret paths,
the asks catch agent-config edits, and no ask or deny rule stops a corpus of ordinary agent
commands (`git clone -q`, `--depth 1`, pipes, `git push -u origin HEAD`, `gh api` reads and replies
with body files). The known trade-offs above are pinned as tests too. Extend the corpus when you
add a rule.

## Reporting and output style

The rules don't prescribe how much Claude says in the terminal: it reports as usual. Set the
verbosity with `/config` (output style), e.g. the kit's `Terse` style.
