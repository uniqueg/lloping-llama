# Profile gate

`profile-gate` is a `PreToolUse` hook for the Bash tool. It applies the repository profiles of your
overlay's `profiles.yaml` (see [Profiles](profiles.md)) to `gh` and `git` commands: before a command
runs, it finds the actions that change a GitHub repository, works out which repository each one
targets and answers `deny` or `ask` where the profile doesn't allow the action, or where a merge
touches [guarded paths](#guarded-paths).

It never answers `allow`. An action the profile allows is left to your other permission rules
(settings, auto mode, your global rules), so the gate can only add restrictions.

## Turn it on

The plugin registers the hook (`hooks/hooks.json`); it does nothing until you point it at your
profiles file. Set the variable in your user settings (`~/.claude/settings.json`):

```json
{
  "env": {
    "LLOPING_LLAMA_PROFILES": "~/overlay/profiles.yaml"
  }
}
```

The hook needs `python3` with PyYAML, or [uv](https://docs.astral.sh/uv/), which fetches PyYAML on
the first run. Without either, it asks before every gated action and says why; without `python3`,
it asks before every Bash command. Claude Code lets a command through when a hook times out, so warm
uv's cache once, e.g. `uv run --no-project --script hooks/profile_gate.py </dev/null` in the plugin
folder.

Without the plugin, register the script yourself, next to the `env` entry above:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "bash /path/to/lloping-llama/hooks/profile-gate",
            "timeout": 60
          }
        ]
      }
    ]
  }
}
```

## What it checks

```text
Action  Commands
------  -------------------------------------------------------------------------------
push    git push (and git aliases that run it); gh api calls that create, update or
        delete refs (git/refs), rename branches, update a PR branch, or write contents
merge   gh pr merge (also --auto); gh api PUT pulls/<n>/merge and POST merges
```

Everything else passes: other `git` and `gh` commands, reads through `gh api`, and commands without
`git` or `gh`. GraphQL calls (`gh api graphql`) that run a merging or ref-changing mutation (e.g.
`mergePullRequest`, `createRef`), in a `query` field or an `--input` file, always ask, because
they name their target by node ID. So do gated calls to `repositories/<id>/...` routes.

## Verdicts

```text
Profile                    push                         merge
-------------------------  ---------------------------  ------------------------------------------
owner-sole                 -                            -
owner-blessed-maintainer   -                            ask: involve <maintainer>
owner-shared               -                            ask: needs consensus with <co_owners>
maintainer                 -                            ask: ask <owner>
developer                  -                            ask: ask <owner>
contributor                deny: push to your fork      deny: the maintainers merge
merge_asks (any profile)   -                            ask: <who> merges guarded paths
unknown repository         ask once per session: record its profile in profiles.yaml
```

`-` means no objection; a force push is denied in every profile (see "Force pushes"). Where a
command holds several gated actions, the strictest verdict counts (`deny` over `ask`), with the
reasons of all actions that led to it. `unknown: deny` in `profiles.yaml` denies gated actions on
unknown repositories instead of asking.

### Allowing an action

`allowed_actions` lifts the verdict for the listed actions (`push`, `merge`), either for one
repository or for every repository of a profile:

```yaml
profiles:
  developer:
    allowed_actions: [merge]     # all developer repositories
repositories:
  - match: other-org/example-service
    profile: maintainer
    owner: carol
    responsibilities: [CI and release workflows, merges]
    allowed_actions: [merge]     # this repository only
```

`responsibilities` is free text for agents and people; the gate reads only `allowed_actions` and
`merge_asks`.

### Guarded paths

`merge_asks` names paths whose changes only one person merges, e.g. the hooks and rules that say
what agents may do. A merge of a PR that touches one of them asks, in every profile: also in
`owner-sole` repositories and where `allowed_actions` lists `merge`. A `deny` of the profile stays a
`deny`.

```yaml
repositories:
  - match: you/agent-kit
    profile: owner-sole
    merge_asks:
      who: you                   # GitHub login, named in the prompt (default: the entry's
                                 # owner or maintainer, else "the owner")
      paths: [hooks/, rules/, "settings/**/*.json", profiles.yaml]
```

Patterns are relative to the repository root, without a leading `/`. A pattern matches the path
itself and, if it names a folder, everything below it (`hooks`, `hooks/` and `hooks/**` alike); `*`
and `?` match within one folder, `**` across folders (`a/**/b` also matches `a/b`). The gate lists
the PR's files with `gh api repos/<owner>/<repo>/pulls/<n>/files` (with `--hostname` for a GitHub
instance other than github.com), so it needs an authenticated `gh` for these repositories; a
renamed file counts under its old and its new name. All lists of one command share 40 seconds,
below the hook's timeout.

It asks without listing the files when it can't tell the PR (`gh pr merge` without a number or PR
URL, a branch merge through `POST merges`), for auto-merges (`gh pr merge --auto`), whose PR may
change before it merges, when the same command also pushes or changes a PR's base (`gh pr edit
--base`, `gh api -X PATCH .../pulls/<n> -f base=...`), when the list fails or runs out of time, and
at 3000 listed names (GitHub lists no more files; old names of renamed files count too).

The prompt goes to whoever runs the session; answer it only as the person `who` names. Guarded
paths gate merges only: pushes to the default branch bypass them, so protect that branch with a
ruleset. Changes from another session between the file list and the merge, and base changes through
GraphQL (`updatePullRequest`), aren't seen; pass `--match-head-commit <sha>` to `gh pr merge` to pin
the merge to the commit you checked, and merge in a command of its own.

### Unknown repositories

A repository without a matching entry gets one `ask` per session, with a message to record its
profile. Later gated actions on it in the same session pass to your other permission rules. The
sessions asked are kept in `profile-gate-asked.json` under `$LLOPING_LLAMA_STATE_DIR`, else
`$CLAUDE_PLUGIN_DATA`, else `$XDG_STATE_HOME/lloping-llama` (default `~/.local/state`).

## How it finds the repository

```text
Command        Repository
-------------  -----------------------------------------------------------------------------
git push       the push URLs of the remote named in the command (or --repo), else of the
               branch's pushRemote, remote.pushDefault, the branch's remote or origin;
               a URL in the command is used directly; local paths pass
gh pr merge    --repo/-R and the repository in a PR URL (both count), else GH_REPO, else the
               remote marked by gh repo set-default, else all remotes (the strictest one counts)
gh api         repos/<owner>/<repo>/... in the endpoint; {owner}/{repo} as for gh pr merge
```

`git -C <dir>`, `-c`, `--git-dir` and `--work-tree` are honoured, and so is `cd <dir>` earlier in
the same command (not out of a subshell); after `popd` the directory counts as unknown. Variables
assigned or exported earlier in the same command (`S=/tmp/x; git -C $S/work push`) are expanded,
also from the hook's environment. A variable counts as unknown when it is set by `for`, `read`,
`unset` or a command substitution, or where the assignment may not run in the command's own shell:
after `&&` or `||`, in a pipeline, a subshell, a conditional or a loop. A remote added with
`git remote add` (or changed with `set-url`) earlier in the same command counts next to the URLs
git reports, e.g. in a repository the command creates. A `git config` that writes `remote.*` or
`url.*` keys before a push makes the push ask, and so does a git alias set earlier in the same
command. Remotes whose URLs are local paths are nothing to gate. Names are matched
case-insensitively as `owner/repo`; remotes outside github.com as `host/owner/repo`,
and, if that has no entry, as `owner/repo`, so that SSH host aliases for GitHub (e.g.
`github-work:owner/repo`) get the repository's profile.

Where the gate can't tell the target of a gated action (an unknown remote, `cd -`, a directory that
doesn't exist yet, unbalanced quotes), it asks.

## Force pushes

A `git push` that may overwrite remote history is denied in every profile, `owner-sole` included:
`--force`, `-f` (also in a cluster such as `-fu`), `--force-with-lease`, `--force-if-includes`,
`--mirror` (also abbreviated, e.g. `--forc`), refspecs that start with `+`, and settings with the
same effect (`remote.<name>.push=+...`, `remote.<name>.mirror`; given with `-c` or stored in the
repository's config), also through `git -C <dir>` and git aliases. The deny names the rule
("never force-push"). Push options (`-o <option>`) never count as force. A push argument the gate
can't expand (a variable it doesn't know, a command substitution, `$'...'`, a brace expansion) may
turn into a force push, so such a push asks. Pushes to local paths are not gated. Deleting a branch
(`git push origin :x`, `--delete`) isn't a force push and is left to rulesets. This backs up the
force-push deny rules of your settings, which match only the command forms they spell out.

## Limits

The gate guards against mistakes, not against a determined adversary. It reads the shell syntax that
agents write: chains (`&&`, `||`, `;`, `|`, newlines), subshells, command and process substitution
(also in double quotes), loops and conditionals (`do`, `then`, `{`, `!`, fish's `and`/`or`),
`VAR=value` prefixes, wrappers such as `env`, `sudo`, `timeout` and `command`, `bash -c`, `eval`,
redirections and git aliases. It does not see through scripts in files, functions, `xargs` input
or gh aliases (`gh alias set`); variables assigned in a `{ ...; }` group or a function body count
as set. A quoted argument made only of operator characters (e.g. `-o ";"`) splits the command
there.

Here-document bodies are data (a PR body, a Python script), so they are taken out before the
command is read: their words neither make it unparsable nor count as commands. Two exceptions: when
a shell without `-c`, `source`, `.`, `eval` or `xargs` stands anywhere in the operator's line
(`bash <<EOF 2>&1`, `cat <<EOF | sh`), or the line goes on after the body (it ends in `|`, `&&`,
`||` or a backslash), the body is checked as commands; and command substitutions in a
body with an unquoted delimiter (`<<EOF`) are checked, because they run. A `<<` in a comment or in
arithmetic (`$((1<<2))`) is no here-document. A delimiter that isn't a plain word, one that goes on
past the quotes (`<<E"OF"`), or a missing delimiter line leaves the command as it is. Backquotes and
`$(...)` inside single quotes (also `$'...'`) are text, not substitutions.

## Development

The hook is `hooks/profile-gate` (a Bash wrapper that picks the interpreter) and
`hooks/profile_gate.py`. Its tests (`tests/hooks/`) use local git repositories and never call `gh`.
See [Contributing](contributing.md) for the checks.
