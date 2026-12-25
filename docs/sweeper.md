# Agent sweeper

Agents leave clones, build outputs and local resources behind. Two commands keep the agent clone
root small without ever asking anything:

- `agent-ledger` records which agent owns which clone and which resources (kind clusters,
  containers, ports, namespaces) it created.
- `agent-sweep` runs hourly from a systemd user timer. It applies fixed rules, makes unclear cases
  safe (keeps them, or rescues the work before deleting) and logs every decision. What it keeps
  is reported with size, age and reason; what only you can decide (old directories without git,
  another user's files, a nearly full disk) becomes a to-do if you give it a to-do command.

Both are in the plugin's `bin/` (on the Bash tool's PATH while the plugin is enabled). They need
Python 3.12 or later as `python3`; `agent-sweep` also needs Linux (it reads `/proc`) and `git`.
Nothing is installed with pip. `gh`, `docker`, `kind`, `k3d` and `kubectl` are used when present.

## Safety guarantees

- **Unpushed work is rescued, never lost.** A clone whose work is not all on a remote is deleted
  only after 14 days without changes, and only after a rescue succeeded: a git bundle of its
  unpushed history plus a tarball of its uncommitted and untracked files. If the rescue fails, the
  clone stays.
- **Secrets are never copied.** Files that match the secret-like patterns (see
  [Rules](#rules), under Rescue) are left out of every rescue and only listed in its manifest. The patterns
  cover common credential files, not every possible secret: keep secrets out of agent clones, or
  name them so that they match. Rescue directories are mode 0700, their files 0600, and credentials in remote URLs
  are stripped from the manifest.
- **Clones with secret-like files are kept.** If a clone holds secret-like files that git does not
  hold unchanged (untracked, ignored or modified), a rescue would be incomplete, so the clone is
  never deleted; it is listed in `last-sweep.txt` for you to look at. Its build outputs are still
  cleaned. The same holds if unpushed commits contain secret-like paths.
- **Deletion goes through `.trash`, with an age.** A clone is first renamed to
  `<root>/.trash/<name>-<ns>`; if anything uses the old or new path after the rename, it is renamed
  back (or kept as `.trash/<name>-<ns>-kept`, never pruned). Other trash leftovers are removed one
  hour after the time in their name, and only if nothing uses them.
- **Read-only trees are deleted too.** Go's module cache and some tool caches make their files and
  dirs read-only; a delete adds owner read, write and search permission to the dirs inside the tree
  it removes when it has to, never outside. Dirs that another user owns (e.g. a cache a container
  wrote as `root`) can't be changed: that delete is skipped (not failed), `last-sweep.txt` names
  the full path once, and it goes into the review to-do (see [To-dos](#to-dos)) for you to remove
  by hand. Later sweeps only count it until it is gone.
- **Directories without git are never deleted**, whatever their name or age: they may hold data.
  Only their unambiguous caches go (see [Rules](#rules), under Build outputs). Those untouched for
  14 days are listed for you in `kept.txt` and in the review to-do.
- **Symlinks are never followed**: a build output is removed with its symlinks, never what they
  point to, and a target whose resolved parent lies outside the clone root is skipped.
- **Clones in use are never touched**: a process has its working directory, root, executable or an
  open file under the clone, a running container mounts it, or its ledger entry is `running` and
  the clone changed in the last 2 hours.
- **Build outputs of active clones are kept**: venvs, caches and `node_modules` go only after
  24 hours without activity in the clone, their own contents included (see
  [Rules](#rules), under Build outputs); over 85 % disk use after 2 hours, never sooner.
- **Only recorded resources are removed.** Unlabelled, unrecorded containers, clusters and
  namespaces are never touched, ports are only released in the ledger, and no process is killed.
- **Re-checked before every destructive step**: target inside the root, a fresh in-use scan, an
  unchanged fingerprint of HEAD and local refs, no change since planning, and a clean tree for
  safe clones.
- **Offline is safe**: without GitHub, pushes count as unverified, so nothing is deleted before
  14 days and never without a rescue.
- **One sweep at a time** (lock file), timeouts on every external call, and git runs with
  `--no-optional-locks`, `GIT_TERMINAL_PROMPT=0` and SSH `BatchMode`. The sweeper never writes to
  a clone's index and fetches with `gc.auto=0` and without tags, so it never makes a clone look
  active.

## Configuration

```text
Setting                 Where                    Default          Meaning
----------------------  -----------------------  ---------------  -------------------------------------
clone root              $AGENT_CLONES or --root  ~/agent-clones   directory that holds the agent clones
notification command    $AGENT_SWEEP_NOTIFY      (none)           called with one line of text as its
                                                                  last argument when the disk is over
                                                                  92 %, at most once a day; split like
                                                                  a shell command line (no shell runs),
                                                                  e.g. notify-send -u critical (quote
                                                                  the whole assignment in the unit)
to-do command           $AGENT_SWEEP_TODO        (none)           a command that takes `todo add` like
                                                                  todo-store (see below), e.g.
                                                                  todo-store; split like a shell
                                                                  command line; without it no to-dos,
                                                                  the lists are still in kept.txt
to-do project           $AGENT_SWEEP_TODO_       "" (several)     project key the to-dos carry
                        PROJECT
gh login                $GH_CONFIG_DIR           gh's default     used for PR and compare lookups
```

Sessions and agents that run `agent-ledger` must see the same clone root as the timer: if you use
another root than `~/agent-clones`, also export `AGENT_CLONES` for them (in your shell profile or
in the `env` block of Claude Code's `settings.json`). Otherwise `agent-ledger` writes to a ledger
that the sweeper never reads.

The ledger, logs, rescues and trash all live inside the clone root (`.ledger/`, `.rescue/`,
`.trash/`). Thresholds (idle times, disk limits, the list of build output names) are constants in
`sweeper/agent_sweeper/config.py`.

`agent-sweep` options: `--root DIR`, `--dry-run` (plan only, change nothing), `--plan-out FILE`
(dry run: write the plan there), `--cache FILE` (gh cache file), `--no-fetch`, `--offline` (no gh,
no remote calls).

## Install

The timer runs the commands from a clone of the kit that you keep current (with
`git -C ~/.local/share/lloping-llama pull --ff-only`). The block below creates it if it is missing.
Don't use the marketplace clone below `~/.claude/plugins/marketplaces/`: it is gone once you
[install the plugin from a checkout](getting-started.md#install-from-a-checkout), and the timer
would then fail. If your installed unit names that clone, run step 1 again.

The steps below are for `bash` or `zsh`; they are safe to re-run.
Both paths must be absolute and must not contain spaces, `%`, `$`, `|`, `&` or backslashes (the
unit templates are rendered with `sed`, and systemd expands `%` and `$` and splits on spaces).

**1. Render the unit templates and write a dry-run plan.** This enables nothing. The block runs in
a subshell that stops at the first failing step.

```sh
(
set -e
PLUGIN_DIR=~/.local/share/lloping-llama
CLONE_ROOT=~/agent-clones
test -e "$PLUGIN_DIR" || git clone https://github.com/uniqueg/lloping-llama.git "$PLUGIN_DIR"
test -x "$PLUGIN_DIR/bin/agent-sweep"
case "$PLUGIN_DIR$CLONE_ROOT" in *[[:space:]%\|\&\\\$]*) echo "unsupported character in a path" >&2; exit 1 ;; esac
mkdir -p "$CLONE_ROOT" ~/.config/systemd/user ~/.cache
sed -e "s|@PLUGIN_DIR@|$PLUGIN_DIR|g" -e "s|@CLONE_ROOT@|$CLONE_ROOT|g" \
  "$PLUGIN_DIR/templates/systemd/agent-sweep.service" >~/.config/systemd/user/agent-sweep.service
cp "$PLUGIN_DIR/templates/systemd/agent-sweep.timer" ~/.config/systemd/user/
systemctl --user daemon-reload
systemd-analyze verify --user ~/.config/systemd/user/agent-sweep.service ~/.config/systemd/user/agent-sweep.timer
# The timer runs with the unit's PATH, not your shell's: check the tools there
UNIT_PATH=$(sed -n 's/^Environment=PATH=//p' ~/.config/systemd/user/agent-sweep.service | sed "s|%h|$HOME|g")
env PATH="$UNIT_PATH" python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))'
env PATH="$UNIT_PATH" sh -c 'command -v git'
env PATH="$UNIT_PATH" sh -c 'for t in gh docker kind k3d kubectl todo-store; do command -v "$t" || echo "not on the unit PATH: $t"; done'
AGENT_CLONES=$CLONE_ROOT "$PLUGIN_DIR/bin/agent-sweep" --dry-run \
  --cache "$HOME/.cache/agent-sweep-dry-run-gh.json" --plan-out "$HOME/.cache/agent-sweep-plan.txt"
grep -q '; online$' ~/.cache/agent-sweep-plan.txt
sed -n '1,40p' ~/.cache/agent-sweep-plan.txt
)
```

If `python3` or `git` is missing on the unit's PATH, the block stops there; tools you use that
are reported as "not on the unit PATH" (e.g. installed through a version manager such as mise or
asdf) need their directory added to `Environment=PATH=` in the service.

The dry run takes a few minutes on many clones and prints a summary that starts with
`Agent sweeper DRY RUN (nothing changed)`. If the block stops at `grep`, the run was `OFFLINE`
(GitHub unreachable or gh not logged in): fix that and run the block again.

Edit `~/.config/systemd/user/agent-sweep.service` to set `AGENT_SWEEP_NOTIFY`,
`AGENT_SWEEP_TODO`, `AGENT_SWEEP_TODO_PROJECT`, `GH_CONFIG_DIR` or the `PATH` (git, gh, docker,
kind/k3d, kubectl and the to-do command must be on it), then `systemctl --user daemon-reload`.

Read the whole plan (`cat ~/.cache/agent-sweep-plan.txt`) and pin every clone an agent will still
reuse (`agent-ledger pin <clone>`; it also works for clones without a ledger entry) **before**
step 2. A pin lasts while the clone is in use: it expires once it is 7 days old and the clone has
had no activity for 7 days.

**2. Enable the timer.** Real sweeps start now: the first may run at once, then hourly.

```sh
systemctl --user enable --now agent-sweep.timer
systemctl --user list-timers agent-sweep.timer --no-pager
```

Results: `cat ~/agent-clones/.ledger/last-sweep.txt`; unit logs:
`journalctl --user -u agent-sweep.service -n 50 --no-pager`.

### Uninstall

This keeps the ledger, the log, the rescues and any trash leftovers (`.ledger`, `.rescue`,
`.trash` in the clone root); check `.rescue/*/manifest.json` before you delete them by hand.

```sh
systemctl --user disable --now agent-sweep.timer
rm -f ~/.config/systemd/user/agent-sweep.service ~/.config/systemd/user/agent-sweep.timer
systemctl --user daemon-reload
```

## Ledger for sessions and agents

The main session writes an entry before it launches an agent (the clone name is the directory name
in the clone root):

```sh
agent-ledger new example-repo-42 --repo example-org/example-repo --issue 42 --branch fix/42-x -d "fix #42"
```

Agents record what they start, and label the containers they run:

```sh
agent-ledger add-resource example-repo-42 kind-cluster example-repo-42
agent-ledger add-resource example-repo-42 k8s-namespace example --kubeconfig ~/agent-clones/example-repo-42/.kube/config
agent-ledger add-resource example-repo-42 port 8081
docker run --label agent-ledger=example-repo-42 ...
```

State changes: `agent-ledger set-state example-repo-42 ready` (PR ready), `handed-over`, `merged`.
Clones an agent will reuse: `agent-ledger pin example-repo-42` (undo with `--off`). The pin
expires once it is 7 days old and the clone has had no activity for 7 days (`PIN_EXPIRE`); pin
again to renew it.
`agent-ledger show` lists all entries, `agent-ledger show <clone>` prints one.

## Rules

**In use.** See [Safety guarantees](#safety-guarantees). In-use clones are never touched, nor
their resources.

**Last change.** The newest mtime in the clone outside disposable build outputs and `.git` (kept
build output dirs count), plus `.git/HEAD`, `index`, `logs/HEAD`, the stash and all refs except
remote-tracking ones (tags and notes count). The sweeper never counts its own fetches (they don't
fetch tags, which would land in `refs/tags`), and restores the parent's mtime after deleting a
build output.

**Build outputs.** `target/ node_modules/ .venv*/ venv/ __pycache__/ .tox .nox .mypy_cache .pytest_cache .ruff_cache
dist/ build/ site/ .next/ coverage/ htmlcov/ .nyc_output/ playwright-report/ test-results/
ms-playwright/ .uv-cache/ .npm-cache/ .pnpm-store/ .turbo/ .cache/ .tools/ .uvc/ .pc-cache/` at any
depth. In git clones also every Python virtual environment (a dir with a `pyvenv.cfg` file, e.g.
`.envs/docs`) whatever its name, kept like an ambiguous name unless git ignores it (`venv` is
ambiguous too: it may be a source package). Nothing inside
a virtual environment is removed on its own (e.g. `site-packages/coverage`): it goes as a whole or
not at all. Deleted only when the clone has had no activity for 24 hours (`BUILD_IDLE`), at once
for the ledger state `merged`, and above 85 % disk use once it has had no activity for 2 hours
(`PRESSURE_IDLE`). Activity here is wider
than the last change: writes anywhere inside the clone's build outputs (a package installed into
`.venv`, a test, lint or type check run that updates its cache, `node_modules`) and updates of the
ledger entry count too, so an agent that only runs tests, or waits for CI, a review or a
permission prompt, keeps its venv. Only writes count: running a program from a venv without
writing anything does not, so the window is long enough for an agent that waits overnight.
Timestamps later than the sweep inside build outputs (files unpacked from an archive) don't
count.

Kept if git
tracks files inside, if `git ls-files` fails, or if the name is ambiguous (`build`, `dist`, `site`,
`target`, `coverage`, `test-results`, ...) and git does not ignore the dir, as it may hold new
source files (it then also makes the tree dirty). A build output dir with a `.git` entry anywhere
below it (e.g. an editable install under `.venv/src`) is kept and marks the clone as nested, so the
clone is kept too; uv's cache dirs, pre-commit's hook repositories (`.cache/pre-commit`) and empty
`.git` marker files don't count. In directories
without git only the unambiguous caches go (`node_modules`, `.venv*`, `__pycache__`, tool caches),
never `build/`, `dist/` or `site/`; a virtual environment named `venv` goes too, one with another
name is walked like source there. Build outputs go in every idle clone, pinned, nested or kept for
any other reason too.

Changed after 0.17.1 (#175): `venv/` and `__pycache__/` count as build outputs, and pre-commit's
hook repositories no longer keep `.cache` and its clone.

Changed in 0.17.0 (issue #144): before, disk use above 85 % removed build outputs of clones
that changed minutes before, so agents lost their venvs and uv caches every hour while they
worked; and the walk entered virtual environments with other names than `.venv*` and removed
parts of them (`site-packages/coverage`). Now disk pressure needs 2 hours without activity, and
virtual environments are never removed in parts.

Changed in 0.6.2: before, build outputs went once the clone was unchanged for 2 hours outside its
build outputs, and at once for the ledger states `ready` and `handed-over` as well. Now they need
24 hours without activity, writes inside build outputs and ledger updates included, and only
`merged` removes them at once.

**Safe work.** A clean tree (untracked files inside untracked unambiguous caches don't count; a
dir git tracks is work whatever its name; ignored files are disposable), no stash, and every
commit of HEAD and all local refs (branches, tags, notes) reachable from a ref the remote has now
(`git ls-remote`, HTTPS first for GitHub, then the remote). Real runs first fetch the branches:
the remote's configured `refs/heads/` refspecs (all branches if there are none), with `--no-tags`
and `pruneTags` off, so local-only tags stay and fetched ones don't count as activity. They prune
only if the remote has no other refspecs (e.g. GitHub's `refs/pull/*`), whose refs would go too.
Without a successful fetch, a tracking ref counts only if GitHub's compare API confirms that the
branch's current tip still contains it. A local tip inside a PR head that is not local (e.g. after
"Update branch") is checked with GitHub's compare API.

**Work done.** Ledger state `merged`, or every work branch (non-default branch) has a merged or
closed PR, or is merged into a remote default branch and deleted there.

**Pins.** A pin keeps a clone from deletion (its build outputs still go). It expires once it is
older than 7 days (`PIN_EXPIRE`; pins made before the pin time was recorded count from the entry's
last update) and the clone has had no activity for 7 days (the activity that keeps build outputs).
The sweep then releases it in the ledger (`pinned` false, a `{"pin": "released"}` record in the
history; the entry's `updated` time stays), and the clone follows the other rules in the same
sweep. A deletion waits if the release does not happen (e.g. the clone was pinned again since
planning).

Changed after 0.17.1 (#175): before, a pin never expired, so clones that agents pinned and never
unpinned were kept forever.

**Delete clone.** Idle at least 2 hours, not pinned (or the pin expired), no live linked worktrees, no nested
repositories or submodules (their work is not covered by the checks, so such clones are kept), and
either safe and done, or untouched for 14 days. Safe clones are deleted without a rescue (all their
commits are on a remote; `BUNDLE_SAFE_CLONES = True` adds a bundle first). Unsafe clones always get
a rescue first, unless a complete rescue newer than the last change exists. Linked worktrees go
via `git worktree remove`. Directories without git are never deleted.

**Rescue.** Made for unsafe clones untouched for 7 days and before deleting an unsafe clone. It
goes to `.rescue/<clone>-<date>[-n]/` and holds:

- `repo.bundle`: the clone's **unpushed history only**: every local ref except remote-tracking
  ones (branches, tags, notes, `refs/stash`, ...), every older stash entry and HEAD, each under
  `refs/sweeper/`, minus what is reachable from the commits verified on the remote. No bundle is
  written when nothing is unpushed. Commits reachable only from reflogs (after `reset --hard`,
  rebase leftovers) are not rescued.
- `uncommitted.tar.gz`: uncommitted and untracked files except unambiguous caches and secrets.
- `manifest.json` (written last): what was rescued, the remote URL without credentials, the
  `excluded_secrets` and the restore commands.

Secret-like files match (in any case) `.env*` except `.env.example`, anything below `.kube/
.ssh/ .gnupg/ .docker/ .aws/ .azure/ .gcloud/` or `.config/gh/ .config/gcloud/ .config/hub/
.config/rclone/`, the names `.netrc .npmrc .pypirc .git-credentials .envrc .dev.vars
credentials.json service-account.json`, `secrets.yaml secrets.yml secrets.json` (except below a
`templates/` dir, as in Helm charts), kubeconfig files (`kubeconfig`, `kubeconfig-<x>`,
`kubeconfig_<x>`, optionally with `.yaml .yml .json .conf`; not source files such as
`kubeconfig.go`), names containing `.tfvars` or `.tfstate`, the suffixes `.pem .key .p12 .pfx .jks
.keystore .kubeconfig` and the prefixes `id_rsa id_ed25519 id_ecdsa`. A rescue protects the clone
only while its refs match the fingerprint in the manifest.
A rescue fails (and is removed) if git cannot list the uncommitted files, an untracked nested
repository is found, planning saw unpushed commits but no bundle results, or anything else goes
wrong; a directory without a manifest never counts as a rescue. Rescues older than 90 days are
pruned.

**Resources.** Only ledger-recorded ones, or docker containers and networks labelled
`agent-ledger=<id>` whose id has a ledger entry. Removed when the clone is gone or deleted, the
entry is `cleaned` or `merged`, or the clone and entry are idle for 24 hours. Kind and k3d clusters
go via their tool, else via docker labels. Namespaces only with a recorded kubeconfig whose current
context is `kind-*` or `k3d-*` and whose servers are all loopback hosts, so tunnels to real
clusters are never touched; the kubeconfig is read line by line, and anything unusual counts as not
local (the namespace is then only released in the ledger).

**Ledger.** Entries whose clone dir is gone are set `cleaned` after a 1-hour grace (sessions write
the entry before cloning); deleted clones' entries too. An entry that cannot be read keeps its
clone untouched, since it may have held a pin; an unknown state counts as `running`. Clones without
an entry follow the same rules from git, gh and mtimes.

**Disk.** Above 85 %: the build outputs of every clone without activity for 2 hours go
(`PRESSURE_IDLE`; the sweep runs hourly, and an agent at work writes into its clone far more
often). The same applies above 92 %. Above 90 %: the disk to-do (see [To-dos](#to-dos)). Above
92 %: one notification via `$AGENT_SWEEP_NOTIFY` (if set), at most once a day (also after a failed
attempt), without repository names.

## To-dos

With `$AGENT_SWEEP_TODO` set, a real sweep adds at most two kinds of to-dos (a dry run only plans
them):

- **Review** (`agent-sweep-review-<YYYYMMDD>`): directories without git untouched for 14 days
  (`NOGIT_REVIEW_AFTER`), with path, size, age and why they are kept, and paths that another
  user's files keep from being deleted. It comes when the list names a path the previous review
  to-do did not name, at most once in 7 days (`TODO_INTERVAL`). The sweeper never deletes these
  itself.
- **Disk** (`agent-sweep-disk-<YYYYMMDD>`): disk use above 90 % (`DISK_TODO`) after the sweep's
  deletions, with the 15 largest kept dirs and why they are kept; at most once a day
  (`TODO_DISK_INTERVAL`) when that list changed, else once in 7 days.

Each is one call `<command> todo add <id> --project <key> --title ... --why ... --time ...
--unblocks ... --details @<file> --read ... --text-file <file> --do ...`, the interface of
`todo-store` (see [Overlay](overlay.md#the-to-do-store-optional)). The sweeper records the time
of every attempt in `state.json`, so a broken command cannot add one every hour, and the paths only
once the to-do was added (an ID that exists already counts as added), so after a failure the same
list comes again at the next interval; the failure is in `sweep.log`. Without the command, the
same lists are in `kept.txt`.

## Outputs

All in `<root>/.ledger/`:

- `sweep.log`: one JSON line per decision (`ts action clone target reason bytes status detail`;
  dry runs do not log), rotated at 5 MB.
- `last-sweep.txt`: a one-screen summary (freed GB, rescues, totals per action and skip reason),
  the clones kept for secret-like files and `.trash/*-kept` entries to review by hand, paths with
  another user's files (the first time only), the 15 largest kept dirs, and the first five
  failures with their whole error, including the failing path (the rest are in `sweep.log`).
- `kept.txt`: every clone dir still there after the sweep, largest first, with its size after
  this sweep's deletions, the time since its last change and why it is kept (pinned, unsafe work,
  nested repositories, secret-like files, no git repository, a deletion skipped at the last check,
  ...). A dry run appends the planned version to the plan.
- `gh-cache.json`: gh answers (1 hour for open PRs, 30 days for final ones while a PR head is still
  the branch tip, compare results for good).
- `state.json`: the time of the last disk notification, the last to-do of each kind (time and
  paths) and the known paths with another user's files.

## Restore a rescue

Rescues hold only unpushed history and never secrets, so a restore starts from the remote (its URL
is in `manifest.json`, which also lists the exact commands):

```sh
R=~/agent-clones/.rescue/<clone>-<date>
D=~/agent-clones/<clone>-restored
git clone <remote-url> "$D"
if [ -f "$R/repo.bundle" ]; then git -C "$D" fetch "$R/repo.bundle" 'refs/sweeper/*:refs/rescued/*'; fi
if [ -f "$R/uncommitted.tar.gz" ]; then tar -xzf "$R/uncommitted.tar.gz" -C "$D"; fi
```

Everything comes back under `refs/rescued/`: HEAD (also a detached one) as `refs/rescued/HEAD`,
branches as `refs/rescued/refs/heads/<name>`, the newest stash entry as `refs/rescued/refs/stash`
and older ones as `refs/rescued/stash/1`, `refs/rescued/stash/2`, ...
(`git -C "$D" stash apply refs/rescued/stash/1`). The bundle needs the commits it builds on, which
were on the remote when the rescue was made; if those were force-pushed away since, the fetch
reports missing prerequisites. Secret-like files were never copied and are gone with the clone
(clones that had any unsaved ones are kept instead).

## Development

```sh
cd sweeper
python3 -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest
```

The suite needs no network, docker or gh: `/proc`, docker, gh and disk usage are injected; git
runs for real on temporary repositories. Coverage must stay at 100 % (CI job `sweeper`).
