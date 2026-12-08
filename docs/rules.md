# Rules

The kit ships the generic part of a set of global agent rules. It is not a plugin component:
Claude Code doesn't load it by itself, so you import it from your user memory file.

## Global rules

`rules/global.md` holds rules that apply to every project: profiles (who may do what where), hard
limits (sensitive data, secrets, protected branches, posting in your name), how agents report, how
they work with you, conventions for Python, TypeScript, GitHub Actions and GitLab, delegation to
subagents and requests to other sessions, issues and PRs, release notes, releases, the coding
workflow and learnings. One rule per line, so a diff shows exactly which rule changed.

Requests to other sessions let a session pass work you asked for to the running session of the
project it belongs to (Claude Code's session messaging), with your words quoted and a request id;
without a confirmed receipt it becomes a to-do on your board. The receiving session opens issues
or writes drafts only where the repository's profile allows it without your approval, and never
merges, closes, releases or changes the agent setup on such a request.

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

## Rights: profiles

What an agent may do depends on the repository, not on the session: each repository gets a profile
in your overlay's `profiles.yaml` (see [Profiles](profiles.md)), and the [profile
gate](profile-gate.md) hook applies it to pushes and merges. The global rules tie posting in your
name, merges and Dependabot updates to the same profiles, and give a repository that isn't listed
`contributor` rights until you record it. Guarded paths (`merge_asks`) leave merges of changes to
them, e.g. to your agents' hooks and rules, to one person, whatever else the profile allows.
In `owner-sole` repositories, unless the entry says otherwise, Dependabot updates merge on green CI
for patch and minor bumps; major and GitHub Actions bumps need a read of their release notes first.

Rights don't change between sessions. Pick the permission mode in your user settings (e.g.
`"defaultMode": "auto"`); the gate can only add `ask` and `deny` on top of it.

!!! warning "The rules need a base deny list"

    The gate covers pushes and merges only. Before you allow `Bash(gh api *)` or switch to the
    mode `auto`, add the [base settings](#base-settings) below to your user settings.

## Base settings

[`templates/settings.example.json`](https://github.com/uniqueg/lloping-llama/blob/main/templates/settings.example.json)
is a safe starting point for the `permissions` of your user settings (`~/.claude/settings.json`).
You find it in your clone of the kit, in the installed plugin
(`<config dir>/plugins/marketplaces/lloping-llama/templates/`), or on GitHub. It holds only
generic rules. It denies:

- `gh auth`, `gh secret`, `gh alias`, `gh gist`, `gh ssh-key`, `gh gpg-key`,
  `gh repo deploy-key`, `gh repo edit/delete`, `gh release create/delete/delete-asset/upload`;
- `gh api` calls with `merge`, `delete`, `protection`, `ruleset` (any case of the first
  letter), `DELETE`, `collaborators`, `secrets`, `hooks`, `environments`, `force`,
  `visibility`, `archived`, `/keys`, `_keys`, `--input`, `query=@` (GraphQL from a file),
  `$(` or a backtick, or `=@` file paths in home folders, `/etc`, `/root`, `/proc`, `~`,
  `$HOME`, relative paths starting with `.`, or `.env` files (`=@/tmp/…`, `=@$TMPDIR/…` and plain
  relative paths stay open); `gh` body files (`--body-file`, `-F`) from the same folders;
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
