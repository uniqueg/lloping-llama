# Profile gate

`profile-gate` is a `PreToolUse` hook for the Bash tool. It applies the repository profiles of your
overlay's `profiles.yaml` (see [Profiles](profiles.md)) to `gh`, `glab` and `git` commands: before a
command runs, it finds the actions that change a GitHub or GitLab repository, works out which
repository each one targets and answers `deny` or `ask` where the profile doesn't allow the action,
or where a merge touches [guarded paths](#guarded-paths). See [GitLab](#gitlab) for `glab` and
GitLab remotes.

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
        delete refs (git/refs), rename branches, update a PR branch, or write contents;
        glab mr create with --push, --fill (unless --push=false) or
        --create-source-branch; glab mr rebase; glab mr for; glab api calls that create
        or delete branches or tags, write files, commits or a changelog, create a
        release (and its tag), or rebase an MR
merge   gh pr merge (also --auto); gh api PUT pulls/<n>/merge and POST merges;
        glab mr merge (and its alias accept); glab mr create --auto-merge;
        glab api PUT merge_requests/<n>/merge and POST merge_trains/merge_requests/<n>
```

Everything else passes: other `git`, `gh` and `glab` commands, reads through `gh api` and
`glab api`, and commands without `git`, `gh` or `glab`. GraphQL calls (`gh api graphql`) that run a
merging or ref-changing mutation (e.g. `mergePullRequest`, `createRef`), in a `query` field or an
`--input` file, always ask, because they name their target by node ID. So do gated calls to
`repositories/<id>/...` routes.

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
case-insensitively as `owner/repo`; remotes outside github.com as `host/path` (see
[GitLab](#gitlab) for hosts without entries and SSH host aliases for GitHub, e.g.
`github-work:owner/repo`).

Where the gate can't tell the target of a gated action (an unknown remote, `cd -`, a directory that
doesn't exist yet, unbalanced quotes), it asks.

## GitLab

The gate treats GitLab like GitHub: the same profiles, verdicts and force-push rule apply. GitLab
repositories are named with their host, as `host/path` in `profiles.yaml`, e.g.
`gitlab.example.org/group/project` or, with subgroups, `gitlab.example.org/group/sub/project`
(`*` matches within one part, as for GitHub names).

```text
Command               Repository
--------------------  ---------------------------------------------------------------------
git push              the remote's push URLs, as for GitHub; GitLab paths may have subgroups
glab mr merge,        --repo/-R (a URL, a git URL or a path) and the project of an MR URL
glab mr rebase,       (both count), else every remote of the working directory (the
glab mr for           strictest one counts)
glab mr create        pushes: --head, else --repo and the working directory's remotes;
                      --auto-merge: as glab mr merge
glab api              projects/<id>/... in the endpoint (also after a URL and api/v4/, e.g.
                      https://host/gitlab/api/v4/projects/...): a URL-encoded path
                      (group%2Fproject) on the host of --hostname or the endpoint's URL;
                      :id, :fullpath and the other built-in placeholders as glab mr merge
                      without --repo
```

A project path without a host (`-R group/project`, `projects/group%2Fproject`) gets the host
from `GITLAB_HOST` (or `GITLAB_URI`, `GITLAB_URL`, `GL_HOST`), else from the working directory's
remotes outside github.com (not SSH aliases of github.com), else `gitlab.com`; glab's own
configuration (`glab config set host`) isn't read. A three-part `-R` value whose first part has a
dot also counts as `host/group/project`. Pass a full URL
(`-R https://gitlab.example.org/group/project`) to leave no doubt.

Hosts:

- A repository on a host that entries of `profiles.yaml` name, but without an entry of its own,
  is an unknown repository (see [Unknown repositories](#unknown-repositories)).
- A host that no entry names gets the `contributor` profile: pushes and merges are denied, with a
  message to record the repository. This also holds for other servers that a remote names (e.g.
  `ssh://server/srv/git/project.git`); only local paths pass.
- An SSH host alias of github.com (e.g. `github-work:owner/repo` with `HostName github.com` in your
  SSH configuration) is looked up as `owner/repo`. The gate asks `ssh -G <host>`, which reads the
  configuration without connecting.

Changed in 0.6.0: before, a remote on a host other than github.com without an entry of its own
was always looked up as `owner/repo`, and its path had to have exactly two parts (longer paths
passed as if local). Now hosts that no entry names get `contributor` rights, also GitHub Enterprise
and other servers, and `unknown: ask`/`deny` applies only to repositories on hosts that entries
name. SSH host aliases of github.com keep the GitHub profile only where `ssh` can resolve them;
record other hosts' repositories in `profiles.yaml`.

`glab mr merge` waits for the pipeline and merges when it passes unless `--auto-merge=false` is
given, so the gate treats it as an auto-merge (as `gh pr merge --auto`).

Limits on GitLab: a merge of a repository with [guarded paths](#guarded-paths) always asks, because
the gate can't list a merge request's files. GraphQL calls (`glab api graphql`, also to
`api/graphql` or a full URL) that hold a `mutation` always ask; an `--input` body is read as text
and, if it is JSON, decoded. A word of a gated glab command that the gate can't expand (an unknown
variable, a command substitution) asks, because it may turn into a flag, method, endpoint or
project; values of text options such as `--title` or `--description` don't count. A project
ID (`projects/123/...`), a custom placeholder (`--placeholder`) or a `--head` given as a project ID
can't be resolved, so the call asks. `glab mr create` without `--head` counts the push against
`--repo` and all remotes, so in a fork clone whose `upstream` remote is a `contributor` repository
it is denied; push with `git push` to your fork and pass `--push=false`. Not seen:
`glab mr update --target-branch` (base changes), `glab stack` (whose `sync` pushes the stack's
branches), `glab release`, `glab repo` commands and glab aliases (`glab alias set`); rely on your
permission settings and the project's protected branches for these.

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
or gh and glab aliases (`gh alias set`, `glab alias set`); variables assigned in a `{ ...; }` group
or a function body count as set. A quoted argument made only of operator characters (e.g. `-o ";"`)
splits the command there.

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
`hooks/profile_gate.py`. Its tests (`tests/hooks/`) use local git repositories and never call `gh`,
`glab` or `ssh`.
See [Contributing](contributing.md) for the checks.
