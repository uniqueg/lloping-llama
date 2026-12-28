# Gotchas

Workarounds for Claude Code's sandbox, shells and tools that cost round trips when you don't know
them. Each line says what goes wrong and what works. Copy the ones that apply into agent briefs.

## Sandbox and shell

- **The Bash tool may run zsh**, not bash: `$b:refs/…` applies zsh's `:r` modifier (write
  `${b}:refs/…`); an unquoted `$VAR` holding a command isn't word-split (use a function or an
  array); `--files $F` isn't split either, so a tool silently checks nothing. Write scripts with a
  `#!/usr/bin/env bash` shebang when word splitting matters.
- **Heredocs can fail** in the sandbox ("can't create temp file" on a read-only `/tmp`): write
  scripts and message files with the Write tool and run them by path.
- **`$TMPDIR` is shared by all agents** of a session: give body and message files unique names
  (repository and issue in the name) and absolute paths, or another agent commits or posts yours.
  For `gh api` body files, write the path out (`-F body=@/tmp/claude-<uid>/<name>`): the profile
  gate expands `$TMPDIR` from its own environment, which may differ from the sandbox's, and
  denies files outside `/tmp/claude-<uid>` and `PROFILE_GATE_FILE_ROOTS`.
- **Read-only config paths**: sandboxed Bash can't write paths in `denyWrite` (agent config,
  memory); use the Write and Edit tools, which go through the permission rules instead.
- **`.env.example` is readable**, every other `.env*` is denied (in your sandbox settings'
  `denyRead` and `allowRead`, and by the plugin's `deny-env-files.sh` hook): never work around
  the deny, and never test it by creating and reading such a file.
- **AppArmor can break the sandbox**: on Ubuntu 24.04 and later the `bwrap-userns-restrict` profile
  makes sandboxed commands fail with `apply-seccomp: write /proc/self/setgroups`. Disabling the
  profile needs root; until then run only read-only commands and `gh` outside the sandbox, no
  builds.
- **Package caches** outside the writable paths fail with EROFS: npm needs
  `npm_config_cache=$TMPDIR/npm` (or `--cache <dir>`), Playwright `PLAYWRIGHT_BROWSERS_PATH=<dir>`,
  Maven a per-run `settings.xml` for the proxy and `-Djava.io.tmpdir=$TMPDIR`. Each download host
  goes into the command's allowed domains.
- **Browsers in the sandbox**: headless Chrome crashes (`socket()` not permitted) and snap
  packages (e.g. Firefox) can't run at all; run them outside the sandbox. Snap tools can't write
  `$TMPDIR` either.
- **Missing tools** (e.g. helm, trivy, actionlint): download the checksum-verified release binary
  into `$TMPDIR/bin` instead of installing it.

## gh and GitHub

- **`gh` needs its login**, which the sandbox can't read: run it outside the sandbox, as a
  standalone command with `--repo <owner>/<repo>`, never chained after `cd`.
- **Body edits**: fetch an issue or PR body outside the sandbox and check that the file isn't
  empty (`test -s`) in the same command before `gh issue edit --body-file`; an empty fetch blanks
  the body.
- **Review threads** on your own PRs: list, reply to and resolve them with `pr-reply` (see
  [Reference](reference.md#bin)), not with `gh api` recipes.
- **GraphQL**: pass the query inline (`-f query='…'`) and keep it small; `-F query=@file` and
  large queries may be refused by the permission rules.
- **Labels**: `gh issue create --label "a,b"` takes one comma-separated string. `--blocked-by` and
  `--parent` (issue number or URL, also across repositories) work at creation; existing issues need
  the REST sub-issue calls or GraphQL (`addSubIssue`, `removeBlockedBy`). Removals go through
  GraphQL (`removeSubIssue`, `removeBlockedBy`): the profile gate denies every `gh api -X DELETE`.
- **Issue dependencies** of existing issues:
  `POST /repos/<owner>/<repo>/issues/<n>/dependencies/blocked_by` with the blocking issue's `id`
  (not its number); list them with `gh api repos/<owner>/<repo>/issues/<n>/dependencies/blocked_by`.
- **Single-select options of a project** (e.g. Status): changing them through the API replaces all
  options with new IDs and clears the field on every item. Change them in the UI.
- **After `gh issue transfer`**, board items and "blocked by" links follow with a delay: re-check for
  up to a minute before calling them lost.
- **`gh api` prints the error body on stdout** (e.g. "No parent issue found"): decide by the exit
  status, not by whether there's output.
- **A 401** from `gh` can pass on its own: retry before reporting a lost login. "Run gh auth
  login" means the profile's `GH_CONFIG_DIR` has no login: ask the user to log in.
- **`gh pr checks --watch | tail`** hides the exit status and the failures: read the whole output.
  Editing a PR body reruns CI (`edited`), and `gh pr ready` starts a new run that cancels the old
  one: watch the new run.
- **Commits through the contents API** (`gh api -X PUT …/contents/…`) are unsigned and fail a
  required-signatures rule: commit from a clone. A PR that is "BLOCKED" with green checks, or a
  merge refused with "base branch policy prohibits the merge": run
  `pr-mergeable <owner>/<repo> <n>` (see [Reference](reference.md#bin)), which names the failing
  requirement (threads, signatures, required checks, behind the base, merge method).
- **Unsigned commits of contributors** block a squash merge under required signatures:
  cherry-pick or `git merge --squash` onto your own signed branch with `--author` kept, and close
  theirs with thanks.
- **Automated reviewers**: Sourcery reviews only ready PRs, and a push dismisses its earlier
  approval; one `@sourcery-ai review` comment nudges a stuck check. Its scanner also flags
  deliberate semgrep rule-test inputs (`.semgrep/*.py`): ignore them in `.sourcery.yaml`.

## git

- **The sandbox can't read `~/.ssh`**: clone over HTTPS inside it, or over SSH outside it; push
  over SSH as a standalone command (`git push -u origin HEAD`).
- **A read-only `.git/config.lock`** can reappear in checkouts used by sandboxed sessions: create
  the branch first, then the worktree from it, or work in a separate clone.
- **Never `git stash` during a merge**: it drops `MERGE_HEAD`. For stacked PRs, after the lower one
  is squash-merged, merge the base branch into the upper one; don't rebase pushed branches.
- **`git fetch origin main "$b"`** leaves `FETCH_HEAD` on `main`: fetch one branch at a time.

## Hooks and pre-commit

- **pre-commit in the sandbox** drops `GIT_CONFIG_PARAMETERS` and tries to download toolchains:
  wrap it in a script that re-exports the git config as `GIT_CONFIG_KEY_<n>`/`GIT_CONFIG_VALUE_<n>`,
  or run the tools directly; put `PRE_COMMIT_HOME`, `XDG_CONFIG_HOME` and `SEMGREP_*` paths under
  `$TMPDIR`. Hook updates need the package index hosts in the allowed domains.
- **The push hook** calls `semgrep` and `ast-grep` from the PATH: with version-manager shims
  (e.g. mise's "No version is set for shim"), set a global version outside the sandbox.

## Python and docs

- **Write and Edit turn `\uXXXX` escapes into literal characters** (ruff RUF001): re-escape them
  and check with `grep -nP '[^\x00-\x7F]'`.
- **PyJWT** adds `typ: JWT` unless you pass `headers={"typ": None}`.
- **Coverage services** (e.g. Codecov patch and project checks) count as failures even when not
  required: run coverage locally to the project's threshold before pushing.

## Google Workspace

- **Slides with local images**: the Slides API inserts images only from public URLs. Don't share a
  Drive folder by link to get such URLs: that opens the files to anyone with the link. Export the
  template deck as `.pptx`, build the deck from it with `python-pptx`, which embeds local images,
  and upload it to Drive with conversion to Google Slides.

## Agents and workflows

- **"Completed" may mean paused**: an agent can show as completed while it waits for its own
  reviewer subagent. Ask it for its current status and let it continue; never add "do no further
  work", which stops it mid-task.
- **A saved workflow script** isn't always registered by name, and `scriptPath` may refuse it:
  read the file and pass its text inline as `script`.
- **A running workflow looks stuck**: its output file is written only at the end, so the file's size
  and time say nothing. Look at its live agents before you stop it; a stopped run continues with
  `resumeFromRunId`.
- **`/compact` or `/clear`**: `/compact` to continue the same work with a fresh context (the
  summary carries the state; the kit's PreCompact hook says what it must keep); `/clear` for a new
  topic, where the state comes from the to-do and project boards and the project's context files,
  not from the conversation. Nothing can run either command on its own: Claude Code offers no
  command or hook that starts them.
