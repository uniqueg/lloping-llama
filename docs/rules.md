# Rules

The kit ships the generic part of a set of global agent rules. It is not a plugin component:
Claude Code doesn't load it by itself, so you import it from your user memory file.

## Global rules

`rules/global.md` holds rules that apply to every project: profiles (who may do what where), hard
limits (sensitive data, secrets, default branches, posting in your name), how agents report, how
they work with you, conventions for Python, GitHub Actions and GitLab, delegation to subagents,
issues and PRs, release notes, releases, the coding workflow and learnings. One rule per line, so a
diff shows exactly which rule changed.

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
It holds only generic rules:

- `deny`: `gh auth`, `gh secret`, `gh alias`, `gh repo edit/delete`,
  `gh release create/delete/delete-asset/upload`; risky `gh api` calls (patterns with `merge`,
  `delete`, `DELETE`, `protection`, `rulesets`, `collaborators`, `secrets`, `hooks`,
  `environments`, `--input`, and `=@` file paths in home folders, `/etc`, `/root`, `~`, `$…` or
  relative paths starting with `.`; `=@/tmp/…` and plain relative paths stay open); force-pushes
  (`--force` and its abbreviations, `-f` alone or bundled, `+refspec`, `--mirror`), also behind
  `git -C <dir>`; git options that make git run a program (`-c`, `--config`, `--exec-path`,
  `--upload-pack`, `--receive-pack`, `--template`, `--separate-git-dir`, `sshCommand`) and
  writes to the global, system or another file's git config; reading your secret files (SSH and
  GPG keys, gh, glab, AWS, Kubernetes and Docker credentials, `.netrc`, `.git-credentials`, and
  `.env` and `.env.*` files anywhere, `.env.example` included). A `Read` deny also blocks edits
  of the same path.
- `ask`: edits to your agent config, in `~/.claude/` (settings, `CLAUDE.md`, agents, hooks,
  skills, commands, rules, output styles) and in projects (`CLAUDE.md`, `CLAUDE.local.md`,
  `AGENTS.md`, `.mcp.json`, `.claude/` settings, agents, hooks, skills, commands, rules); git clone
  options and subcommands that run programs (`-c`, `-u`, `--upload-pack`, `--config`,
  `--template`, `--reference`, `--recurse-submodules`, `--separate-git-dir`, `--bundle-uri`,
  `ext::` URLs, `rebase --exec`, `bisect run`, `difftool`, `mergetool`, `filter-branch`,
  `submodule foreach`). Memory and plan files, and ordinary project files, don't ask.
- `allow`: read-only `gh` commands (`issue view/list`, `pr view/list/diff/checks`,
  `run list/view`, `release list/view`, `repo view`).

Merge the three lists into your own `permissions` (deny wins over ask, ask over allow), and set
the permission mode yourself. Adjust these before you copy:

- If you use another config directory (`CLAUDE_CONFIG_DIR`), replace `~/.claude/` in the `ask`
  rules with it.
- Add the paths of your own secret files (e.g. a notification token) to the `Read` denies, and
  your agent setup's folders (e.g. a clone of your overlay) to the `Edit` asks.
- Bash rules match the command text Claude writes, not the program: `sh -c 'git push -f'` or
  `/usr/bin/gh auth token` get past them. They catch the usual forms; the
  [sandbox](https://code.claude.com/docs/en/sandboxing) and the kit's hooks are the boundary.

CI checks the file (`tests/test_settings_example.py`): valid JSON, every rule has the documented
shape of a Claude Code permission rule, the denies stop sample risky commands and secret paths,
and no ask or deny rule stops a corpus of ordinary agent commands (`git clone -q`, `--depth 1`,
pipes, `git push -u origin HEAD`, `gh api` reads and replies). Extend the corpus when you add a
rule.

## Reporting and output style

The rules don't prescribe how much Claude says in the terminal: it reports as usual. Set the
verbosity with `/config` (output style), e.g. the kit's `Terse` style.
