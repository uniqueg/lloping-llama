# Reference

## Agents

```text
Agent                 Model    Tools                    Checks
--------------------  -------  -----------------------  -----------------------------------------------
adversarial-reviewer  inherit  Read, Grep, Glob, Bash   correctness, failure modes, concurrency,
                                                        security, accepted security risks
                                                        without a cited decision, resource
                                                        exhaustion, contracts
quality-reviewer      sonnet   Read, Grep, Glob, Bash   duplication, dead code, tests, consistency,
                                                        docs, simplicity, commit hygiene
contract-reviewer     inherit  Read, Grep, Glob, Bash   conventions library (via
                                                        conventions-for), breaking changes,
                                                        docs coverage, PR-body claims vs diff,
                                                        cited decisions vs decision records
```

All three take a repository path and a base ref (e.g. `origin/main`); the adversarial and contract
reviewers also take a PR number or a draft PR body, the contract reviewer optionally the path of
the project's decision records. They review only `git diff <base>...HEAD`, verify each
finding before reporting it, report at most 10 findings, and never edit, commit, push
or post. Their prompts make them read-only; their `Bash` tool is needed for `git diff` and for
running checks. Run them once, all three at the same time, before a PR outside the
light and feather lanes, which run none, is marked ready. See [Reviewers](reviewers.md).

## Skills

```text
Skill              Call                                          Overlay files
-----------------  --------------------------------------------  --------------------------------
align-repo         /lloping-llama:align-repo <owner/repo>        profiles.yaml,
                                                                 orgs/<org>/repo-policy.md,
                                                                 me/machine.md
architect          /lloping-llama:architect <topic>              none
code-reviewer      /lloping-llama:code-reviewer <PR or branch>   none
implement-issue    /lloping-llama:implement-issue <issue>        profiles.yaml (workflow tier;
                                                                 rights via the profile gate)
message-drafts     /lloping-llama:message-drafts <to> <about>    me/people.md; writes the
                                                                 to-do store's drafts
software-engineer  /lloping-llama:software-engineer <change>     profiles.yaml (workflow tier)
wind-down          /lloping-llama:wind-down [reason]             the project's state and
                                                                 decision records, the to-do
                                                                 board, memory, learnings list,
                                                                 notify command,
                                                                 me/preferences.md
```

`architect` designs cloud, zero-trust and standards-based architectures and writes ADRs.
`software-engineer` implements a change test first and ends in a draft PR; `implement-issue` does
the same for a GitHub issue, end to end, following the coding workflow of the
[rules](rules.md), and merges or reports as the repository's profile allows; as a subagent, it
hands back after the last push, and the main session watches CI and marks the PR ready.
For tools that delete data, it has the design reviewed before it writes code.
Its `scripts/codeowners.py <base>` prints the CODEOWNERS entries that cover the files changed since
`<base>` (GitHub's matching rules, read from the base's CODEOWNERS file). Before every merge or
hand-over of a merge, and after every `gh pr update-branch`, it runs `pr-mergeable` (see
[bin](#bin)) and merges only the head commit that passed. `code-reviewer` reviews someone else's
PR or branch read-only and reports to you: it leaves the bug hunt to Claude Code's `/code-review`,
checks scope, tests, architecture and docs itself, and adds a "Can it merge?" section from
`pr-mergeable`; for your own branch, use the [reviewer agents](reviewers.md).

`message-drafts` turns messages into unsent Slack drafts; see [Messages](messages.md).

`wind-down` ends a session before a quota reset, a break or a switch of profile so that nothing
lives only in it: it stops or finishes agents, pushes all work (draft PRs for unfinished work),
syncs the to-do board, updates the project's state and decision records, saves memory and
learnings, moves paused issues on the GitHub boards, checks that nothing is left, sends a push
notification, and reports what waits on whom, ending with one startup message to paste into the next
session (usually "Catch me up"). It writes no handover notes: it leaves everything where "Catch me up" in the next
session finds it (the state record, the boards, the open PRs). It acts only on this session's
agents and clones.

`align-repo` ships `scripts/export-settings.sh` (read-only export of repository settings, run by the
repository owner) and `scripts/bulk-template.sh` (a resumable, dry-run-by-default skeleton for bulk
changes that logs `WOULD CHANGE` or `CHANGED` with the result, sums up, and exits non-zero if a
change failed; convention `K-BULK`).

## bin

```text
Executable          Needs      Does
------------------  ---------  --------------------------------------------------------------
claude-statusline   bash, jq   status line: activity lamp, minutes since the last transcript
                               write, model, directory, 5-hour and 7-day usage with time to
                               reset; saves the status JSON to $CLAUDE_STATUS_DIR (default
                               /tmp/claude-<uid>/statusline) and the 7-day and 5-hour usage
                               with a timestamp to quota-<profile>/ and quota5h-<profile>/
                               <session>.json there, for the quota guard
agent-sweep         Linux,     autonomous cleanup of the agent clone root: build outputs,
                    python3    finished clones (after a rescue of unpushed work), recorded
                    >= 3.12,   resources; reports what it keeps and hands old dirs without
                    git        git and a full disk to a todo-store command; run hourly by a
                               systemd user timer
agent-ledger        POSIX,     records which agent owns which clone and resources
                    python3
                    >= 3.12
pinned-docs         python3    pinned-docs repos <org> --for <repo> --release <v>: per docs
                    >= 3.10,   repository from the overlay, the clone (below AGENT_CLONES,
                    $AGENT_    without checkout) and gh api search commands to run; pinned-docs
                    CLONES     scan --release <v> --name <name>... [--tracked
                               <owner>/<repo>=<url>] <owner>/<repo>=<clone>...: places in
                               the clones' git objects (or plain folders) that pin the
                               product, BLOCKING, TRACKED, CURRENT or AHEAD with path:line
                               (exit 1, advisory, if blocking); pinned-docs
                               procedure: the reviewers' procedure; see Reviewers; module in
                               lib/pinned_docs.py
conventions-for     python3    conventions-for [<repo> [<base>]] [--path <path>]...
                    >= 3.10,   [--artefact <kind>]... [--org <org>] [--overlay <dir>]: the
                    git        conventions library entries that apply to the paths changed
                               since <base> (uncommitted and untracked included), to named
                               paths or to named artefacts, across the kit, the overlay's person
                               and org layers and the repository's own guides, most
                               specific first (exit 1 if an entry is invalid); see
                               Conventions; module in lib/conventions_for.py
runbook-lint        python3    runbook-lint <file.md>...: lines of prose in the files' command
                    >= 3.10    blocks (convention K-RUNBOOK), only clear cases; exit 1 with
                               findings, 2 if a file can't be read; module in
                               lib/runbook_lint.py
pr-reply            python3    pr-reply --repo <owner>/<repo> --pr <n> --list: open review
                    >= 3.10,   threads (first comment ID, author, bot or user, path:line);
                    gh         pr-reply ... --comment <id> --body-file <file> [--no-resolve]:
                               replies to that comment's thread and resolves it if a bot
                               started it; only on PRs of the current gh user; reads the file
                               itself (regular UTF-8 file of at most 64 KiB, no symlinks or
                               secret-like paths) and sends it on stdin, so no gh call
                               uploads a file; permissions: see below the table; module in
                               lib/pr_reply.py
pr-mergeable        python3    pr-mergeable <owner>/<repo> <n> [--method squash|merge|rebase]:
                    >= 3.10,   one line per merge requirement (state, draft, conflicts,
                    gh         unresolved review threads with their authors, reviews, each
                               required check of the base branch's rules and classic
                               protection, other checks that fail or run, pending workflow
                               runs that may explain a block, signed commits, behind the base,
                               the merge method, GitHub's own verdict), each ok, BLOCKS or
                               UNKNOWN with the reason, plus notes, and a summary
                               naming the head commit checked; exit 1 if anything blocks or is
                               unknown, 2 on a usage error, 3 if gh fails; read-only gh api
                               calls (GET and GraphQL queries); see below the table; module in
                               lib/pr_mergeable.py. With --wait <minutes> [--reviewers
                               <login>,...|none]: the same report once CI and the automated
                               reviews are done, waiting can't help or the time is up (exit 4
                               if something is still awaited, 130 on Ctrl+C); module in
                               lib/pr_mergeable_wait.py
quota-limit         python3    quota-limit set [<percent>] [--five-hour <percent>] [--soft] |
                    >= 3.10    clear | show [--session <id>]: the weekly and 5-hour quota
                               cutoffs of the current session ($CLAUDE_CODE_SESSION_ID) for
                               the quota guard; see Hooks, "Quota cutoffs"; module in
                               hooks/quota_guard.py
claude-notify       bash, jq,  claude-notify "<message>": push notification via ntfy; the URL
                    curl       (and an optional token) come from ~/.config/claude-notify/config
                               (NTFY_URL=..., NTFY_TOKEN=...; override: CLAUDE_NOTIFY_CONFIG),
                               which Claude must not read; the title names the profile
                               ($PERSONA, else the suffix of CLAUDE_CONFIG_DIR=~/.claude-<name>)
```

The sweeper's Python package lives in `sweeper/` (standard library only, nothing to install); see
[Agent sweeper](sweeper.md).

The repo policy engine (`repo-policy`) lives in `policy/`; it isn't in `bin/` because it has
dependencies (PyYAML, jsonschema): install it with `pip install ./policy`. See
[Repo policy engine](policy.md).

Files in `bin/` are on the Bash tool's PATH while the plugin is enabled. Plugins can't set the
status line; see [Getting started](getting-started.md#add-the-status-line). The activity time uses
GNU `find -printf` and is left out where that is missing (e.g. macOS).

`pr-reply` writes to GitHub, so `templates/settings.example.json`, which allows only reads, leaves
it out. To let agents reply without a prompt, add `"Bash(pr-reply *)"` to `permissions.allow` in
your own settings. It runs `gh` with `gh`'s login: if your Bash tool runs in a sandbox that hides
`gh`'s config folder and lists `gh *` in `sandbox.excludedCommands`, list `pr-reply *` there too.
The settings example's `gh api` deny rules on file uploads (`*=@<path>`, `--input`) match only the
commands Claude types, not the `gh` calls `pr-reply` makes, and `pr-reply` accepts more paths than
they do (any path except the ones below), so its own checks are what protects your files:

- It refuses symlinks, hard-linked files, anything but regular files, files over 64 KiB, text that
  isn't UTF-8 or holds NUL bytes, and empty bodies.
- It refuses hidden names and hidden folders anywhere in the path (`.env`, `.netrc`, `.ssh/`,
  `.config/`, `.claude/`, `.docker/`, ...), except `.git/` and `.github/`; names matching `*.pem`,
  `*.key`, `id_*`, `*.p12`, `*.pfx`, `*credential*`, `*kubeconfig*`, `*.tfstate*`, `secret*` or
  `*token*`; Git's `config`, `config.worktree` and `FETCH_HEAD` inside `.git/`; and `/proc`,
  `/sys` and `/dev`. It checks the path as given, with symlinks resolved, and the file it
  actually opened (from `/proc/self/fd` on Linux, `F_GETPATH` on macOS); where the system can't
  tell which file was opened, it refuses.
- More folders: set `PR_REPLY_DENY_DIRS` (colon-separated absolute paths; `~` and `~/` expand to
  both `$HOME` and your account's home folder; symlinks are resolved), e.g. in the `env` block of
  your settings: `"PR_REPLY_DENY_DIRS": "~/private"`. A relative or `~user` entry is a usage
  error (exit status 2).
- `--list` prints a header line (`COMMENT AUTHOR KIND PATH`, tab-separated), then one line per open
  thread; without open threads, one line `no open review threads on <owner>/<repo>#<n>`.
- It replies to any thread of your own PR, but resolves only bot threads. Replying to a person's
  thread posts in your name: the global rules allow agents that only where the repository's profile
  or you allow posting. The [profile gate](profile-gate.md) doesn't see `pr-reply`'s `gh` calls.

`pr-mergeable` names every requirement that keeps a pull request from merging, because GitHub's
refusal ("base branch policy prohibits the merge") never names the failing rule. Run it before
every merge or hand-over of a merge, and again after every `gh pr update-branch`, which re-triggers
automated reviews (they may post new threads). It reads the rules of the base branch
(`rules/branches/<base>`) and the required checks of classic branch protection
(`branches/<base>`); classic protection's other settings (required reviews, signed commits) need
admin rights to read, so where only classic protection requires them, the `reviews` line shows
GitHub's review decision and the `github` line (`mergeStateStatus`) catches the rest:
`BLOCKED for a reason not checked above` means GitHub refuses for a reason the other lines don't
cover (e.g. a rule only bypass actors pass, required deployments). `UNKNOWN` means GitHub hasn't
computed mergeability yet: run it again a few seconds later. Open review threads and checks that
fail or still run always block, required or not, because the coding workflow merges only without
open threads and on green CI; the lines say whether the rules require them. A required check
pinned to an app counts only as a check run of that app, and only the newest run of a check
counts (a run that `cancel-in-progress` cancelled, or an older failed one, doesn't block). All checks
are read, 100 per call; if a later page can't be read, or the checks change meanwhile, a `checks` line
is `UNKNOWN` and says why: run it again. A workflow run can hold up the merge before any of its checks
is listed (e.g. a queued duplicate run on the same commit, or a fork's run that `needs approval to
run`): if a required check is missing or GitHub
says `BLOCKED`, and no listed check runs, `runs` lines name the head commit's unfinished workflow
runs, with the ID for `gh run view`. A login that may not read workflow runs (fine-grained tokens need
"Actions: read") gets a `note` instead, and the other lines still block; if the read fails for another
reason, the line is `UNKNOWN`. The `methods` line checks the
merge method (`--method`, default `squash`) against the rules (allowed merge methods, linear history)
and the repository's settings; classic protection's linear-history setting needs admin rights to
read, so with `--method merge` the line says so instead. Past 250 commits, which the REST API
doesn't list, a required `signatures` line is `UNKNOWN`; that one needs a look on GitHub, not a
rerun. The summary names the head commit it checked: merge only that
commit (`gh pr merge <n> --squash --match-head-commit <sha>`), so nothing pushed after the check
gets merged unchecked.

```text
$ pr-mergeable uniqueg/lloping-llama 174
ok      state      open
ok      draft      not a draft
ok      conflicts  no merge conflicts
ok      threads    no unresolved review threads (required by the rules)
ok      reviews    no review required
ok      checks     CI passed: success (required)
ok      signatures 1 commit, all verified (not required)
BLOCKS  behind     2 commits behind the base (up to date required); gh pr update-branch, then
                   run again (it re-triggers automated reviews)
ok      methods    squash allowed: merge, squash, rebase (rules allow merge, squash, rebase)
BLOCKS  github     BEHIND
uniqueg/lloping-llama#174 at 86833a3e413ffb2200126c86aad52ac15c777000: 2 blocking (behind,
github)
```

(The long lines are wrapped here; the command prints one line per requirement.)

`pr-mergeable --wait <minutes> <owner>/<repo> <n>` waits for CI and automated reviews, then prints the
same report once, with a line per automated reviewer and a note on why the wait ended. Run it as a
background command instead of `gh pr checks --watch`, `sleep` loops or review polls. It ends:

- when nothing is running any more: every check is done, no workflow run named by a `runs` line is
  queued or runs, the expected automated reviews are in, and no check started or finished in the last
  minute (some register only then);
- early, when waiting can't help: the PR is closed or merged, a required check failed, the head
  changed (check the new commits, then run it again), or the PR needs a new commit (conflicts,
  unsigned commits, behind a base that requires up-to-date branches; a draft that is behind still
  waits for its CI). If a check that isn't required failed, it waits for the other checks, but not
  for reviews;
- when the time is up.

It never waits for people. The automated reviewers to expect are bots whose review is requested and,
once the PR isn't a draft, bots that reviewed at least half of the last 10 merged PRs (among the last
30) by the same kind of author: a person or a bot. `--reviewers <login>,...` names them instead, and
`--reviewers none` waits for CI only. A review counts if it is about the head commit; a bot's reply in
a thread doesn't count. If a bot reviewed only an older commit, the check of its app on the head
decides, 2 minutes after it finished; a bot without such a check gets 5 minutes to review again. An
expected bot that posts that it can't review (e.g. its quota is used up) blocks: get the review
another way, or run the command with `--reviewers none`. The `autoreview` lines say which case it
was, and name bots that reviewed too few PRs to be expected.

A workflow run without a listed check (e.g. in a concurrency group) is awaited only if a `runs` line
names it; while GitHub doesn't say `BLOCKED` and no required check is missing, it isn't looked for. A
run that waits for a person (`waiting`, or `needs approval to run`) is named, not awaited; if only such
runs are left, missing required checks aren't awaited either.

```text
Exit  Meaning
----  -------------------------------------------------------------------------------------
0     nothing blocks the merge
1     something blocks or is unknown (on a draft always, for the draft line)
2     usage error
3     gh failed: on the first read, with an error that waiting can't cure, or still when the
      time was up (outages and rate limits in between are ridden out)
4     only with --wait: the time is up and something is still awaited
130   only with --wait: Ctrl+C
```

The last lines when an expected review didn't come:

```text
UNKNOWN autoreview review-bot: expected (reviewed 9 of the last 10 merged PRs by people), not
                   started
note    wait       time up after 15 min
example-org/example-repo#1 at 86833a3e413ffb2200126c86aad52ac15c777000: time up, still waiting for
reviews: review-bot
```

A report takes 7 calls, one more per further 100 checks and one more if it looks for workflow runs. A
wait costs one GraphQL query every 30 seconds (with the same additions), plus the first and the last
full report and one call to learn the reviewers. stderr gets a line at the start, every 5 minutes
and when a call fails.

`pr-mergeable` only reads, so you can allow it without a prompt (`"Bash(pr-mergeable *)"` in
`permissions.allow`). It runs `gh` with `gh`'s login: if your Bash tool runs in a sandbox that
hides `gh`'s config folder, list `pr-mergeable *` in `sandbox.excludedCommands`, as for `pr-reply`.

## Output styles

```text
Style  Selected as            Does
-----  ---------------------  ---------------------------------------------------------
Terse  lloping-llama:Terse    short terminal replies; full context only for decisions,
                              which go to the to-do board; to-dos as prerequisites and
                              exact steps; one line for background events; tables as
                              fixed-width text in code blocks; issue and PR
                              references as links with their titles
```

The style keeps Claude Code's coding instructions (`keep-coding-instructions: true`) and only
changes how Claude writes to you. It isn't applied automatically; select it as described in
[Getting started](getting-started.md#select-the-output-style).

## Hooks

```text
Hook                 Event       Matcher                                    Needs
-------------------  ----------  -----------------------------------------  ----------------------
slack_send_guard.py  PreToolUse  mcp__.*__slack_(send|schedule)_message$    python3 (3.10+),
                                                                            LLOPING_LLAMA_OVERLAY
                                                                            or _PEOPLE
```

The guard denies Slack sends that the people file doesn't allow and fails closed, on a timeout too
(Claude Code 2.1.295 or later); see
[Messages](messages.md#the-slack-send-guard-hook).

```text
Hook                Event                    Needs            Does
------------------  -----------------------  ---------------  ---------------------------------
exit_plan_guard.py  PreToolUse               python3 (3.10+)  holds the plan, once per turn,
                    (ExitPlanMode)                            while the user's last message
                                                              asks a question or offers material
```

Plan mode asks Claude to end every turn with a question or a plan. When you offer material ("I can
send you the papers") or ask Claude something, that rule can win: Claude says "yes, please" and
puts the plan up in the same turn, before the material has arrived. The guard reads your last
prompt from the session transcript and denies the first `ExitPlanMode` call of the turn when the
prompt holds:

- an offer: "I can/could send, share, paste, upload, forward ...", "I can give/get/show you ...",
  "I'm happy to share ...", "... if you need it", "let me know if you want ...", "want me to
  ...?", "do you want/need the ...?", or "here are the ..." as the last sentence with nothing
  attached (no image or document in the prompt, no `@` file mention, URL or path in the
  sentence). Descriptions don't count: "so that I can export ...", "a page where I can upload
  ...", "as a user, I can share ...", "the error says I can post ...", and neither do reports of the
  current state ("I can upload a PNG but the preview stays blank": sentences with "but", "not",
  "now", "currently", ...);
- a question for Claude: a sentence ending in `?` that starts with "why", "do/does/did",
  "is/are/was/were", "have/has/had", a negated form ("didn't", "isn't", ...), "should/shall I" or
  "any thoughts/objections/...", or asks for Claude's view ("what do you think", "your take",
  "would you prefer"). Requests phrased as questions ("can you ...?", "could you ...?", "how
  should we ...?", "do you mind ...?") don't count, and neither do questions when the prompt sends
  them into the plan ("cover that in the plan", "update the plan"), or quote words for the product
  ("a dialog that asks: do you want to save?"; your own "let me ask: ...?" still counts).

Code, inline code, block quotes and double-quoted passages are ignored, so quoted text from someone
else never counts. The denial tells Claude to answer or accept the offer in plain text and end its
turn. A second `ExitPlanMode` call in the same turn goes ahead, so a false hold costs one tool call,
not a turn: the denial also tells Claude to call `ExitPlanMode` again right away when the message
holds nothing open for it. The guard fails open: an unreadable transcript, unexpected input or an
error lets the call through, because a broken guard must not lock a session in plan mode.

A slash command or skill you type starts a turn of its own and is checked by its arguments; a
background task's notification starts a turn with nothing to check. So an offer from an earlier
turn never holds a later plan. Prompts over 40,000 characters (pasted logs) are checked at
their first and last 20,000 characters only.

The plugin registers the hook in `hooks/hooks.json`; nothing to configure. Only the last 8 MB and
5000 lines of the transcript are read: if the last prompt lies further back, the call goes ahead.
Two labelled corpora of synthetic prompts in `tests/corpus/` measure the rules
(`exit_plan_guard.jsonl`, used to build them, and `exit_plan_guard_heldout.jsonl`, written before
the code as a check; one fix came from it, so it no longer is fully independent). Measure them with:

```bash
python3 hooks/exit_plan_guard.py corpus tests/corpus/exit_plan_guard.jsonl \
  tests/corpus/exit_plan_guard_heldout.jsonl
```

It prints true and false holds and passes, precision, recall and the ids of misclassified
prompts, and exits with 1 if there are any. Only English phrasing is recognised.

```text
Hook          Event               Needs                      Does
------------  ------------------  -------------------------  ----------------------------------------
profile-gate  PreToolUse (Bash)   bash; python3 with PyYAML  denies or asks before pushes and merges
                                  or uv; gh (logged in)      (git, gh, glab; GitHub and GitLab) that
                                  for merge_asks and         the repository's profile doesn't allow,
                                  protected-branch lookups   before merges that touch guarded paths
                                  (else fallback names);     (merge_asks), and denies git pushes and
                                  ssh for SSH host aliases   gh api branch writes (refs, contents,
                                                             merges, syncs, renames) to default or
                                                             protected branches; asks for those
                                                             where other commands share the line
                                                             (any profile); denies gh api merges,
                                                             deletes, settings, secrets, access,
                                                             keys, webhooks, new and published
                                                             releases, deployment approvals,
                                                             GraphQL mutations outside an
                                                             allow-list and body files outside
                                                             allowed folders; denies or
                                                             asks before git options that run a
                                                             program, change config elsewhere,
                                                             force a push or write outside the
                                                             allowed folders
                                                             (PROFILE_GATE_WRITE_ROOTS); denies
                                                             deletes of the shared temporary
                                                             folder as a whole, cluster tools in
                                                             subagents without their own
                                                             kubeconfig and gh writes with a
                                                             missing or blank body file; opt-in
                                                             via LLOPING_LLAMA_PROFILES; blocks or
                                                             asks when it fails or times out
```

See [Profile gate](profile-gate.md).

```text
Hook                Event                     Needs                 Does
------------------  ------------------------  --------------------  ---------------------------------
pre-push-checks.sh  PreToolUse (Bash)         bash, jq, git,        on `git push`: runs semgrep and
                                              xargs; semgrep;       ast-grep on the files the branch
                                              ast-grep (optional)   changes and blocks the push on
                                                                    findings
deny-env-files.sh   PreToolUse (Read, Edit,   bash, jq              blocks file tools on `.env` and
                    Write, NotebookEdit,                            `.env.*` files (not
                    Grep)                                           `.env.example`) in every folder,
                                                                    also through symlinks and globs
claude-notify       Notification              bash, jq, curl;       push notification via ntfy when
                    (permission_prompt)       its config file       Claude waits for a permission;
                                                                    does nothing without a config
```

`pre-push-checks.sh` finds `git push` in any part of a command chain or group (`&&`, `||`, `;`,
`|`, `&`, `( )`, `{ }`), after `then`, `do`, `else` and `!`, variable assignments and the wrappers
`command`, `env`, `time`, `nohup` and `sudo`, with git's global options (`-C <dir>`,
`-c <key>=<value>`, ...) and quoted arguments; a `cd <dir>` earlier in the chain and `-C` set the
repository, relative to the session's directory. A directory that needs the shell to expand it
(`$VAR` other than `$HOME`, `$(...)`, `cd -`) leaves the directory as it was; a literal `-C`
directory it can't enter blocks the push. It doesn't see pushes inside scripts, aliases or
`sh -c` strings, and it splits on these characters even inside quotes, so
`git commit -m "a; git push"` is checked like a push. It compares `HEAD` with its merge base with
the remote's default branch (`origin/HEAD`, else `origin/dev`, `origin/main`, `origin/master`) and
runs the tools from the repository's top level. Semgrep uses `$SEMGREP_CONFIGS` (default
`p/python p/secrets`, fetched from the Semgrep registry; an empty value turns the defaults off)
plus the repository's `.semgrep.yml` or `.semgrep/`; it skips `.semgrep/` and `rule-tests/`, which
hold findings on purpose. ast-grep runs only in repositories with an `sgconfig.yml`. A missing
tool (jq and xargs included), or a semgrep error such as an unreachable registry or a broken rule,
is a warning, not a block: it goes to stderr and to Claude as context. ast-grep blocks on any
failure, a broken `sgconfig.yml` included. Fix findings, or suppress them inline with a
justification; don't bypass the hook.

`deny-env-files.sh` fails closed: without jq, or with input it can't parse, it blocks every file
tool call and says why. A glob is checked by its last part: brace groups are expanded, and each
alternative is checked as a name and as a pattern against common `.env` names, so `.env.prod`,
`.e*` and `.*` are blocked, while patterns that start with `*` or `?` and don't contain `env`
(e.g. `*.md`) pass. It can't see what a `Grep` over a whole directory reads; your own sandbox
settings (`sandbox.filesystem.denyRead`, e.g. `~/**/.env` and `~/**/.env.*` with `allowRead` for
`~/**/.env.example`) cover Bash and those cases (see [Gotchas](gotchas.md)).

`claude-notify` reads plain `KEY=value` lines (surrounding quotes, CRLF and a missing final
newline are tolerated), sends the message on stdin, so a message is never read as a file name,
and passes the headers in a curl config on a file descriptor, so the token isn't in its argv.

### Quota cutoffs

```text
Hook            Event                      Needs                 Does
--------------  -------------------------  --------------------  ---------------------------------
quota_guard.py  PreToolUse (Agent, Task,   python3 (3.10+); the  refuses new agents and workflows
                Workflow, SendMessage);    status line           at or above the weekly or the
                PostToolUse (all tools);   (claude-statusline)   5-hour quota cutoff; tells the
                UserPromptSubmit;                                session once when it crosses one;
                SessionStart                                     gives the current readings at
                                                                 session start
```

How much quota is left? `quota-limit show` prints both cutoffs and both current readings (used
percentage and reset time, or why there is none: no reading yet, stale with its age, window
reset since the last reading, unknown).

Agents that keep starting near the end of a quota can use it up: at the weekly limit you can't
send a last message, and at the 5-hour limit every session of the profile stops mid-work. The
guard enforces a cutoff for each limit instead of leaving it to a rule:

- The cutoffs are 98 % of the weekly quota and 95 % of the 5-hour quota, both hard limits. Each
  limit is checked on its own. For one session, set exact numbers with `quota-limit set
  <percent>` (weekly), `quota-limit set --five-hour <percent>` (5-hour) or both in one call; add
  `--soft` to make the cutoffs given soft. A later `set` keeps the cutoff it doesn't name.
  `quota-limit clear` goes back to both defaults and `quota-limit show` prints both cutoffs and
  the current readings. Claude runs these when you ask it to; the session comes from
  `CLAUDE_CODE_SESSION_ID` (pass `--session <id>` from another terminal). The numbers apply as
  they are: no margin is added.
- At or above a cutoff, `Agent`, `Task` and `Workflow` calls are denied with a reason that names
  every limit crossed. A soft limit lets running agents finish. A hard limit also tells the
  session to wind down now: start no new work, tell running agents to save their work and stop,
  save its state (the `wind-down` skill). At the weekly cutoff it leaves the rest for your last
  messages; at the 5-hour cutoff the reason says when the window resets (local time and minutes
  left), so the session resumes afterwards instead of cleaning up for the week. With both hard
  cutoffs crossed, the weekly advice wins. `SendMessage` is never denied, because the session
  needs it to stop its agents; at a hard cutoff it carries a reminder to use it only for that,
  not to hand out new work.
- After a tool call or on your prompt, the session gets one line of context when it crosses a
  cutoff, and again only after a new crossing of that limit (the usage fell below the cutoff,
  e.g. in a new window, the limit changed between soft and hard, or a 5-hour reading at or
  above the cutoff comes from a new window). The line names the newly crossed limits; its advice
  follows every limit above its cutoff, so a 5-hour crossing after the hard weekly one keeps the
  weekly wind-down. If Claude Code passes a subagent's `agent_id` to the hook (not yet confirmed
  in a live session), each subagent gets its own notice; otherwise subagents share the session's.
- At session start (also on resume, after `/clear` and compaction), the session gets one line of
  context with the current weekly and 5-hour readings and the command `quota-limit show`, e.g.
  `lloping-llama quota_guard: quota at session start: weekly 61 %, resets at 06:00 (in 75 h 3
  min); 5-hour 42 %, resets at 14:30 (in 2 h 5 min). ...`. Without any reading it says `no quota
  reading yet` and names the command; a reading the status line hasn't refreshed for 15 minutes
  is called stale, with its age; a broken one is unknown, with the reason. The line reads only
  local files and never fails the start: any error gives no line.

The percentages come from the status line, which writes each session's readings with a
timestamp to `quota-<profile>/<session id>.json` (weekly) and `quota5h-<profile>/<session
id>.json` (5-hour) in its status directory (`$CLAUDE_STATUS_DIR`, default
`/tmp/claude-<uid>/statusline`); `<profile>` is the name of `$CLAUDE_CONFIG_DIR` without leading
dots (`default` without it; keep it ASCII), so two profiles with different accounts don't mix.
A limit missing from the status (e.g. an account without a 5-hour limit) writes no reading.
Within a window the usage only rises, so the guard takes the highest current reading of the
profile per limit: an idle session that keeps showing an old, lower number can't hide a busy
one's. Session limits go to `quota-limits/<session id>.json` (the weekly cutoff at the top, the
5-hour one under `five_hour`) and notice states to `quota-notices/` next to it. All of these
live in a folder that Claude's sandbox can write to, so `quota-limit` needs no permission
prompt.

Set `LLOPING_LLAMA_QUOTA_GUARD=off` in your settings' `env` to turn the guard off, e.g. for an
account without a weekly limit in its status (then every new agent gets the "no reading"
warning).

The guard never asks and never allows on its own: it denies or only adds context, so it adds no
permission prompts and skips none. It fails open: without a current weekly reading (none
written, all older than 15 minutes, from before the weekly window reset or unreadable, or the
status directory is a link or not yours), new agents start and `SendMessage` goes ahead, with a
one-line warning in Claude's context, unless the 5-hour cutoff refuses them. A missing or
out-of-date 5-hour reading (none written, older than 15 minutes or from before the window's
reset) is normal for an account without that limit: only the weekly cutoff applies, without a
warning; a broken or unsafe one warns. An error in the hook lets the call through, with a
warning too. Its commands in `hooks/hooks.json` end in `|| true`, so even a missing script never
blocks. It runs after every tool call and costs a Python start each time (tens of milliseconds);
it writes only when a session crosses a cutoff. The status line refreshes the readings only
while a session shows it (`refreshInterval`); headless runs (`claude -p`) don't refresh them.

### PreCompact summary instructions

```text
Hook                        Event           Needs            Does
--------------------------  --------------  ---------------  ---------------------------------
precompact_instructions.py  PreCompact      python3 (3.10+)  prints standing instructions for
                            (manual, auto)                   the compaction summary
```

Added in 0.9.0. Before `/compact` and before automatic compaction, Claude Code has the model
summarise the conversation, and the summary replaces it. The hook's output becomes instructions for
that summary, in addition to Claude Code's default ones: keep the user's requests and limits
verbatim where short (agent limits, suspend or freeze notices; an instruction is dropped only when
a later one replaces it), the work in progress (uncommitted or unpushed changes, the error or test
at hand, the last step), agents with their ids and tasks, open pull requests with head, review
round and merge gate, pending decisions, questions and commitments, and the next step of each line
of work, each under its own heading; shorten tool output, file dumps and finished threads to a line
with a link. The text is in `hooks/compact-instructions.md` (one file, so it can be extended
later). Text you pass with `/compact <instructions>` also reaches the summary: Claude Code passes
it to the hook as `custom_instructions`, and the hook then adds a note that your text wins where
the two conflict.

The hook never blocks compaction and never asks: it always exits 0 and prints plain text only, and
its command in `hooks/hooks.json` ends in `|| true`, so even a missing script (which makes
`python3` exit 2, the code that blocks) lets compaction go ahead. A missing or unreadable
instructions file prints nothing, so compaction uses Claude Code's default instructions; output is
cut at 10,000 characters, Claude Code's cap for PreCompact output. The plugin registers the hook;
nothing to configure. When to use `/compact` and when `/clear`: see
[Gotchas](gotchas.md#agents-and-workflows).

## Workflows

```text
Workflow            Call                                  Args
------------------  ------------------------------------  ------------------------------------
pre-release-review  /lloping-llama:pre-release-review     {repo, since?, context?}
```

`pre-release-review` reviews a release candidate before the tag: a scout maps the repository (or
the changes since `since`), four reviewers check security, function, best practice and how the
parts work together, a fifth looks for docs in the org's docs repositories that pin the product at
an older version (release-blocking until a docs issue or PR exists; see
[Reviewers](reviewers.md#docs-elsewhere-that-pin-a-release)), an adversarial verifier tries to
refute each high and medium finding, and a last agent writes a ranked Markdown report with a
release recommendation. `repo` is the absolute
path of a clean checkout of the candidate; `context` is free text such as the version and the API
standard it implements, and must name the release version for the check of docs elsewhere
(without one, that check reports one low "not checked" finding). The agents don't change the
repository and post nothing; the functional reviewer runs the checks and the app locally, and
the docs reviewer clones docs repositories into a `pinned-<hex>` scratch directory below
`AGENT_CLONES` and removes it. Its findings skip the verifier: it confirms each place at its
file and line, and its clones are gone by then. Scratch data goes into `<repo>-review-scratch` next to
the checkout (returned as `scratch`); remove it after the review. Findings the verifier downgrades
to low are listed with the low ones. If the Workflow tool doesn't
find it by name, read `workflows/pre-release-review.js` and pass its text inline as `script` (see
[Gotchas](gotchas.md)).

## Rules and conventions

```text
Path                                    What
--------------------------------------  ---------------------------------------------------
rules/global.md                         generic global rules, imported from your user memory
conventions/                            the kit's conventions library: one entry per topic
                                        (K-GHA, K-RELNOTES, K-COMMIT, ...), README with the
                                        format; read by conventions-for (see Conventions)
```

Not loaded by the plugin; see [Rules](rules.md). Every session loads it, so it has a budget of
27,000 characters (`tests/test_rules_budget.py`); its procedures live in the skills, agents and
pages that run them ([Releases](releases.md) among them).

## Templates

```text
Path                                         What
-------------------------------------------  ----------------------------------------------
templates/overlay/                           the overlay structure (see the Overlay guide)
templates/overlay/profiles.yaml              the six profiles and example repositories
templates/overlay/me/rules.md                your additions to the kit's global rules
templates/overlay/me/people.md               people schema with send: draft | auto and the
                                             auto-send note
templates/overlay/me/collect-machine/        linux.sh (bash), macos.sh (sh/zsh/bash),
                                             windows.ps1 (PowerShell 5.1 and 7)
templates/overlay/me/conventions/            your layer of the conventions library
templates/overlay/orgs/example-org/          conventions/ (org layer of the conventions
                                             library, with an example entry),
                                             repo-policy.md
templates/overlay/projects/example-project/  state.md, decisions.md, runbooks/, drafts/,
                                             reports/
templates/systemd/                           agent-sweep.service (with placeholders) and
                                             agent-sweep.timer
templates/settings.example.json              base permissions for your user settings (see
                                             Rules, "Base settings")
```
