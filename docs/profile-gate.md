# Profile gate

`profile-gate` is a `PreToolUse` hook for the Bash tool. It applies the repository profiles of your
overlay's `profiles.yaml` (see [Profiles](profiles.md)) to `gh`, `glab` and `git` commands: before a
command runs, it finds the actions that change a GitHub or GitLab repository, works out which
repository each one targets and answers `deny` or `ask` where the profile doesn't allow the action,
or where a merge touches [guarded paths](#guarded-paths). In every profile it also denies the `gh
api` calls agents never make: merges, deletes, writes of settings, secrets, access, keys and
webhooks, new and published releases, deployment approvals, GraphQL mutations outside an allow-list,
and body files outside a few folders (see [Hard denies](#hard-denies)), and it denies or asks before
git options that run a program, change configuration that applies elsewhere, force a push or write
outside the allowed folders (see [Git options](#git-options)). Three [guards](#guards) deny slips
that cost other sessions their work or reach the wrong cluster: deletes of the shared temporary
folder as a whole, cluster tools in subagents without a kubeconfig of their own, and `gh` writes
whose body file is missing or blank. See [GitLab](#gitlab) for `glab` and GitLab remotes.

It never reads an entry's `workflow` ([workflow tiers](profiles.md#workflow-tiers)): that setting
changes no verdict, whatever its value.

It never answers `allow`. An action the profile allows is left to your other permission rules
(settings, auto mode, your global rules), so the gate can only add restrictions.

## Threat model

The gate stops well-meaning agents from pushing or merging to protected branches, or in
repositories whose profile doesn't allow it, by mistake. It is no defence against deliberate
obfuscation: a command built to hide a push (a name assembled at run time, a variable that holds
more path parts than it seems to) can get past any reader of shell text; rulesets and branch
protection are the defence there (see [Limits](#limits)). Every `ask` blocks the whole session
until someone answers, so the gate denies where it is certain and asks only where a command that
agents really write may do a gated action it can't rule out. Forms that only obfuscation produces
get no new asks. The same holds for its checks of git options (see [Git options](#git-options)):
they catch the options an agent may pass by mistake, as git reads them, not hidden ones.

## Turn it on

The plugin registers the hook (`hooks/hooks.json`); it does nothing until you point it at your
profiles file. Set the variable in your user settings (`~/.claude/settings.json`):

```json
{
  "env": {
    "LLOPING_LLAMA_PROFILES": "~/overlay/profiles.yaml",
    "PROFILE_GATE_FILE_ROOTS": "~/agent-clones",
    "PROFILE_GATE_WRITE_ROOTS": "~/agent-clones"
  }
}
```

`PROFILE_GATE_FILE_ROOTS` is optional: it names the folders, besides Claude Code's temporary
folder, that `gh api` body files may come from (see [Hard denies](#hard-denies)). Set it to the
folder of your agents' clones if they keep reply files there. `PROFILE_GATE_WRITE_ROOTS`, also
optional, names the folders that git may write to without asking, besides the project and the
temporary folders (see [Git options](#git-options)); set it to the folders your sandbox lets agents
write to, e.g. `~/agent-clones`.

The hook needs `python3` with PyYAML, or [uv](https://docs.astral.sh/uv/), which fetches PyYAML on
the first run. Without either, it asks before every gated action and says why; without `python3`,
it asks before every Bash command. A first download that takes too long makes the hook ask or block
(see [When the gate fails](#when-the-gate-fails)), so warm uv's cache once, e.g. `uv run --no-project
--script hooks/profile_gate.py </dev/null` in the plugin folder.

Without the plugin, register the script yourself, next to the `env` entry above. Keep the
`hooks/` folder whole: `profile_gate.py` imports its parts (`profile_gate_*.py`) from the folder it
runs from (the wrapper unsets `PYTHONSAFEPATH`, which would keep that folder off `sys.path`); if
one is missing, the hook fails and asks before every Bash command.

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
            "timeout": 60,
            "onFailure": "block"
          }
        ]
      }
    ]
  }
}
```

### When the gate fails

Without `LLOPING_LLAMA_PROFILES`, the hook checks nothing and says nothing. That is by design, since
the plugin also serves users without an overlay, but a variable that gets lost (a typo in the
settings) turns the gate off silently. With the variable set, a broken gate lets no command through:

```text
What fails                                     What happens
---------------------------------------------  -----------------------------------------------
the Python part: an error, a crash, more than  the wrapper asks before the command ("the hook
45 seconds, or output that isn't a whole       failed to run")
decision
the wrapper: missing, killed, can't start, or  Claude Code blocks the command, for users
over the hook's timeout (60 seconds)           without the variable too
```

The second row needs [`"onFailure": "block"`](https://code.claude.com/docs/en/hooks) on the hook
entry and Claude Code 2.1.295 or later; with 2.1.290, the setting had no effect and the command ran.
This was tested on Linux only. A check normally takes well under a second; the 45 seconds are for
slow GitHub lookups and uv's first download.

If the gate stops every command, Claude can't repair it through the Bash tool. Its file tools still
work, and so does your own terminal, where no hook runs:

1. Read the reason: it often names what failed. To see more, run the hook by hand in the plugin
   folder; it prints nothing if it works:

   ```sh
   echo '{"tool_name":"Bash","tool_input":{"command":"ls"}}' |
     LLOPING_LLAMA_PROFILES=~/overlay/profiles.yaml bash hooks/profile-gate
   ```

2. Repair the plugin folder: update or reinstall the plugin, or, if you load it from a checkout,
   check out the last commit that worked. The scripts are read anew for every command; after a
   change of `hooks.json`, run `/reload-plugins` or start a new session.
3. If that takes longer, turn off only the gate: take `LLOPING_LLAMA_PROFILES` out of your settings
   and start a new session (this needs a wrapper that starts). Or turn off the whole plugin, its
   other guards included: `claude plugin disable lloping-llama`. Until you turn it on again, only
   your permission rules hold.

Changed after 0.17.1 ([#193](https://github.com/uniqueg/lloping-llama/issues/193)): before, a gate
that timed out, was killed or couldn't start let the command through, and so did a decision that was
cut off.

## What it checks

```text
Action  Commands
------  -------------------------------------------------------------------------------
push    git push (and git aliases that run it); gh api calls that create or update
        refs (git/refs), rename branches, update a PR branch, edit a release, or write
        contents;
        glab mr create with --push, --fill (unless --push=false) or
        --create-source-branch; glab mr rebase; glab mr for; glab release create;
        glab stack sync; glab api calls that create or delete branches or tags, write
        files, commits or a changelog, create a release (and its tag), or rebase an MR
merge   gh pr merge (also --auto);
        glab mr merge (and its alias accept); glab mr create --auto-merge;
        glab api PUT merge_requests/<n>/merge and POST merge_trains/merge_requests/<n>
deny    gh api merges, deletes, and writes of settings, secrets, access, keys and
        webhooks, of routes with such a word that the gate doesn't know, of new or
        published releases and their files, and of deployment approvals; GraphQL
        mutations outside an allow-list; body files outside the allowed folders
        (see Hard denies)
git     git options that run a program, change configuration elsewhere, force a push
        or write outside the allowed folders (see Git options)
guard   rm, find -delete and xargs rm of the shared temporary folder as a whole;
        kubectl, helm, oc and k3d calls that can reach a cluster, in subagents,
        without a kubeconfig of their own; gh issue|pr create|edit|comment and
        gh api with a missing or blank body file (see Guards)
```

Everything else passes: other `git`, `gh` and `glab` commands, reads through `gh api` (with body
files only from the allowed folders, see [Hard denies](#hard-denies)) and `glab api`, and
commands without `git`, `gh` or `glab` (apart from the [guards](#guards)). Names and other
words are read as the shell joins them:
with quotes and backslashes removed (`g""it`, `g\it`), line continuations joined (outside
single quotes and comments), ANSI-C strings decoded (`$'\x67it'`, also in `trap` and `bash -c`
strings, substitutions and refspecs), bash's `$"..."` read as a double-quoted string, and zsh's
`=git` (git's path) read as `git`. Only escapes that bash and zsh decode alike are read in `$'...'`:
`\a`, `\b`, `\e`, `\E`, `\f`, `\n`, `\r`, `\t`, `\v`, `\\`, `\'`, `\"`, `\?`, `\x` with one or two
hex digits and octal `\N` to `\NNN` (not NUL, at most `\377`); any other escape (an unknown letter
such as `\m`, `\x` without a digit, `\x{6d}`, `\c`, `\u`, `\U`, `\N{...}`) or a NUL makes the
command unreadable where it may push, so it asks. Outside `$'...'`, a backslash only quotes the next
character (`\t` is `t`). See [Commands it can't tell](#commands-it-cant-tell) for programs and subcommands in variables.
A command word with a brace expansion (`{git,push} origin main`) asks. One
with a glob character or a `${` the gate doesn't read (`/usr/bin/gi[t] push`, `${:-git} push`) asks
where an argument may be a gated verb: `push`, `merge`, `api`, `mr`, `edit` after `pr`, a glob that
matches one (`m?rge`), a brace expansion or a `${...}` that names one; a word that only holds one
doesn't count (`"${VENV}/bin/python" -m pytest tests/api` passes). A brace expansion or glob in a
`git`, `gh` or `glab` word up to the subcommand asks (`git {push,origin} main`, `git pu?h`, `gh
{pr,merge} 1`). A `gh api` or `glab api` read passes, also if its endpoint isn't known (but see
[Calls it can't read](#calls-it-cant-read)): a call without `-X`/`--method` (or with `GET`) and
without `-f`, `-F`, `--field`, `--raw-field`, `--input` (or glab's `--form`) is a GET, and no gated
route takes GET. A write with a word the gate can't expand (an unknown variable, a command
substitution) in the endpoint, the method or another option that isn't text asks only if the
endpoint may be a gated route: each unexpanded part counts as one path part of any value
(`repos/$R/issues/$N/comments` can't be one, `repos/$R/pulls/$N/merge` can), one in the repository
part or at the start of the endpoint may also stand for the whole repository part (`repos/$R/...`
with `R=owner/repo`, `$R/pulls/1/merge` with `R=repos/owner/repo`), and a write whose whole endpoint
is unexpanded asks. Unexpanded parts before a known start of a route (`$API/repos/o/r/...`) may be
the server's address, so the endpoint is checked without them, too, and the strictest answer counts.
A write that GitHub has no route for asks as well, since the last variable must then hold more path
parts: `PUT repos/o/r/pulls/$N` and any write to `repos/o/r/branches/$B` (`PATCH .../pulls/$N` edits
a PR and passes).
A call that names several methods is checked for each of them. An unquoted `$(...)` or backquotes
inside a word (`gh api repos/o/r/pulls/$(gh pr view --json number -q .number)/merge -X PUT`) hide
the rest of the call from the gate, the method
included: such a call counts as a write of unknown method whose endpoint may go on after the
substitution, so it asks where a gated route may start there (`pulls/...`, `git/refs/...`) and
passes elsewhere (`issues/$(cat n)/comments`). The same holds for a substitution in a field value
(`-f sha=$(git rev-parse HEAD) -X PUT` on `pulls/5/merge` asks), and for a quoted value that ends in
`$` (`-f x='5$'`), which the gate can't tell from one. So replies typed by hand (`gh api
repos/$R/pulls/$N/comments/$ID/replies -F body=@/tmp/claude-<uid>/reply.md`, with the body file in
an allowed folder; agents use `pr-reply` for review threads, which the gate doesn't see), comments
and issue edits through variables pass. Values of fields (`-f`, `-F`), headers, `--jq` and
`--template` don't count (for `glab`, see [GitLab](#gitlab)), except the fields and bodies that name
a branch in the branch writes listed under [API writes](#api-writes) (`ref`, `branch`, `base`,
`new_name`); there, an unexpanded field name in any field asks too. A `gh api` write also asks when
the shell may expand a brace expansion in a word other than a field value, header, `--jq` or
template (`-X{PATCH,PATCH}`, `--input {a,b}.json`, a positional `{-fbranch=main,-fx=y}`), or a glob
in the method (`-X PU?`). GraphQL calls (`gh api graphql`) that run a ref-changing mutation (e.g.
`createRef`, `createLinkedBranch`, `updatePullRequestBranch`), in a `query` field or an `--input`
file, always ask, because they name their target by node ID; merging ones (`mergePullRequest`,
`enqueuePullRequest`, ...) and other mutations outside the allow-list are denied (see [Hard
denies](#hard-denies)). A JSON body is decoded, and `\uXXXX` escapes are decoded in bodies that
aren't strict JSON too, so escapes don't hide a name. `updatePullRequest` asks when it sets
`baseRefName`, a change of the PR's base. So does a `query` the gate can't read: `query="$(cat f)"`
(also in backquotes, quoted or not, or as `${ cat f; }`), `query="$Q"` with a `Q` it doesn't know,
`-F query=@-`, a file that doesn't exist, isn't a regular file (`/dev/stdin`, a FIFO) or is larger
than 1 MB, a query of unknown variables alone (`-f query="$A$B"`), a field whose name isn't expanded
such as `-f "$F"` (for `glab api graphql` too), and a
GraphQL URL with a query string (`graphql?query=...`), which may carry the query itself; GraphQL
variables such as `$id` are fine. A `PATCH pulls/<n>` with a field whose name isn't expanded, or
with an `--input` body that sets `base` or isn't a JSON object in a regular file the gate can read
(`-`, `/dev/stdin`), counts as a change of the PR's base (see [Guarded paths](#guarded-paths)).
Gated calls to `repositories/<id>/...` routes ask. Options before the subcommand (`gh pr -R x
merge`, `glab mr --yes=true merge`) and `-R` at the end of a short-flag cluster (`gh pr merge -dR
x`) are read as gh and glab read them. A `-h` or `--help` before `--` that isn't an option's value
(`git push --help`, `glab mr merge --help`) only prints help: the gate looks up no target.

`gh api` endpoints are matched as GitHub may route them: with or without a leading or trailing
slash, with repeated slashes, `.` parts, a query string or a fragment, as a full URL (any host,
any case of the scheme), with GitHub Enterprise Server's `api/v3/` prefix, and in any case
(`Pulls/1/MERGE`). Since the gate can't know whether GitHub resolves `..` parts and decodes
percent escapes (`m%65rge`, `%2e%2e`) before routing, it checks the endpoint as given, with `..`
resolved and percent-decoded, and the strictest reading counts. GraphQL is recognised at every
spelling: `graphql`, `/graphql/`, `api/graphql` (GitHub Enterprise Server) and full URLs; the REST
checks still apply to an endpoint that ends in `graphql`, e.g. a file of that name. Such a call's
fields and `--input` body are checked as a GraphQL query too, so a write to a file named
`graphql` whose body names a gated mutation, or comes from stdin or a missing file, asks.
`gh release create` isn't gated, although it may create a tag; through `gh api`, creating or
publishing a release is denied (see [Hard denies](#hard-denies)), and other edits of one
(`PATCH releases/<id>`, e.g. its notes) go by the profile.

Changed in 0.6.5: before, `gh api` endpoints with a trailing or repeated slash
(`repos/o/r/pulls/1/merge/`), a fragment, `.`/`..` parts, percent escapes or another case, and
GraphQL sent to `/graphql`, `api/graphql`, a GitHub Enterprise Server URL or with the query in the
URL passed unchecked; so did `gh api` calls with a method, endpoint or GraphQL field name the gate
couldn't expand (also `glab api graphql` field names), GraphQL bodies that spelled a mutation with
escapes, query files larger than 1 MB (only their start was read) or read from `/dev/stdin` (the
hook found it empty; a FIFO blocked the hook), a PR base change through `--input` or
`updatePullRequest(baseRefName:)`, the mutations `enqueuePullRequest`, `updatePullRequestBranch`,
`revertPullRequest` and `createLinkedBranch`, `POST merge-upstream`, `POST releases` and
`PATCH releases/<id>`, and `glab api` writes to a file named `graphql`.

Changed in 0.17.1: before, a query in quoted backquotes (``query="`cat f`"``) passed unread.

Changed in 0.8.1: before, a `gh api` or `glab api` call with any unexpanded word asked, reads
included; reads pass now, and writes ask only where the endpoint may be a gated route. A value
that ends in `$`, even a quoted one (`-f x='5$'`), counts as cut by a substitution, so a gated
route asks for any method (it passed before). A gated
call whose endpoint was cut by backquotes (`` pulls/`cat n`/merge ``) passed; it asks now. A `$(...)`
or backquoted substitution in double quotes didn't have quotes of its own, so `echo "$(gh api x
--jq '"\(.a)#\(.b)"')"` couldn't be read, a gated command in such a substitution wasn't found, and
an `$'...'` string after it wasn't decoded; an escaped backquote or `$` started a substitution.
`--help` looked up a target.

### Calls it can't read

An API call the gate can't read with certainty asks, a read included, because an option hidden in it
could make it a write; a denial found in the same line still wins:

- Unquoted variables with a known value split at their spaces, as bash splits them, and quoted ones
  stay whole (`A="r --method=DELETE"; gh api repos/you/$A` is a delete). Where the split depends on
  the shell or on an unknown value (options in an unquoted variable, which zsh and fish don't split,
  empty values, `IFS`, `A+=...`), the call asks.
- So do arguments that may be several: arrays (`"${ARGS[@]}"`), `$@`, `$1` as the endpoint, a
  variable named for arguments (`$FLAGS`, `$API_OPTS`), `xargs` without `-I`, and an unknown second
  word after the endpoint. `gh api "$URL"` is a read and passes.
- A call that asks the server to take it for another method (an `X-HTTP-Method-Override` header, a
  `_method` field or query parameter) is denied.

### Commands it can't tell

If a value that the gate doesn't know decides what a `git`, `gh` or `glab` command does, it asks (in a
line that names one of the three). A value is known if the line surely sets it; one set after `&&` or `||`,
in an `if`, a `case` or a loop
over an unknown list, by `read`, `printf -v`, `V+=...` or a command substitution, or never, isn't, and
neither is an expansion such as `${V:-x}` or a function's or script's `$1` and `$@`:

```text
Form                        Asks if
--------------------------  -----------------------------------------------------------
git $V, gh $V, gh pr $V     the word stands where a gated subcommand may: after git, gh
                            and glab, and after gh pr, glab mr, glab release and glab
                            stack (gh issue $V passes)
$V push up main             the words after it make a gated command of git, gh or glab
$V 5                        the line may give V a value with git, gh or glab that these
                            words complete to a gated or unknown command (V='gh pr
                            merge' && $V 5); $RUN tests and G="git -C $D"; $G log pass
setsid git push up main     the gate doesn't know the program before the command, and
                            the command is a gated or an unknown one; not after commands
                            listed as taking only text or files (echo, grep, cp, ...)
```

`gh api` and `glab api` count as gated here, reads too (`setsid gh api user` asks).

The question only adds to the other checks, so it never replaces a denial. A variable with a known
value is read, but a wrapper in one isn't taken off: the command behind it counts as behind a program
the gate doesn't know (`V='timeout 60'; $V git push up main` asks). `--help` passes. A command in a
substitution (`V=log; x="$(git $V)"`) asks even if the line sets the value first, because
substitutions are checked before the line's values are known: write the subcommand out.

Changed in the first release after 0.17.1: before, such commands weren't recognised as gated ones and
passed, also those behind other programs (`setsid`, `flock`, `ssh host git push`, `mise run <task> --
gh api ...`) or a wrapper in a variable; and `PUT pulls/$N`, writes to `branches/$B` and
GraphQL queries made of several unknown variables passed.

## Hard denies

Some `gh api` calls are denied in every profile, whatever `profiles.yaml` says: agents never make
them through `gh api`. Merges go through `gh pr merge`, which the profile and [guarded
paths](#guarded-paths) check; settings, secrets, access, keys, webhooks, releases, deployment
approvals and deletes stay with the user. The reason names the call and what it changes.

```text
Calls                                           Denied
----------------------------------------------  ----------------------------------------------
-X DELETE (any endpoint)                        every delete: refs, contents, releases, ...
repos/<o>/<r>/pulls/<n>/merge, merge-async      merges and fork syncs
  (PUT), merges, merge-upstream (POST);
  agents/repos/<o>/<r>/pulls/<n>/agent-merge
repos/<o>/<r>, transfer (POST)                  repository settings, transfers
branches/<b>/protection/..., tags/protection,   branch and tag protection, rulesets
  rulesets
environments/<e>/...                            environments with their secrets and policies
actions|agents|dependabot|codespaces/           secrets and variables
  secrets|variables
actions/runs/<n>/pending_deployments,           approvals of waiting deployments
  deployment_protection_rule (POST)
app-manifests/<c>/conversions (POST)            an app's credentials
releases (POST); releases/<n> with              new and published releases, and their files
  draft or make_latest; releases/<n>/assets
  (POST), releases/assets/<n>
actions/permissions/...,                        Actions permissions, runner tokens, OIDC
  actions/runners/registration-token,             claims
  actions/runners/remove-token,
  actions/oidc/customization/<claim>
collaborators/<u>, invitations/<id>             repository access
hooks/...                                       webhooks (create, edit, test, redeliver)
keys (POST)                                     deploy keys
vulnerability-alerts, automated-security-fixes, security settings
  private-vulnerability-reporting,
  code-scanning/default-setup,
  code-quality/setup, immutable-releases,
  secret-scanning/push-protection-bypasses,
  actions/workflows/<w>/enable, disable
orgs/<o>; orgs/<o>/hooks, rulesets,             organisation settings, access, secrets and
  members, memberships, teams, invitations,       webhooks
  outside_collaborators, secrets, variables
  (and their repository grants), Actions
  permissions and runner tokens,
  security-managers, organization-roles,
  personal-access-tokens and their requests
teams/<id>/...                                  team access
user/keys, user/gpg_keys, user/ssh_signing_keys your keys and Codespaces secrets
  user/codespaces/secrets
user/memberships/orgs/<o>,                      invitations you would accept
  user/repository_invitations/<n>
```

The `orgs/<o>` routes count below `organizations/<id>` and `enterprises/<e>`, too, and branch names
may hold slashes (`branches/feat/x/protection`).

Repository routes count below `repos/<owner>/<repo>/` and `repositories/<id>/`, in every spelling
listed under [What it checks](#what-it-checks); reads of all of them pass (body files are checked
on reads too, see below).

A write (`POST`, `PUT` or `PATCH`) to a route that isn't in the table is denied, too, if a part of
the route has a word that stands for a merge, protection, secrets, variables, access, policies,
properties, webhooks, keys, settings or deletes (`merge`, `protect`, `secret`, `hook`, `collaborat`,
`polic`, ...), so that routes GitHub adds later don't pass unseen; where the endpoint has unexpanded
parts, it asks. Names that users choose don't count: the owner and repository, files below
`contents`, labels, refs, the branch of a rename and the workflow's name (`PUT
repos/o/r/contents/hooks/x.py`, `POST repos/o/merge-tool/issues`), except where a variable hides the
start of the repository part (`$API/o/merge-tool/issues` asks). Resolving a secret-scanning alert is
denied, too. If such a denial hits everyday work, open an issue; in the kit, `NAMED` in
`hooks/profile_gate_api.py` holds the routes that end in a chosen name.

An edit of a release (`releases/<n>`) asks where it may publish the release: an unexpanded field
name, or an `--input` body that sets `draft` or `make_latest`, that the gate can't read, or that an
earlier command of the line may write.

An endpoint the gate can't expand asks where it may be one of these routes
(`gh api -X PUT orgs/o/hooks/$(cat n)`, `gh api user/$(cat n)`), and so does a method it can't
expand (`-X "$M"`).

GraphQL mutations pass only from this allow-list, the everyday work on issues, PRs, reviews and
boards:

- review threads: `addPullRequestReviewThreadReply`, `resolveReviewThread`,
  `unresolveReviewThread`, `addPullRequestReviewThread`;
- reviews: `requestReviews`, `addPullRequestReview`, `submitPullRequestReview`,
  `markFileAsViewed`, `unmarkFileAsViewed`;
- comments and reactions: `addComment`, `updateIssueComment`, `minimizeComment`,
  `unminimizeComment`, `addReaction`, `removeReaction`;
- issues: `createIssue`, `updateIssue`, `closeIssue`, `reopenIssue`;
- PRs: `createPullRequest`, `updatePullRequest` (a change of its base asks, see [Guarded
  paths](#guarded-paths)), `closePullRequest`, `reopenPullRequest`,
  `markPullRequestReadyForReview`, `convertPullRequestToDraft`, `disablePullRequestAutoMerge`;
- labels, assignees and links: `addLabelsToLabelable`, `removeLabelsFromLabelable`,
  `addAssigneesToAssignable`, `removeAssigneesFromAssignable`, `addBlockedBy`, `removeBlockedBy`,
  `addSubIssue`, `removeSubIssue`, `reprioritizeSubIssue`;
- project items: `addProjectV2ItemById`, `addProjectV2DraftIssue`,
  `updateProjectV2ItemFieldValue`, `clearProjectV2ItemFieldValue`, `updateProjectV2ItemPosition`,
  `archiveProjectV2Item`, `unarchiveProjectV2Item`.

The
ref-changing mutations (`createRef`, `updateRef`, `updateRefs`, `createCommitOnBranch`,
`updatePullRequestBranch`, `revertPullRequest`, `createLinkedBranch`) ask, as before. Every other
mutation is denied, `deleteRef` and the merging ones included. The gate reads the top-level fields
of every `mutation` operation in the document, with aliases resolved and strings and comments
skipped; a document it can't read (a fragment spread at the top level of a mutation, unbalanced
brackets) asks.

Body files (`-F <key>=@<path>`, `--field <key>=@<path>`, `--input <path>`) must lie in a body-file
root, both as written and with symbolic links resolved, and outside hidden folders other than
`.git` and `.github`; otherwise the call is denied, a read included, since the file's content goes
to GitHub. The roots are Claude Code's temporary folder `/tmp/claude-<uid>` (the sandbox's
`$TMPDIR` and the session scratchpads) and the entries of `PROFILE_GATE_FILE_ROOTS`: a
`:`-separated list of absolute paths or paths under `~/` (e.g. `~/Work/agent-clones`, so that body
files in agent clones pass; relative entries are
ignored). The hook's own `$TMPDIR` is no root: outside the sandbox it is often unset or `/tmp`.
Variables the gate knows (from the hook's
environment, such as `$HOME`, and assignments earlier in the line) are expanded first; since the
hook's `$TMPDIR` may differ from the command's, write body files' paths out
(`/tmp/claude-<uid>/reply.md`) rather than `$TMPDIR/reply.md`. A file name it can't
expand in a folder it can check passes, so loops such as `for i in 1 2; do gh api ... -F
body=@$D/$i.md; done` work, unless the name starts with a dot; a body file whose folder it can't
tell (`-F body=@"$F"`, `--input $DIR/x.json`, `-F body=@$f.md`) is denied, with the advice to name
the folder literally. A body file the shell may expand to several words (`@/tmp/claude-<uid>/*.md`) asks,
and so does a relative path when the hook gets no working directory. A whole field in an unknown
variable (`-F "$FIELD"`) is denied, since it may name a file.

Files that reach a call another way follow the same folder rule. If a call reads its standard input
(`--input -`, `-F body=@-`), or a field holds a substitution or an unknown expansion
(`-f body="$(cat notes.md)"`), every file that the line prints or reads with `<` must lie in a
root, wherever it stands: the gate doesn't work out which command feeds the call. So `cat
<file elsewhere>; echo x | gh api ... --input -` is denied, too; run the two in separate commands.
Readers such as `cat`, `head`, `tail` and `base64` count, and so do filters such as `grep`, `jq`,
`sed` and `awk` where an argument names an existing file. Standard input without such a file, a here-document and
`--input /dev/null` pass. For `glab api`, files aren't checked.

These deny lines of the [base settings](rules.md#base-settings) (and of an overlay built on them)
are covered by the gate from the first release after 0.17.1 on and can go once it is installed: `gh
api` with `merge`, `Merge`, `delete`, `Delete`, `DELETE`, `protection`, `Protection`, `ruleset`,
`Ruleset`, `collaborators`, `secrets`, `hooks` and `environments`.

These stay:

- `--input`, `query=@` and the `=@` body-file paths: the gate checks the files a call names, but it
  can't follow every way in which a line puts another file's content into them;
- `force`, `visibility`, `archived`, `/keys` and `_keys`, which the gate doesn't cover, or only for
  writes with a known route;
- `$(` and backticks in `gh api`, `gh` body files of other commands (`--body-file`, `gh issue ...
  -F`), and all non-`gh api` lines.

Changed in 0.15.0: before, these calls passed the gate (the overlay's permission rules denied
some of them by substring, e.g. `gh api *merge*`, `gh api *--input*`, `gh api *=@~*`); merges
through `gh api` asked like `gh pr merge`, a `DELETE` of a feature branch or a file passed, and
GraphQL mutations other than the merging and ref-changing ones passed. A body file passed
wherever it was, and `--input` was never checked as a path.

Changed after 0.17.1 ([#198](https://github.com/uniqueg/lloping-llama/issues/198)): writes to routes
the gate doesn't know are denied if they name settings, access or merges; new and published releases,
their files and deployment approvals are denied in every profile; a call with several methods or
behind an unknown server address is checked for each reading. The `--input`, `query=@` and `=@` lines
of the base settings, which this page said could go from 0.15.0 on, stay.

## Git options

The gate reads git's real options, as git parses them: the global options before the subcommand
(`-C`, `-c`, `--git-dir`, ...), then the subcommand's own, with clusters of short flags (`-qu` is
`-q -u`), values attached or in the next word (`-ufoo`, `--opt=value`, `--opt value`), unique
abbreviations of long options (`--upl` is `--upload-pack`; an ambiguous one counts as every option
it may mean) and `--`, after which nothing is an option. It denies or asks, in every profile:

```text
Verdict  git commands and options
-------  --------------------------------------------------------------------------------
deny     global -c and --config-env (any key: keys can name programs), --exec-path
deny     clone -u/--upload-pack, -c/--config, --template, --separate-git-dir;
         fetch, pull and ls-remote --upload-pack (ls-remote also -u);
         push and send-pack --receive-pack/--exec; archive --exec;
         init --template, --separate-git-dir
deny     git config with --global, --system, --file or -f (reads too),
         --edit, and local writes of keys that run programs or read other files:
         alias.*, core.hooksPath, core.fsmonitor, core.sshCommand, core.editor,
         core.pager, pager.*, core.askPass, core.gitProxy, core.worktree,
         credential helpers, *.program, diff.external, diff.*.textconv, diff.*.command,
         merge.*.driver, filter.*, include.path, includeIf.*, remote.*.uploadpack,
         remote.*.receivepack, protocol.*allow, submodule.*.update, trailer commands,
         mergetool.*, difftool.*, sendemail.*, sequence.editor, browsers and man viewers,
         gpg.ssh.defaultKeyCommand, interactive.diffFilter, imap.tunnel, guitool.*.cmd,
         gc.recentObjectsHook, remote.*.vcs
         (the full list: PROGRAM_KEYS in hooks/profile_gate_git.py)
deny     force pushes (--force, -f, --force-with-lease, --force-if-includes, --mirror,
         +refspec), also to a local path
ask      clone --reference(-if-able), --recurse-submodules/--recursive, --bundle-uri;
         ext:: URLs in clone, fetch, pull, push, ls-remote, remote and submodule;
         push -o/--push-option (GitLab's merge_request.* options create and merge MRs);
         rebase --exec/-x, bisect run, submodule foreach, difftool, mergetool,
         filter-branch
ask      writes outside the allowed folders: worktree add and move, archive -o/--output,
         format-patch -o/--output-directory/--output, bundle create, --git-dir and
         --work-tree, and a clone target given behind -C or with a .. part
```

The allowed folders are the project (`CLAUDE_PROJECT_DIR`), Claude Code's temporary folder
`/tmp/claude-<uid>`, `/tmp` (an unsandboxed command's `$TMPDIR`) and the entries of
`PROFILE_GATE_WRITE_ROOTS`: a `:`-separated list of absolute paths or paths under `~/`, e.g.
`~/agent-clones:~/shared` (relative entries are ignored). A path must lie in one of them both as
written and with symbolic links resolved. Relative paths start from the command's directory and its
`-C` options. Variables the gate knows are expanded first; a path that starts with an unexpanded
`$TMPDIR` counts as Claude Code's temporary folder; a path with another unknown variable, a command
substitution or a glob asks. Reads of the repository's git config pass, and so
do local writes of other keys (`git config user.email ...`) and removals of local keys.

What only looks like such an option passes: a folder named `claude-plugins-quota2` (`-qu`), a
subcommand's own `-c` (`git log -c`, `git switch -c`), `git rev-parse --git-dir`, `commit
--template`, `fetch -u` (`--update-head-ok`), `..` in a clone's source, and the words of other
commands in the line (`echo 'git -c a=b'`, here-document bodies, commit messages). Git aliases are
checked after git expands them. Where another command of the line makes the gate ask (e.g. a push
whose branch it can't tell), the denied options of every `git` written out in the line still deny.

Help passes: `git help <sub>`, and `-h` or `--help` given to a builtin as an option (`git worktree
add -h`, `git clone -h`, `git push --help`), since git prints the usage and acts on nothing. A `-h`
that git reads as another option's value (`git clone -b -h ...`) or that comes after the
command's words (`git bisect run ./x.sh -h`) doesn't count, nor does `git ls-remote -h` with
more words (there it means `--heads`), and the global options before the
subcommand (`git -c ... clone -h`) still do.

The text rules for git in your settings (`git -c *`, `git * -c *=*`, `git *--upload-pack*`, `git
clone *-qu*`, `git* archive *-o*`, `git* worktree add *`, `git *--git-dir*`, `git clone *..*`, the
`git*config *--global*` family, the force-push families and the like, in the [base
settings](rules.md#base-settings) and an overlay built on them) can go once a gate with these checks
(the first release after 0.17.1, or a path install of `main`) is installed and
`PROFILE_GATE_WRITE_ROOTS` names your agents' folders; keep rules that name your own paths or
branches (e.g. a deny of `git -C <your kit> reset *`). Not covered, so keep those lines: environment
variables that make git run a program (`GIT_SSH_COMMAND`, `GIT_SSH`, `GIT_ASKPASS`,
`GIT_EXTERNAL_DIFF`, `GIT_PROXY_COMMAND`, `GIT_CONFIG_*`), remote branch deletions (`git push -d`)
and git options after `gh repo clone … --`.

Where the gate is looser than those rules: `git -C <dir> init` and `git init <dir>` pass (a new
repository has no hooks, and `--template` and `--separate-git-dir` are denied), and so do help
forms and text that only looks like an option (see above). `git --exec-path` is denied also without
a value, as before.

Changed after 0.17.1 (#159): before, the gate checked no git option other than those of a force
push, which it denied only on pushes to a repository with a profile.

## Guards

Three checks deny, in every profile and before the profile checks, slips that cost other sessions
their work or reach the wrong place. They never ask, so they add no prompts; each reason names the
fix. Like the rest of the gate they read the commands agents write, with wrappers (`env`, `sudo`,
`timeout`, `xargs`, ...) and `VAR=value` prefixes taken off; commands in substitutions, `bash -c`
strings and here-document bodies aren't read, and a word they can't expand passes. They are part
of the gate, so they too run only once `LLOPING_LLAMA_PROFILES` is set (see [Turn it
on](#turn-it-on)), and they apply to repositories without a profile entry as well.

```text
Guard            Denied                                     Passes
---------------  -----------------------------------------  -------------------------------------
shared temp      rm, find ... -delete (or -exec rm) and     a named entry below it:
folder           ... | xargs rm whose target is the         rm -rf $TMPDIR/review-97-x1y2,
                 folder itself or a glob directly in it:    rm -f /tmp/claude-1000/body.md,
                 rm -rf $TMPDIR/tmp*, rm -rf "$TMPDIR"/*,   also with globs below it
                 rm -rf $TMPDIR, rm -rf /tmp/claude-*,      ($TMPDIR/review-97-x1y2/*) and
                 rm -f $TMPDIR/task-17-*.md, cd $TMPDIR &&  brace expansions of names
                 rm -rf tmp*, rm -rf $TMPDIR/{a,}           ($TMPDIR/{a,b}.json); paths
                                                            elsewhere; find without -delete
cluster tools    in a subagent session (the hook input      KUBECONFIG=<file> kubectl ...,
(subagents)      has agent_id): kubectl, helm, oc and k3d   env KUBECONFIG=<file> helm ...,
                 calls that can reach a cluster, without    export KUBECONFIG=<file> or a
                 a kubeconfig of their own                  source earlier in the line,
                                                            --kubeconfig <file> (helm also
                                                            --kube-config); local calls (see
                                                            below); make targets; every
                                                            command of a main session
body files       gh issue|pr create|edit|comment with       a file with text, however short
                 --body-file (-F), gh api with -F|--field   (@dependabot rebase); inline
                 body=@<file>, where the file is missing,   --body; stdin (-F -); a path with a
                 not a regular file, empty or only          variable or glob; a file the line
                 whitespace                                 names again (written by an earlier
                                                            command, > body.md)
```

The shared temporary folder is `$TMPDIR` (also `${TMPDIR}`, `${TMPDIR:-...}`, `$TMP`, `$TEMP`,
`$TEMPDIR`), Claude Code's `/tmp/claude-<uid>`, `/tmp`, `/private/tmp` and the hook's own
`$TMPDIR`; a relative path counts from the command's directory where the hook's working directory
or a `cd` earlier in the line is that folder. Every session and agent keeps its scratch files
there, so a cleanup such as `rm -rf $TMPDIR/tmp*` may delete another session's work. Create one
uniquely named folder (`mktemp -d "$TMPDIR/<task>-XXXX"`) and delete only that, by its full name.
For `xargs rm`, the pipeline counts: it is denied where an earlier command of the pipeline names
the folder itself or a glob in it (`find $TMPDIR -name 'tmp*' | xargs rm -rf`). A glob counts
whatever its fixed part (`$TMPDIR/task-17-*.md` too): name the files, or keep them in a folder of
their own. `..` parts are resolved (`$TMPDIR/x/..` is the folder itself), and a relative path
counts from the command's known directory (`cd /tmp/claude-1000/x && rm -rf ../*` is denied; a
directory reached through a variable, `cd $TMPDIR/x`, counts as unknown); a `cd` in a
subshell ends with it, and after `popd` the directory counts as unknown.

Each Bash call starts a new shell, so a `KUBECONFIG` exported in an earlier call is gone, and a
cluster tool would use the user's default kubeconfig and reach a real cluster. In subagents, set it
on every command that can reach a cluster: `KUBECONFIG=<clone>/.kubeconfig kubectl ...`. An empty
value (`KUBECONFIG= kubectl`, `--kubeconfig=`), `unset KUBECONFIG` and `env -i` count as none; a
`source` or `.` earlier in the line may set it and counts as one. Calls that never read the
kubeconfig pass (global options before the subcommand, such as `helm -n <ns> template`, are skipped
when the gate looks for it): help (`-h`, `--help`, the bare tool), `kubectl|oc version --client`,
`k3d version`, and the helm subcommands `template`, `lint`, `dependency` (`dep`), `package`, `show`
(`inspect`), `create`, `repo`, `search`, `pull` (`fetch`), `push`, `registry`, `plugin`, `verify`,
`env`, `completion`, `help` and `version`, unless `--validate`, `--is-upgrade` or `--dry-run=server`
makes them reach the cluster; so do `kubectl completion|help|kustomize|plugin` and `oc
completion|help`. `kubectl create --dry-run=client` still asks the API server for its resources, so
it needs the kubeconfig. A variable right after the tool may hold the options (`K="--kubeconfig
<file> -n x"; oc $K get pods`) and passes; `command -v kubectl` only looks the name up. Main
sessions are unchanged. The check relies on the `agent_id` field that Claude Code puts into the hook
input of a subagent's tool calls ([Hook
locations](https://code.claude.com/docs/en/hooks#hook-locations)); without it, a call counts as the
main session's and passes.

A `gh` read inside the sandbox has no login: it fails and leaves an empty file, which a later `gh
issue edit --body-file` would post as the new body. A short body is real text (a review reply "Fixed
in abc1234.", "@dependabot rebase"), so only an empty or blank file is denied. A file counts as
named again only as a word of its own (`pr-body.md` doesn't name `body.md`), and a process
substitution (`--body-file <(printf ...)`) reads no file and passes. The body file check reads
the file when the hook runs, so a file the same line writes first (`gh issue view ... > b.md; gh
issue edit --body-file b.md`) can't be checked and passes; write and check the body in one call,
post it in the next.

New after 0.17.1 (#170).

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
protected branch (any)     deny: never push there       -
hard deny (any)            deny: never through gh api   deny: merge with gh pr merge
git option (any)           deny or ask: see Git options
guard (any)                deny: see Guards
unknown repository         ask once per session: record its profile in profiles.yaml
```

`-` means no objection; a force push, and a `git push` or `gh api` ref update or contents write to
the default branch or another protected branch, are denied in every profile (see
[Force pushes](#force-pushes) and [Protected branches](#protected-branches)). Where a command holds
several gated actions, the strictest verdict counts (`deny` over `ask`), with the reasons of all
actions that led to it. `unknown: deny` in `profiles.yaml` denies gated actions on unknown
repositories instead of asking. In every profile, a `git push` or `gh api` branch write also asks
after a command of the line that may switch the branch or change push settings (see [Pushes after
other commands](#pushes-after-other-commands)).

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
paths gate merges only. A `git push` or one of the `gh api` branch writes listed under [API
writes](#api-writes) to the default branch is denied anyway (see [Protected
branches](#protected-branches)), but other ways to change it (`glab`, GraphQL, a script) aren't, so
still protect that branch with a ruleset. Changes from another
session between the file list and the merge, and base changes through GraphQL
(`updatePullRequest`), aren't seen; pass `--match-head-commit <sha>` to `gh pr merge` to pin the
merge to the commit you checked, and merge in a command of its own.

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
               a URL in the command is used directly; local paths and file:// URLs pass
gh pr merge    --repo/-R and the repository in a PR URL (both count), else GH_REPO, else the
               remote marked by gh repo set-default, else all remotes (the strictest one counts)
gh api         repos/<owner>/<repo>/... in the endpoint; {owner}/{repo} as for gh pr merge
```

`git -C <dir>`, `-c`, `--git-dir` and `--work-tree` are honoured, and so is `cd <dir>` earlier in
the same command (not out of a subshell); after `popd` the directory counts as unknown. `eval` runs
its string in the line's own shell, so a `cd` in it moves the commands after it (`eval cd ~/clone;
git push origin HEAD:feat` is checked in `~/clone`); where the `eval` may not run (as for `cd`
below), the directory counts as unknown if its string ends elsewhere. A `cd` in a `bash -c` string
doesn't reach the commands after it. After `source` or `.`, the directory counts as unknown, since
the file may change it; in a function body, for the rest of the line. So `. .venv/bin/activate; git
push origin HEAD:feat` asks: push in a command of its own.

A `cd` or `pushd` counts only where it runs whenever the commands after it run: first in an
`&&`/`||` chain (`cd ~/clone && git push origin HEAD:feat`, `cd ~/clone || exit 1; git push
origin HEAD:feat`) or in a plain sequence (`cd ~/clone; git push origin HEAD:feat`), also in a `{ }`
group that stands there. Where it may not run, the
directory counts as unknown from there on, so a later push asks: after `&&` or `||` (also with a
newline or a comment in between: `test -d x && cd x; git push`), after fish's `and` or `or`, in a
pipeline, in the background or in a coprocess (`cd x | cat`, `cd x &`, `coproc cd x`), and in an
`if`, `while`, `until` or `case` block (also after `time`), a loop that isn't unrolled (see below),
a function body (`f() { cd x; }`, `function f { cd x; }`) or a `{ }` group (fish: `begin`)
after `&&` or `||`, the block's condition
included (`if cd x; then ...`). Use `git -C <dir>` there instead. A `{ }` group or block in a
pipeline or in the background (`{ cd x; } | cat`) runs in a subshell, so the directory after it is
the one before it. A `cd` doesn't count as a command that may switch the branch: a push after it
asks only after a command that may switch the branch (see [Pushes after other
commands](#pushes-after-other-commands)).

A comment runs from a `#` at the start of a word to the end of the line. A quoted or escaped `#`
(`git commit -m '#1'`, `"a#b"`, `\#`), a `#` inside a word (`x#y`, `${x#y}`, `Fix\ #1`, `x\` and a
newline, then `#y`) and a `#` in `${...}` or in backquotes start none. Quotes, backquotes and a
trailing backslash in a comment are text: they neither open a quote nor continue the comment on the
next line (`echo x # it's`). Words in a comment are no arguments of the command before it (`gh pr
merge 5 # --repo org/other` merges in the current repository), and what stands in a comment doesn't
run, so its `cd`, `;`, `&&`, parentheses and block words (`fi`, `}`) change neither the directory
nor the blocks and chains around it (`cd ~/a # ; cd ~/b`). The gate still checks gated commands in a
comment, and a `cd` or an unbalanced parenthesis in it makes the directory unknown, so that a
misread comment can only make the gate ask more. Right after a `)` that closes a subshell or
`((...))`, a `#` starts a comment, as in bash and zsh (`(:)#x`); after `$(...)`, `$((...))`,
`<(...)`, `>(...)`, zsh's `=(...)` or a zsh glob group (`a(b)`) the word goes on (`$(date)#x`).
After a zsh array (`x=(a)#`, a word in bash) or a `)` without its `(` (a `case` pattern, also in a
substitution), the gate can't tell, so the line is unreadable and asks where it may push. The `)`
that ends a `case` pattern (`case x in x) ...`) doesn't close a subshell.

A leading `~` expands where the shell expands it: in the separate value of `-C`, `--git-dir` and
`--work-tree` (`git -C ~/clone push`), in `cd`, at the start of an assignment value
(`d=~/clone; git -C $d push origin HEAD:feat`) and in a `for` list, but not after `=` in an option
(`--git-dir=~/x` reaches git as it is). The gate can't tell quoted from unquoted words, so it
expands only where the literal reading can't name another directory: the directory is known, holds
no entry named `~` and, for `-C`, no earlier `-C` came first. Elsewhere `~` stays literal, as
before.
Variables assigned or exported earlier in the same command
(`S=/tmp/x; git -C $S/work push origin HEAD:feat`) are expanded, also from the hook's
environment, where the shell expands them: outside quotes and in double quotes, not in single quotes
or `$'...'` nor after a backslash (`'$B'`, `\$B`). A quote also ends a name (`$B"x"` is `$B` and
`x`). A `$` that the shell keeps counts as a variable the gate doesn't know: `git push origin '$B'`
asks whatever `B` holds, and so does a subcommand (`git '$V'`); a command named literally `$x`
(`'$G' push`) isn't a gated one, since the shell doesn't put a value in. A script that a second shell reads (`bash -c`,
`eval`, `trap`, a here-document for a shell) is judged as that shell expands it, with the script's
own assignments (`bash -c 'B=main; git push origin $B'`), and once more with every known value put
in whatever its quotes, since that shell also splits a value into words (`C='git push origin main';
eval '$C'`) and the first shell expands a here-document's body also in quotes; the stricter verdict counts.
A variable counts as unknown when it is set by `read`, `unset`, `mapfile`,
`readarray`, `getopts`, `printf -v` (zsh: `print -v`) or a command substitution, by an append or
an array element (`B+=in`, `B[0]=main`, also with `export`, `declare` or `local`), or where the
assignment may not run in the command's own shell: after `&&` or `||`, in a pipeline, a subshell,
a conditional, a loop, a function body or a coprocess. Assignments in an `eval` string count like
assignments of the line; those in a `bash -c` string don't reach the commands after it. After
`source` or `.`, every variable counts as unknown until it is assigned again, also one the hook's
environment has; in a function body, for the rest of the line. In a function
body (also zsh's anonymous `function { ...; }`), every variable counts as unknown, since the body
expands them where the function is called, and a variable the body assigns stays unknown for the
rest of the line, also after a later assignment (`g() { B=main; }; B=feat; g; ...`). After a
`DEBUG`, `ERR` or `RETURN` trap, every variable and the directory may count as unknown (see
[Pushes after other commands](#pushes-after-other-commands)).

Changed in the first release after 0.17.1: before, known values were also put in for `$B` in single
quotes and after a backslash, so a push of `'$B'` was judged by the value of `B`; `$B"x"` was read
as the variable `Bx`; and a script's own assignments didn't count where the line had set the same
variable (`B=feat; bash -c 'B=main; git push origin $B'` passed). A literal `$` in a value
(`Q='mutation($id: ID!) {...}'`) made the variable unknown, so `-f query="$Q"` asked; the value is
read now. A script that takes several arguments of a push from one variable
(`C='origin feat'; bash -c 'git push $C'`) passed and asks now: write them out.

A `for` loop over a literal list (`for r in a b; do gh pr merge 1 --repo org/$r; done`) is checked
once per value, with the loop variable set to that value, and the strictest verdict counts: the
loop passes only if every value's repository passes, and asks or is denied as soon as one value's
repository asks (e.g. it has no profile) or is denied. This holds for `gh`, `glab` and `git`
alike. The list must be literal: a list with a variable, a command substitution, a glob or a brace
expansion, `for r; do` (the script's arguments), an empty list, a loop without `do` or `done`, and
a loop that would unroll into more than 256 commands (one per value plus the commands of the
body for each value) are not unrolled, so the variable stays unknown and the gated command in the
loop asks. A command line whose loops together add more than 256 commands asks. After the loop,
its variable counts as unknown, because a `break` may end the loop early. If the loop body changes
the directory (any `cd`, `pushd` or `popd`, also `builtin cd` or `if cd ...`), the directory counts
as unknown at the start of each value and after the loop, because `break`, `continue`, a condition
or a pipeline may skip the change or keep it in a subshell, so a push after such a `cd` asks; use
`git -C ~/$d push origin HEAD:<branch>` in loops instead. A remote added with `git remote add`
(or changed with `set-url`) earlier in the same command counts next to the URLs git reports, e.g.
in a repository the command creates. A `git config` that writes `remote.*` or `url.*` keys before
a push makes the push ask, and so does a git alias set earlier in the same command. Remotes whose
URLs are local paths or `file://` URLs (also with a host, `file://localhost/srv/r.git`) are nothing
to gate (changed in 0.8.1: before, a `file://` URL with a host was read as a repository on that
host).

Under `env -C <dir>`, `sudo -D <dir>` and `--chdir`, the wrapped command is judged in that directory
and in the shell's own, and the stricter verdict counts. A directory the gate can't tell (an unknown
variable, a glob, `sudo -i`, `sudo -R`, a substitution such as `env -C $(...)`) is treated like an
unknown `git -C`; so is an unquoted substitution in `git -C` itself and in `--git-dir` and
`--work-tree`. `env -S '<string>'` is read as the words of its string, with
known values put in whatever its quotes, since `env` expands `${x}` itself. Changed in 0.17.1: before,
only the shell's directory counted, and the string of `env -S` and a push after `git -C $(...)`
weren't read.

`gh pr merge` with an argument cut by an unquoted substitution before any `--repo`
(`gh pr merge $(gh pr list ...) --repo o/r`, `` gh pr merge `cat n` --repo o/r ``) asks: the words
after the substitution, `--repo` included, are hidden from the gate. With `--repo` before it
(`--repo o/r --match-head-commit $(...)`) the merge is read as usual. A gh command without
`--repo` also asks after `gh repo set-default` (other than `--view`) or a `git config` of a
`remote.*` key (such as `remote.origin.gh-resolved`) earlier in the line, since the gate reads
the default before the line runs (changed in 0.8.1: before, both passed). Names are matched
case-insensitively as `owner/repo`;
remotes outside github.com as `host/path` (see [GitLab](#gitlab) for hosts without entries and SSH
host aliases for GitHub, e.g. `github-work:owner/repo`).

Changed in 0.6.10: before, words in a comment counted as commands, so in `cd ~/a # ; cd ~/b` and
a newline, then `git push`, the push was checked against `~/b`, and a `fi`, `done` or `}` in a
comment closed a block; words of a comment counted as arguments of the command before it
(`gh pr merge 5 # --repo org/other` was checked against `org/other`); and a `case` pattern's `)`
closed a subshell, so a `cd` later in that subshell counted after it
(`( case x in x) :;; esac; cd ~/b ); git push`).

Changed in 0.6.8: before, a `cd` or `pushd` that may not run (after `&&`, `||`, fish's `and` or
`or`, in a pipeline, a block, a function body or a `{ }` group after `&&` or `||`) counted as run,
so in `false && cd ~/clone; git push` the push was checked against `~/clone`, although it runs in
the previous directory; so did a `cd` in a `{ }` group in a pipeline (`{ cd x; } | cat`). Also, a
newline or a comment after `&&`, `||` or `|` ended the chain, so an assignment on the next line
counted as sure (`false &&` and a newline, then `r=org/tool; gh pr merge 1 --repo $r`).

Changed in 0.6.1: before, `~` in `-C`, `--git-dir`, `--work-tree` and in assignment values
reached git unexpanded, so `git -C ~/clone push` asked ("cannot resolve the remote"), and every
`for` loop variable counted as unknown, so `for r in a b; do gh pr merge 1 --repo org/$r; done`
asked ("org/$r has no profile").

Where the gate can't tell the target of a gated action (an unknown remote, `cd -`, a directory that
doesn't exist yet, unbalanced quotes), it asks.

## GitLab

The gate treats GitLab like GitHub: the same profiles, verdicts, force-push and protected-branch
rules apply; for protected branches it knows only the clone's default branch and the fallback names
(see [Protected branches](#protected-branches)). GitLab
repositories are named with their host, as `host/path` in `profiles.yaml`, e.g.
`gitlab.example.org/group/project` or, with subgroups, `gitlab.example.org/group/sub/project`
(`*` matches within one part, as for GitHub names).

```text
Command               Repository
--------------------  ---------------------------------------------------------------------
git push              the remote's push URLs, as for GitHub; GitLab paths may have subgroups
glab mr merge,        --repo/-R (a URL, a git URL or a path) and the project of an MR URL
glab mr rebase,       (both count), else every remote of the working directory (the
glab mr for,          strictest one counts)
glab release create,
glab stack sync
glab mr create        pushes: --head, else --repo and the working directory's remotes;
                      --auto-merge: as glab mr merge
glab api              projects/<id>/... in the endpoint (also after a URL and api/v4/, e.g.
                      https://host/gitlab/api/v4/projects/...): a URL-encoded path
                      (group%2Fproject) on the host of --hostname or the endpoint's URL;
                      :id, :fullpath and the other built-in placeholders as glab mr merge
                      without --repo
```

A project path without a host gets the host from `GITLAB_HOST` (or `GITLAB_URI`, `GITLAB_URL`,
`GL_HOST`) as glab sees it: set for the command (`GITLAB_HOST=... glab ...`), exported earlier in
the command line, or in the environment; a plain assignment that isn't exported doesn't count.
Without it:

- `-R group/project` counts on `gitlab.com`, glab's default, and on the hosts of the working
  directory's remotes outside github.com (not SSH aliases of github.com), which stand in for the
  default host of glab's configuration (`glab config set host`), which the gate doesn't read. The
  strictest counts, so on a host other than `gitlab.com` pass a full URL
  (`-R https://gitlab.example.org/group/project`) or set `GITLAB_HOST`; otherwise the unknown host
  `gitlab.com` denies.
- `glab api projects/group%2Fproject/...` counts on the hosts of the working directory's remotes
  (glab's own choice), or `gitlab.com` if there are none.

A three-part `-R` value whose first part has a dot also counts as `host/group/project`.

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
record other hosts' repositories in `profiles.yaml`. For gh too, `-R=owner/repo`, `-R` at the end
of a short-flag cluster and options before the subcommand are now read as gh reads them, so such
commands get the named repository's verdict instead of the working directory's.

`glab mr merge` waits for the pipeline and merges when it passes unless `--auto-merge=false` is
given. The verdict is the same either way; with guarded paths, every GitLab merge asks.

Limits on GitLab: a merge of a repository with [guarded paths](#guarded-paths) always asks, because
the gate can't list a merge request's files. GraphQL calls (`glab api graphql`, also to
`api/graphql` or a full URL) that hold a `mutation` always ask; an `--input` body is read as text
and, if it is JSON, decoded. A word that the gate can't expand (an unknown variable, a command
substitution) asks in `glab mr merge`, `create`, `rebase`, `for`, `glab release create` and
`glab stack sync`, because it may turn into a flag or project, and in a `glab api` write whose
endpoint may be a gated route (as for `gh api`, see [What it checks](#what-it-checks); reads pass);
values of text options such as `--title` or `--description` don't count. Because the gate can't
tell quoted from unquoted words, an unquoted variable in a text
option that splits into more words (`-t $T` with `T='x --push'`) isn't seen. A project
ID (`projects/123/...`), a custom placeholder (`--placeholder`) or a `--head` given as a project ID
can't be resolved, so the call asks. `glab mr create` (or `new`) without `--head` counts the push against
`--repo` and all remotes, so in a fork clone whose `upstream` remote is a `contributor` repository
it is denied; push with `git push` to your fork and pass `--push=false`. `glab stack sync`
counts as a push, but the gate can't tell whether it overwrites history. Not seen:
`glab mr update --target-branch` (base changes), other `glab stack` and `glab release` commands,
`glab repo` commands and glab aliases (`glab alias set`); rely on your permission settings and the
project's protected branches for these.

## Force pushes

A `git push` that may overwrite remote history is denied in every profile, `owner-sole` included:
`--force`, `-f` (also in a cluster such as `-fu`), `--force-with-lease`, `--force-if-includes`,
`--mirror` (also abbreviated, e.g. `--forc`), refspecs that start with `+`, and settings with the
same effect (`remote.<name>.push=+...`, `remote.<name>.mirror`; given with `-c` or stored in the
repository's config), also through `git -C <dir>` and git aliases. The deny names the rule ("never
force-push"). Push options (`-o <option>`) never count as force. A push argument the gate can't
expand (a variable it doesn't know, a command substitution, a brace expansion, a glob character) may
turn into a force push, so such a push asks. An ANSI-C string is decoded first, so `$'+x'` is a
force push and denied; one with an escape the gate doesn't read asks. Pushes to local paths are not
gated, except for the checks of [Git options](#git-options), force pushes included (since the
first release after 0.17.1). Deleting a branch (`git push origin :x`, `--delete`) isn't a force push; deleting a protected
branch is denied (see [Protected branches](#protected-branches)). This backs up the force-push deny
rules of your settings, which match only the command forms they spell out.

## Protected branches

A `git push` or `gh api` write (see [API writes](#api-writes)) that creates, updates or deletes
the remote's default branch or another protected branch is denied in every profile, `owner-sole`
included ("never push to these; push a feature branch and open a PR"). It backs up rulesets, which
a repository may lack or which an admin may bypass. The standard workflow, `git push -u origin
HEAD` on a feature branch, passes.

The gate works out the remote branches a push updates:

```text
Command                          Branches
-------------------------------  ---------------------------------------------------------------
git push origin <refspec>...     each refspec's destination: main, +main, refs/heads/main,
                                 HEAD:main, src:dst, :main (a deletion), heads/main; HEAD and @
                                 alone stand for the current branch; tags and other refs/...
                                 are no branches; a refspec without destination (feat) also
                                 counts where git renames it: the destination remote.<name>.push
                                 maps it to, and its upstream (branch.<name>.merge) with
                                 push.default=upstream or tracking (git never renames HEAD or @)
git push, git push origin,       remote.<name>.push if set (also with -c); else for
git push --repo origin           push.default=matching all local branches, for nothing none,
                                 for current the current branch; otherwise (simple, the
                                 default; upstream) the current branch and, for upstream or
                                 where the push goes to the branch's own remote, its upstream
--all, --branches, origin :      all local branches (plus the refspecs named)
--tags without refspecs          none
```

`git -C <dir>`, `--git-dir`, `cd <dir>` earlier in the command and the other context options apply
as for the repository. Where the gate can't tell the branches, it asks: a detached HEAD with a bare
push or `HEAD`, a refspec pattern (`refs/heads/*:refs/heads/*`), `HEAD` as destination, or a branch
list git can't give.

A push can also ask because a command before it may change what it pushes (see [Pushes after
other commands](#pushes-after-other-commands)).

A branch is protected if it is:

- the remote's default branch as the clone records it (`refs/remotes/<remote>/HEAD`, set by `git
  clone`), for every host;
- on github.com (also through an SSH alias of it): the repository's default branch
  (`gh api repos/<owner>/<repo>`), a branch that a ruleset gives one of the rules `pull_request`,
  `update`, `required_status_checks`, `required_deployments` or `merge_queue`
  (`gh api repos/<owner>/<repo>/rules/branches/<branch>`), or a branch with classic branch
  protection (`gh api repos/<owner>/<repo>/branches/<branch>`, `protected`). Rules such as
  `deletion`, `non_fast_forward`, `creation` or `required_signatures`, which rulesets often apply to
  all branches, don't make a branch protected, so feature branches stay pushable;
- where a lookup fails (no `gh`, no access, an API error, the time budget of 40 seconds per command
  spent) and on other hosts (GitLab, GitHub Enterprise): `main`, `master`, `dev` or `release/*`
  (`*` doesn't match `/`). The list is fixed; it can't be changed in `profiles.yaml`.

There is no opt-out: the kit's rules never push to these branches, whatever the profile.

The lookups of a session are cached in `profile-gate-branches.json` next to
`profile-gate-asked.json` (see [Unknown repositories](#unknown-repositories)) for the rest of the
session and aren't refreshed, so a protection added during a session counts only in the next one;
failed lookups aren't cached. The gate doesn't see other ways to change a branch, such as `glab`
commands or a push from a script; rely on rulesets and protected branches for these.

Changed in 0.7.0: before, pushes to the default branch and to protected branches passed in every
profile except `contributor`, and were left to rulesets.

### Pushes after other commands

The gate reads the current branch, the local branches, the push settings and upstreams when the
hook runs, before any command of the line. Where a command that may change them runs before the
push or alongside it, the gate can't trust what it read (`git checkout -B main && git push origin
HEAD` pushes `main`). Commands that may change them:

- git `switch`, `rebase`, `bisect`, `worktree`, `symbolic-ref` and `update-ref`; `git checkout`
  unless it names files after `--` (`git checkout -- a.txt` doesn't count, `git checkout main --`
  does); `git config` that may write a
  key under `push.`, `branch.`, `remote.`, `url.`, `include` or `alias.`, or with `--edit`, but not
  its reading forms (`--get`, `--get-all`, `--get-regexp`, `--list`, ...); `git fetch` with a
  refspec that names a local destination (`git fetch origin main:main`); `git branch` with a
  branch name or an option that moves, copies, forces, deletes or tracks one (`-m`, `-M`, `-c`,
  `-C`, `-f`, `-d`, `-D`, `-t`, `-u`, `--set-upstream-to`, ...), not its listing forms or the value
  of `--contains`, `--merged` and the like; `git remote` except `-v`, `show` and `get-url`; a git
  subcommand that isn't built in (an alias) or isn't expanded;
- `gh pr checkout` and `glab mr checkout`, also as `gh pr co`, `gh co` and `glab co` (since 0.17.1);
- commands that run code the gate doesn't read: shells (`bash x.sh`, `sh -c ...`), `eval`,
  `source`, `.`, interpreters (`python3`, `perl`, `ruby`, `node`), `make`, a script named by its
  path (`./release.sh`) and a command word that isn't expanded (`$RUN`);
- a command other than git with a word that names a path into `.git` (`cp x .git/config`), and a
  redirection into `.git` anywhere in the line (`echo ... > .git/HEAD`).

Everything else doesn't count: `cd`, `sleep`, `git add`, `commit`, `log`, `diff`, `status`,
`fetch`, `pull`, `merge`, `reset`, `stash`, `am`, `cherry-pick` (they move the current branch's
tip, not which branch a push updates), other `git config` keys, pipes to `tail` or `grep`,
assignments. Such a command counts where it runs before the push: earlier in a list (`&&`, `||`,
`;`, newlines), a `bash -c` string or a command substitution, or before a git `!` alias; and where
it may run alongside the push: in the same pipeline (`|`), as or after a background job (`&`) or a
coprocess (`coproc`), anywhere in a line with a loop or a here-document body that the gate reads
as commands (`bash <<EOF`, `$(...)` in a body), and anywhere in a line where the push stands in a
function body or a `trap` string. A command later in a list runs only after the push, so `git push
origin HEAD 2>&1 | tail -3 && git checkout -q main` passes. Commands in a function body (`f() { ...; }`, `function f
{ ...; }`, `time function f { ...; }`, zsh's `function f g { ...; }` and anonymous `function {
...; }`, also when the line never calls it) and in a `trap` string (`trap '...' EXIT`, any signal)
are checked like those of a `bash -c` string, and always count as running after other commands:
they run wherever the function is called, or when the signal comes. Traps that reset, print or
ignore signals (`trap - EXIT`, `trap EXIT`, `trap -p`, `trap -l`, `trap '' INT`) run no commands
of their own. Commands after the push (`git push -u origin HEAD && echo done`) and comments don't
count. After a command that counts, a push asks where a refspec has no destination, because git
decides where it goes from that state:

- `HEAD` or `@` (also `HEAD:`): the current branch;
- a branch (`feat`): its upstream, `push.default`, the remote's stored refspecs or a symbolic ref
  (`refs/heads/feat` pointing to another branch), which other tools or git `!` aliases may change
  without the gate seeing it;
- no refspec (`git push`, `git push origin`, `--repo origin`), or no remote (`git push --tags`);
- `--all`, `--branches` or `:` (all local branches).

So `git commit -m ... && git push -u origin HEAD 2>&1 | tail -1` passes, while `git checkout -B
x && git push -u origin HEAD` asks: push in a command of its own, or name the remote and the
destination (`git push origin HEAD:<branch>`, `git push origin feat:feat`). A `gh api` branch
write with `{branch}` follows the same rule. Destinations named literally
(`HEAD:feat`, `@:refs/heads/fix`, `feat:feat`) and tags are read as before, and a protected branch
that the gate reads still denies.

Every `trap` string is checked where it is set, and again with the directory and the variables the
line ends with, where an `EXIT` trap runs; so are traps on signals (`INT`, `TERM`, ...). `DEBUG`,
`ERR` (zsh: `ZERR`) and `RETURN` traps, in any case and with or without `SIG`, and zsh's
`TRAPDEBUG`, `TRAPZERR` and `TRAPRETURN` functions, run between the line's commands, in its shell.
Unless such a trap's string only runs `:`, `true`, `false`, `echo`, `printf` (without `-v`), `rm`,
`test` or `[`, with no `$` or backquote left after the gate's expansion, no comment and no
redirection other than to `/dev/null` or a file descriptor (`>&2`, `2>&1`, `2>&-`; `echo ... >>
~/.gitconfig` changes git's settings), the directory and every variable count as unknown for the
rest of the line: a later push or `gh api` branch write asks. A function name as the string (`trap f
DEBUG`) and a string the gate can't read count as changing both. A push to a protected branch in
such a trap asks too, since the line-end check can't tell the directory.

A push or a `gh api` branch write (see [API writes](#api-writes)) also asks when an earlier command
of the line changes git's environment, so that the gate's git calls may read another repository or
other settings than git does: it assigns, exports, un-exports or unsets `GIT_DIR`, `GIT_WORK_TREE`,
`GIT_COMMON_DIR`, `GIT_INDEX_FILE`, `GIT_CONFIG*`, `GIT_NAMESPACE`, `HOME` or `XDG_CONFIG_HOME`
(also with `export -n`, `declare +x`, `typeset`, `local`, `readonly`, and as an append or array
element), sources a file (`source`, `.`), which may export anything, or turns on `set -a`
(`set -o allexport`); or the gated command itself runs under `env -u`, `env -i` or `env -`, also
behind other wrappers (`sudo -u x env -i`), where other commands share the line. A lone
`env -u GIT_DIR git push origin HEAD` is read as it is. A `VAR=value` prefix
of the gated command itself is read with it. For a here-document body read as commands, such a
change anywhere in the line counts (`export GIT_DIR=... ; bash <<EOF`, `env -u GIT_DIR bash <<EOF`
after another command), also one after the body's owner. Other variables exported earlier in the
line reach the gate's git calls like prefixes, unless their value comes from a command. A branch
that is a symbolic ref to another (`git symbolic-ref refs/heads/feat refs/heads/main`) also counts
the branch it points to, in every push.

Changed in 0.7.2: before, a push of the current branch or other local state after other commands
of the same line was read with the state before the line ran, so `git checkout -B main && git push
origin HEAD` on a feature branch passed and pushed to `main`; that and the other cases above ask.
Changes of git's environment before a push or `gh api` branch write were not seen, and a symbolic
branch ref counted only under its own name. `gh api` branch writes asked also where the other
commands of the line ran only after them (`gh api ... --input f.json && echo done`) and comments
counted as commands; both pass.

Changed in 0.7.3: before, commands in a function body defined with the keyword (`function f {
git push origin HEAD:main; }`), in a coprocess (`coproc git push origin HEAD:main`) and in a `trap`
string weren't checked, and a coprocess didn't count like `&`. All three are checked as above.
Variables in a function body count as unknown, and assignments after the body's first command
(`function f { :; B=main; }`) no longer count as set for the commands after it; names a body
assigns stay unknown for the rest of the line. Every `trap` string is checked again where the line
ends, and a `DEBUG`, `ERR` or `RETURN` trap that runs more than harmless commands leaves the
directory and every variable unknown for the rest of the line.

Changed in 0.7.4: before, the quick name filter read the raw text, so quoted or escaped names
(`g""it push`) passed unchecked; ANSI-C strings (`$'git'`, `trap $'...' EXIT`, `bash -c $'...'`)
were read as variables, line continuations split a word (`gi\` and a newline, then `t`) and zsh's
`=git` and `=env` weren't recognised. A `cd` in an `eval` string didn't move the commands after it,
appends, array elements, `printf -v`, `print -v`, `mapfile`, `readarray` and `getopts` didn't make a
variable unknown, assignments in a `bash -c` string counted for the commands after it, `source` and
`.` changed neither the directory, the variables nor git's environment, and a harmless `DEBUG`,
`ERR` or `RETURN` trap could redirect into a file or hold a comment (neither counts as harmless
now). Quotes and a trailing backslash in a comment could swallow the next lines, and a
substitution's quoted parts were blanked (`cat <(git push origin HEAD:'main')` passed). An ANSI-C
string in a push argument asked; it is decoded now (`$'+x'` is a force push), and an escape that
bash and zsh read differently asks. zsh's `noglob`, `nocorrect` and `-`, and a `.exe` suffix on a
wrapper (`env.exe`), are read as wrappers, a command word with a brace expansion asks, and one with
a glob character or a `${` the gate doesn't read asks where an argument may be a gated verb. A brace
expansion or glob up to a `git`, `gh` or `glab` subcommand, and a glob in a push argument, ask. A
`#` right after the `)` of a subshell or `((...))` starts a comment. All of these are read as above.

Changed in 0.8.1 (fewer asks on harmless commands, see [Threat model](#threat-model)): before, a
push of the current branch asked after any other command of the line (`git push -u origin HEAD 2>&1
| tail -1`, `git commit ... && git push`); it asks only after a command that may switch the branch
or change push settings, as above. `xargs` without a replace string in front of a push
(`... | xargs git push origin`) passed; its input counts as an argument the gate can't read, so it
asks.

### API writes

The same check applies to `gh api` calls that write a branch, with the same lookups, fallback list
and cache:

```text
Call                                         Branches
-------------------------------------------  ----------------------------------------------------
POST, PATCH                                  the ref in the endpoint: heads/<branch> is the
repos/<o>/<r>/git/refs/<ref>                 branch; tags/... and other refs are none
POST repos/<o>/<r>/git/refs                  the ref field (-f ref=refs/heads/<branch>) or the
                                             ref key of the --input body: refs/heads/<branch>
                                             is the branch; refs/tags/... and other refs/...
                                             are none
PUT repos/<o>/<r>/contents/<path>            the branch field (-f branch=<branch>) or the branch
                                             key of the --input body; without one, the call
                                             writes the default branch, which is always denied
POST repos/<o>/<r>/branches/<b>/rename       <b> (also percent-decoded, release%2F1) and the
                                             new_name field or key
```

These are all the `gh api` REST calls the check covers. Other calls that change branches, such as
`PUT pulls/<n>/update-branch` (a PR's head branch) and ref-changing GraphQL mutations, are gated by
profile only (see [What it checks](#what-it-checks)). Deletes (`DELETE git/refs/...`, `DELETE
contents/...`), merges (`PUT pulls/<n>/merge`, `POST merges`) and fork syncs (`POST
merge-upstream`) are denied before any branch lookup (see [Hard denies](#hard-denies)); with a
method the gate can't expand they ask.

How the gate reads a call:

- Methods count in every spelling the gate reads elsewhere (`-X PATCH`, `-XPATCH`, `--method
  PATCH`, `--method=patch`); a call with fields or `--input` and no method is a `POST`.
- Fields count in every spelling: `-f`, `--raw-field`, `-F` and `--field`. For `-F`, gh reads
  `@<file>` values from the file (the gate does too, without surrounding whitespace) and fills in
  `{branch}` and its older spelling `:branch` (a whole word: `:branches` isn't it) with the
  current branch, as in the endpoint.
- With `--input`, gh sends the file as the body and the fields as query parameters: the gate checks
  both, and a body without the key counts as missing it.
- `ref` and `branch` parameters in the endpoint's own query string (`contents/<path>?branch=main`)
  are checked too, but never stand in for a missing body key: a contents write with `?branch=feat`
  and no `branch` field still writes the default branch.
- Several values (a field given twice, a duplicate JSON key) are all checked.
- A `branch` value given as a full ref (`refs/heads/main`, `heads/main`) counts as that branch. A
  ref that names neither `heads/` nor another `refs/` namespace (`ref=main`, which GitHub rejects)
  is checked as a branch.
- Case variants are read as follows: `refs/` case-sensitively, `heads/` and `tags/` in any case,
  branch names as written. Unverified against GitHub: whether the API reads variants such as
  `REFS/heads/main` in a `ref` field or `heads/Main` in a `git/refs` path as the protected branch.
- `{owner}/{repo}` resolve as for other calls; the clone's `refs/remotes/<remote>/HEAD` counts for
  the remote whose URL names the repository.

It asks because it can't tell the branch, as for unclear push targets:

- an `--input` file it can't read (missing, stdin, not a regular file, larger than 1 MB, not
  UTF-8), that isn't a JSON object or whose `ref`, `branch`, `base` or `new_name` isn't a
  non-empty string;
- an unexpanded name of any field (`-f "$K=main"`), or an unexpanded or empty value of the field
  that names the branch (`-f branch="$B"`, `` -f branch=`...` ``, `-f branch=`);
- a typed `-F` value gh sends as JSON `true`, `false`, `null` or a number, or `-F
  branch=@<file>` that can't be read;
- `{branch}` on a detached HEAD;
- a `POST git/refs` without a ref, and `PATCH` on `git/refs` without one in the endpoint;
- a `rename` call without its `new_name`;
- calls to `repositories/<id>/...` routes, as before.

The ask names the field the route reads (`-f new_name=<branch>` for a rename). Only a contents
write without its `branch` writes the default branch; for the other routes a body without the key
reads the fields given, or asks if there are none.

It asks because the branch gh sends may differ from the one it reads at hook time, unless a branch
it reads is protected anyway (then it denies):

- the shell may expand a word: a brace expansion in any field or in the endpoint
  (`-fbranch={feat,main}`, `-f{message=m,branch=main}`), a glob character (`*`, `?`, `[`) in a
  field name or in the value of the field that names the branch (`-f branch=ma?n`), `*` or `[` in
  the endpoint, and `?` in the endpoint where a file matches it or another command runs before the
  call or alongside it (a `?` otherwise starts the query string). The gate can't tell quoted words
  from unquoted ones, so this asks also for quoted ones;
- the branch comes from a file (an `--input` body, `-F branch=@<file>`) or from the current branch
  (`{branch}`, `:branch`), and another command runs before the call or alongside it, as for
  [pushes](#pushes-after-other-commands): it may change the file or switch the branch before gh
  runs (`printf main > b.txt && gh api ... -F branch=@b.txt`, `git switch -c main; gh api ... -F
  branch={branch}`). Run such a call in a command of its own; commands after it don't count;
- an earlier command of the line changes git's environment (`GIT_DIR`, `GIT_CONFIG*`, `HOME`, ...;
  see [Pushes after other commands](#pushes-after-other-commands)).

Changed in 0.7.1: before, `gh api` ref updates (`git/refs`), contents writes, branch merges
(`merges`), fork syncs (`merge-upstream`) and renames passed in every profile except
`contributor`, also to the default branch and to protected branches.

## Limits

The gate guards against mistakes, not against a determined adversary (see [Threat
model](#threat-model)). It reads the shell syntax that
agents write: chains (`&&`, `||`, `;`, `|`, newlines), subshells, command and process substitution
(also in double quotes), loops and conditionals (`do`, `then`, `{`, `!`, fish's `and`/`or`),
function bodies, coprocesses, `trap` strings, `VAR=value` prefixes, wrappers such as `env`, `sudo`,
`timeout` and `command`, `bash -c`, `eval`, `source` (as unknown), quotes and escapes in names,
redirections and git aliases. It does not see through scripts in files, functions defined elsewhere
(a call of `f` alone), `xargs` input or gh and glab aliases (`gh alias set`, `glab alias set`),
unknown command names in lines that name none of the three tools (`$CMD push`), and shell aliases
defined earlier in the line (`alias g=git; g push`, see
[#98](https://github.com/uniqueg/lloping-llama/issues/98)); variables assigned in a `{ ...; }` group
count as set. A `trap` set in an `eval` string is checked again where that string ends, not where
the line ends. A function body is read where it is defined, with the variables unknown and the
directory as unknown after a `cd` in it; where the function is called isn't followed, but what it
assigns stays unknown for the rest of the line. After a fish `function f` header or a body that
isn't a `{ }` group (`f() ( ... )`), the rest of the line counts as the body. Words that hold the
replace string of `xargs -I`, `-i` or `--replace` count as unexpanded, because xargs fills its input
in there (`echo main | xargs -I@ gh api .../git/refs/heads/@` asks). A quoted argument made only of
operator characters (e.g. `-o ";"`) splits the command there. Commands that switch the
branch through a runner the gate doesn't list (`uv run`, `npm run`, `npx`, `just`) don't count
before a push; shells, interpreters, `make` and scripts named by their path do.

The gate doesn't read these either:

- commands in the quoted string of a program other than a shell (`watch '...'`, `ssh host '...'`,
  `script -c '...'`) or of a shell in a variable (`V='sh -c'; $V '...'`), in a here-string (`bash <<<
  '...'`), and text piped into a shell (`echo '...' | bash`);
- a shell or a variable behind a program it doesn't know (`setsid sh -c '...'`, `setsid $V push`) or
  behind a wrapper in a variable;
- a command in an array (`"${CMD[@]}"`), and the values of a loop whose list is only partly known
  (`for V in 'gh pr merge' $L; do $V 5; done`);
- an unquoted variable inside an endpoint whose value it can't know, if that value holds options;
- files that other programs print (Python, `git show`), files copied into a root first, and files
  changed between the check and the call;
- `gh api` writes to routes without a word the gate takes for settings or access (see [Hard
  denies](#hard-denies)), e.g. the approval of a workflow run from a fork: the gate applies no
  profile to them, so only your permission rules and GitHub's own permissions hold there.

The gate reads files, the current branch and git settings when the hook runs, before any command of
the line; `git push` and `gh api` branch writes ask after a command that may switch the branch or
change push settings (see [Pushes after other commands](#pushes-after-other-commands) and [API
writes](#api-writes)).
Exported variables whose value comes from a command don't reach its git calls, and changes of git's
environment through a function or a file the shell reads at startup aren't seen. The variables it
checks are a deliberate subset: others that change what git reads (`GIT_OBJECT_DIRECTORY`,
`GIT_CEILING_DIRECTORIES`, `PATH`, `GIT_EXEC_PATH`, ...) aren't.

Here-document bodies are data (a PR body, a Python script), so they are taken out before the
command is read: their words neither make it unparsable nor count as commands. Two exceptions: when
a shell without `-c`, `source`, `.`, `eval` or `xargs` reads the body (the command with the `<<` or
one it pipes into: `bash <<EOF 2>&1`, `cat <<EOF | sh`), or the line goes on after the body (it
ends in `|`, `&&`, `||` or a backslash), the body is checked as commands; and command substitutions
in a body with an unquoted delimiter (`<<EOF`) are checked, because they run. A `<<` in a comment
or in arithmetic (`$((1<<2))`) is no here-document. A delimiter that isn't a plain word, one that
goes on past the quotes (`<<E"OF"`), or a missing delimiter line leaves the command as it is.
Backquotes and `$(...)` inside single quotes (also `$'...'`) are text, not substitutions. Bash 5.3's
`${ cmd; }` and `${| cmd; }` are read as substitutions too (since 0.17.1); they run in the line's own
shell, so after a `cd` in one the directory is unknown, and so are the variables it sets.

Changed in 0.8.1: before, a body counted as shell code when a shell, `source`, `.` or `eval` stood
anywhere in its line (`. env.sh; python3 - <<'EOF'`); now only the command with the `<<` and those
it pipes into count.

## Development

The hook is `hooks/profile-gate` (a Bash wrapper that picks the interpreter) and
`hooks/profile_gate.py`, with its parts in modules next to it, which it imports from its own
folder:

```text
Module                  Holds
----------------------  ------------------------------------------------------------------
profile_gate_common.py  the error type, action kinds, shell and git vocabulary the parts share
profile_gate_syntax.py  operator splitting, quote nesting in substitutions, here-document readers
profile_gate_switch.py  branch changers: commands that make a later push of the current branch ask
profile_gate_api.py     gh api and glab api endpoints, methods and gated-route matching
profile_gate_verbs.py   programs and subcommands it can't tell (see Commands it can't tell)
profile_gate_input.py   substitutions in gh api calls, and the files a command line prints
profile_gate_git.py     git option parsing and the risky options (see Git options)
profile_gate_guards.py  the guards' checks of rm, find, cluster tools and body files (see Guards)
```

At runtime, the modules import nothing from `profile_gate.py` (`profile_gate_switch.py` imports its
`Shell` type for type checking only), and only `profile_gate_switch.py`, `profile_gate_api.py` and
`profile_gate_verbs.py` import `profile_gate_common.py`; `profile_gate_git.py` imports none of them;
nor does `profile_gate_guards.py`. The tests (`tests/hooks/`) use local git repositories and a stub `gh`
first in `PATH`, and never call the real `gh`, `glab` or `ssh`.

`tests/replay_profile_gate.py` replays the git commands of Claude Code transcripts through two
versions of the gate and the text rules of a settings file, and reports how the asks and denies
change (`--help` lists its options); run it before a change of the git checks or of the rules.
With `--all-commands` it replays every Bash command, each with the subagent ID it ran under, for
changes of the guards.
See [Contributing](contributing.md) for the checks.
