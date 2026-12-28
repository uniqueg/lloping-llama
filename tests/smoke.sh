#!/usr/bin/env bash
# Smoke tests of the plugin's shell scripts: the status line, the align-repo
# scripts, the Linux machine-file collector, the hooks and the version check;
# and a syntax check of the workflow scripts and a stub run of pre-release-review
# (with node, if installed). Needs
# bash, jq; touches no network and no GitHub (a stub `gh` is put first on the
# PATH).
#
# Usage: bash tests/smoke.sh   (from the repository root; CI job `smoke`)
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "${work:?}"' EXIT
failures=0

pass() { printf 'ok    %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1"; failures=$((failures + 1)); }
check() { local name=$1; shift; if "$@"; then pass "$name"; else fail "$name"; fi; }
# fails <command...>: the command exits non-zero
fails() { ! "$@" >/dev/null 2>&1; }
# lacks <text> <output>: the output doesn't contain the text (any case)
lacks() { ! grep -qiF -- "$1" <<<"$2"; }

# Status line: renders model, directory and usage, and saves the status JSON
status='{"session_id":"s1","model":{"display_name":"Opus"},"workspace":{"current_dir":"/x/repo"},"rate_limits":{"five_hour":{"used_percentage":42.5,"resets_at":4102444800}}}'
out=$(CLAUDE_STATUS_DIR="$work/status" bash "$root/bin/claude-statusline" <<<"$status")
check "statusline shows model, directory and usage" grep -q 'Opus · repo · 5h .*42%' <<<"$out"
check "statusline saves the session status" test -s "$work/status/s1.json"
check "statusline saves latest.json" cmp -s "$work/status/s1.json" "$work/status/latest.json"
check "statusline writes no weekly reading without a weekly reading" \
    test -z "$(find "$work/status" -maxdepth 1 -name 'quota-*')"
check "statusline writes the 5-hour reading" \
    jq -e '.used_percentage == 42.5 and .resets_at == 4102444800' \
    "$work"/status/quota5h-*/s1.json
weekly='{"session_id":"s1","rate_limits":{"seven_day":{"used_percentage":97.5,"resets_at":4102444800}}}'
CLAUDE_CONFIG_DIR=/x/.work CLAUDE_STATUS_DIR="$work/status" bash "$root/bin/claude-statusline" \
    <<<"$weekly" >/dev/null
check "statusline writes the weekly reading per profile" \
    jq -e '.used_percentage == 97.5 and (.updated_at | type) == "number"' \
    "$work/status/quota-work/s1.json"
out=$(CLAUDE_STATUS_DIR="$work/status" bash "$root/bin/claude-statusline" <<<'not json')
check "statusline survives invalid input" grep -qx '.* status unavailable' <<<"$out"
ln -s "$work/status" "$work/status-link"
out=$(CLAUDE_STATUS_DIR="$work/status-link" bash "$root/bin/claude-statusline" <<<"$status")
check "statusline refuses a symlinked directory" grep -q 'unsafe' <<<"$out"

# export-settings.sh: usage errors without arguments or without an owner
scripts=$root/skills/align-repo/scripts
check "export-settings needs arguments" fails bash "$scripts/export-settings.sh"
check "export-settings needs owner/repo" fails bash "$scripts/export-settings.sh" repo-only "$work/export"

# export-settings.sh against a stub gh: writes files, counts errors
mkdir -p "$work/bin"
cat >"$work/bin/gh" <<'EOF'
#!/usr/bin/env bash
# Stub: rulesets and environments are denied (403), vulnerability alerts
# fail (500), classic protection is absent (404) or not on the plan (403);
# list calls print what their --jq filter would
case "$*" in
  *rulesets*|*environments*) echo "gh: Forbidden (HTTP 403)" >&2; exit 1 ;;
  *vulnerability-alerts*) echo "gh: Server Error (HTTP 500)" >&2; exit 1 ;;
  *permissions.admin*) echo "${STUB_ADMIN:-true}" ;;
  *immutable-releases*) echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;;
  *branches/main/protection*) echo "gh: Branch not protected (HTTP 404)" >&2; exit 1 ;;
  *branches/dev/protection*) echo "gh: Upgrade to GitHub Pro or make this repository public (HTTP 403)" >&2; exit 1 ;;
  *--paginate*actions/secrets*) printf 'A\nB\n' ;;
  *--paginate*) ;;
  *default_branch*) echo '{"default_branch": "main"}' ;;
  *) echo '{}' ;;
esac
EOF
chmod +x "$work/bin/gh"
set +e
out=$(PATH="$work/bin:$PATH" bash "$scripts/export-settings.sh" example-org/example-repo "$work/export" 2>&1)
rc=$?
set -e
check "export-settings fails on denied reads" test "$rc" -ne 0
check "export-settings reports 3 errors" grep -q '(3 errors)' <<<"$out"
check "export-settings records no alert state on a 500" test ! -e "$work/export/dependabot-alerts.json"
check "export-settings treats 404 and plan 403 as no classic rule" \
  fails ls "$work/export"/classic-protection-*
check "export-settings exports immutable releases as off on a 404" \
  test "$(jq -c . "$work/export/immutable-releases.json")" = '{"enabled":false}'
out=$(STUB_ADMIN=false PATH="$work/bin:$PATH" bash "$scripts/export-settings.sh" \
  example-org/example-repo "$work/export2" 2>&1) || true
check "export-settings doesn't call immutable releases off without admin access" \
  test ! -e "$work/export2/immutable-releases.json"
check "export-settings reports the hidden setting" grep -q '(4 errors)' <<<"$out"
check "export-settings lists all names" test "$(jq -c . "$work/export/actions-secrets.json")" = '["A","B"]'
check "export-settings lists empty names as []" test "$(jq -c . "$work/export/actions-variables.json")" = '[]'
check "export-settings writes general.json" test -s "$work/export/general.json"

# bulk-template.sh: dry run changes nothing, stops on an unknown kind
cp "$scripts/bulk-template.sh" "$work/bulk.sh"
printf '# id\trepo\tkind\targ\n1\texample-org/r\tunknown-kind\tx\n' >"$work/bulk.actions.tsv"
set +e
out=$(bash "$work/bulk.sh" 2>&1)
rc=$?
set -e
check "bulk-template stops on an unexpected state" test "$rc" -ne 0
check "bulk-template logs the stop" grep -q '^.* STOP  1 ' "$work/bulk.log"
check "bulk-template dry run records no state" test ! -s "$work/bulk.state"

# bulk-template.sh: a kind whose first step fails is not recorded as done,
# and a last line without a newline is still read
awk '/case \$kind in/ { print; n++; print (n == 1 ? "    ok|two) return 0 ;;\n    had) return 10 ;;\n    bad) out=$(false); return 10 ;;" : "    ok) cat; echo \"labelled $arg\"; echo \"url $arg\" ;;\n    two) echo \"no access\" >&2; false; echo second ;;"); next } { print }' \
  "$scripts/bulk-template.sh" >"$work/bulk2.sh"
printf '1\texample-org/r\tok\tx\n2\texample-org/r\ttwo\tx' >"$work/bulk2.actions.tsv"
bash "$work/bulk2.sh" >/dev/null 2>&1 || true
check "bulk-template reads a last line without newline" grep -q 'WOULD CHANGE 2 ' "$work/bulk2.log"
check "bulk-template dry run sums up what it would change" \
  grep -q 'END   dry run: 2 would change, 0 already done, 0 failed' "$work/bulk2.log"
check "bulk-template dry run claims no change" fails grep -qE ' CHANGED |[0-9] changed' "$work/bulk2.log"
set +e
bash "$work/bulk2.sh" --apply >/dev/null 2>&1
rc=$?
set -e
check "bulk-template stops when an earlier step fails" test "$rc" -ne 0
check "bulk-template records only the action that succeeded" test "$(cat "$work/bulk2.state")" = 1
check "bulk-template says what it changed, with the result" \
  grep -q ' CHANGED 1 example-org/r ok x: labelled x; url x$' "$work/bulk2.log"
check "bulk-template says why a change failed" \
  grep -q ' FAIL  2 example-org/r two x (exit 1): no access$' "$work/bulk2.log"
check "bulk-template sums up a run that stopped" \
  grep -q 'END   apply: 1 changed, 0 already done, 1 failed' "$work/bulk2.log"
printf '3\texample-org/r\tbad\tx\n' >"$work/bulk2.actions.tsv"
set +e
bash "$work/bulk2.sh" --apply >/dev/null 2>&1
rc=$?
set -e
check "bulk-template stops when a check fails" test "$rc" -ne 0
check "bulk-template doesn't skip a failed check" fails grep -qx 3 "$work/bulk2.state"

# bulk-template.sh: an action that reads stdin doesn't swallow the actions
# after it, a finished run exits 0, and a re-run counts what is done
printf '4\texample-org/r\tok\tx\n5\texample-org/r\tok\ty\n' >"$work/bulk2.actions.tsv"
check "bulk-template exits 0 when all changes succeed" \
  bash "$work/bulk2.sh" --apply
check "bulk-template runs the actions after one that reads stdin" grep -qx 5 "$work/bulk2.state"
out=$(bash "$work/bulk2.sh" --apply)
check "bulk-template re-run reports nothing changed" \
  grep -q 'END   apply: 0 changed, 2 already done, 0 failed' <<<"$out"

# bulk-template.sh: what was already right is reported as such
printf '6\texample-org/r\thad\tx\n' >"$work/bulk2.actions.tsv"
out=$(bash "$work/bulk2.sh")
check "bulk-template dry run reports what is already done" grep -q ' SKIP  6 .*(already done)' <<<"$out"
check "bulk-template dry run counts what is already done" \
  grep -q 'END   dry run: 0 would change, 1 already done, 0 failed' <<<"$out"
check "bulk-template dry run doesn't record it" fails grep -qx 6 "$work/bulk2.state"
out=$(bash "$work/bulk2.sh" --apply)
check "bulk-template counts what is already done" \
  grep -q 'END   apply: 0 changed, 1 already done, 0 failed' <<<"$out"
check "bulk-template records what is already done" grep -qx 6 "$work/bulk2.state"
check "bulk-template rejects an unknown argument" fails bash "$work/bulk2.sh" --aply

# Linux collector: no identity by default, identity on request
if [[ $(uname -s) == Linux ]]; then
  collector=$root/templates/overlay/me/collect-machine/linux.sh
  out=$(bash "$collector")
  check "collector prints the OS" grep -q '^- OS: ' <<<"$out"
  check "collector hides the home path" lacks "$HOME" "$out"
  check "collector hides the host name" lacks "$(hostname)" "$out"
  out=$(bash "$collector" --with-identity)
  check "collector shows identity on request" grep -qF -- "- User: $(id -un)" <<<"$out"
  check "collector rejects unknown options" fails bash "$collector" --bogus
fi

# profile-gate wrapper: silent without a profiles file and for ungated
# commands; deny for a gated one with PyYAML (ask naming PyYAML without it
# and without uv); ask when the interpreter fails
gate=$root/hooks/profile-gate
profiles=$root/templates/overlay/profiles.yaml
merge='{"tool_name":"Bash","tool_input":{"command":"gh pr merge 1 -R upstream-org/x"},"cwd":"/","session_id":"smoke"}'
out=$(env -u LLOPING_LLAMA_PROFILES bash "$gate" <<<"$merge")
check "profile-gate is silent without profiles" test -z "$out"
out=$(LLOPING_LLAMA_PROFILES=$profiles bash "$gate" <<<'{"tool_name":"Bash","tool_input":{"command":"ls"}}')
check "profile-gate is silent for ungated commands" test -z "$out"
# PYTHONSAFEPATH keeps the script's folder off sys.path, where the gate's
# parts (profile_gate_*.py) live
out=$(PYTHONSAFEPATH=1 LLOPING_LLAMA_PROFILES=$profiles bash "$gate" <<<'{"tool_name":"Bash","tool_input":{"command":"ls"}}')
check "profile-gate imports its parts with PYTHONSAFEPATH" test -z "$out"
out=$(LLOPING_LLAMA_PROFILES=$profiles LLOPING_LLAMA_STATE_DIR=$work/gate bash "$gate" <<<"$merge")
if python3 -c 'import yaml' >/dev/null 2>&1 || command -v uv >/dev/null 2>&1; then
  check "profile-gate denies a contributor merge" grep -q '"permissionDecision": "deny"' <<<"$out"
else
  check "profile-gate asks for PyYAML" grep -q 'PyYAML is missing' <<<"$out"
fi
mkdir -p "$work/nopython"
printf '#!/bin/sh\nexit 1\n' >"$work/nopython/python3"
chmod +x "$work/nopython/python3"
out=$(PATH="$work/nopython:/usr/bin:/bin" LLOPING_LLAMA_PROFILES=$profiles bash "$gate" <<<"$merge")
check "profile-gate asks when python3 fails" grep -q 'the hook failed to run' <<<"$out"

# deny-env-files.sh: blocks .env and .env.* by path, symlink and glob, and on
# broken input; lets other files and a path-less Grep through
deny=$root/hooks/deny-env-files.sh
hook_rc() { set +e; bash "$deny" <<<"$1" >/dev/null 2>&1; local rc=$?; set -e; echo "$rc"; }
check "deny-env blocks .env" test "$(hook_rc '{"tool_input":{"file_path":"/x/.env"}}')" = 2
check "deny-env blocks .env.local" test "$(hook_rc '{"tool_input":{"file_path":"/x/.env.local"}}')" = 2
check "deny-env blocks a notebook path" test "$(hook_rc '{"tool_input":{"notebook_path":"~/.env"}}')" = 2
ln -s "$work/.env.secret" "$work/harmless.txt"
check "deny-env follows symlinks" \
  test "$(hook_rc "{\"tool_input\":{\"file_path\":\"$work/harmless.txt\"}}")" = 2
check "deny-env blocks an .env glob" test "$(hook_rc '{"tool_input":{"glob":"**/.env*"}}')" = 2
check "deny-env allows .envrc globs" test "$(hook_rc '{"tool_input":{"glob":"**/.envrc"}}')" = 0
check "deny-env allows other files" test "$(hook_rc '{"tool_input":{"file_path":"/x/env.md"}}')" = 0
check "deny-env allows a path-less Grep" test "$(hook_rc '{"tool_input":{"pattern":"x"}}')" = 0
check "deny-env blocks broken input" test "$(hook_rc 'not json')" = 2
check "deny-env allows .env.example" \
  test "$(hook_rc '{"tool_input":{"file_path":"/x/.env.example"}}')" = 0
check "deny-env blocks a *env glob" test "$(hook_rc '{"tool_input":{"glob":"*env"}}')" = 2
check "deny-env blocks a brace glob" \
  test "$(hook_rc '{"tool_input":{"glob":"{.envrc,.env}"}}')" = 2
for g in .env.production '.e*' '.*' '{.e,x}{nv,y}' '**/.env.staging'; do
  check "deny-env blocks the glob $g" \
    test "$(hook_rc "$(jq -n --arg g "$g" '{tool_input: {glob: $g}}')")" = 2
done
check "deny-env allows *.md" test "$(hook_rc '{"tool_input":{"glob":"**/*.md"}}')" = 0
check "deny-env allows *.environment.ts" \
  test "$(hook_rc '{"tool_input":{"glob":"**/*.environment.ts"}}')" = 0
mkdir -p "$work/no-jq"
for tool in cat basename realpath; do ln -s "$(type -P "$tool")" "$work/no-jq/$tool"; done
set +e
out=$(PATH="$work/no-jq" "$(command -v bash)" "$deny" <<<'{"tool_input":{"file_path":"/x/a.md"}}' 2>&1)
rc=$?
set -e
check "deny-env blocks without jq and says why" test "$rc:$(grep -c 'needs jq' <<<"$out")" = 2:1

# pre-push-checks.sh: ignores other commands; on `git push` (also with -C,
# relative to the session's directory) runs semgrep on the changed files and
# blocks on findings; warns when semgrep is missing
push=$root/hooks/pre-push-checks.sh
repo=$work/push-repo
git init -q --bare "$work/push-remote.git"
git init -q -b main "$repo"
git -C "$repo" -c user.name=t -c user.email=t@example.invalid -c commit.gpgsign=false \
  commit -q --allow-empty -m init
git -C "$repo" remote add origin "$work/push-remote.git"
git -C "$repo" push -q origin main
git -C "$repo" checkout -q -b feature
printf 'x = 1\n' >"$repo/new.py"
git -C "$repo" add new.py
git -C "$repo" -c user.name=t -c user.email=t@example.invalid -c commit.gpgsign=false \
  commit -q -m change
mkdir -p "$work/semgrep-bin"
# shellcheck disable=SC2016 # the stub expands $PWD and $*, not this shell
printf '#!/bin/sh\necho "$PWD $*" >"%s/semgrep.args"\necho "finding in new.py"\nexit 1\n' "$work" \
  >"$work/semgrep-bin/semgrep"
chmod +x "$work/semgrep-bin/semgrep"
push_rc() {
  set +e
  PATH="$work/semgrep-bin:$PATH" bash "$push" <<<"$1" >"$work/push.out" 2>&1
  local rc=$?
  set -e
  echo "$rc"
}
check "pre-push ignores other commands" \
  test "$(push_rc "{\"tool_input\":{\"command\":\"git status\"},\"cwd\":\"$repo\"}")" = 0
check "pre-push blocks on semgrep findings" \
  test "$(push_rc "{\"tool_input\":{\"command\":\"git push -u origin HEAD\"},\"cwd\":\"$repo\"}")" = 2
check "pre-push shows the findings" grep -q 'finding in new.py' "$work/push.out"
check "pre-push scans only the changed files" grep -q 'new.py$' "$work/semgrep.args"
check "pre-push resolves a relative -C" \
  test "$(push_rc "{\"tool_input\":{\"command\":\"git -C push-repo push\"},\"cwd\":\"$work\"}")" = 2
mkdir -p "$work/no-semgrep"
for tool in cat git jq grep xargs printf; do ln -s "$(type -P "$tool")" "$work/no-semgrep/$tool"; done
set +e
out=$(PATH="$work/no-semgrep" "$(command -v bash)" "$push" \
  <<<"{\"tool_input\":{\"command\":\"git push\"},\"cwd\":\"$repo\"}" 2>&1)
rc=$?
set -e
check "pre-push passes without semgrep" test "$rc" = 0
check "pre-push warns without semgrep" grep -q 'semgrep not installed' <<<"$out"
mkdir -p "$repo/sub"
mkdir -p "$repo/sub"
for cmd in "git -C '$repo' push" "cd '$repo' && git push" "FOO=1 git -c core.x=y push" \
  "git status; git push" "echo x | git push" "true || git push" "cd sub && git push" "(git push)" "{ git push; }" "if true; then git push; fi" \
  "command git push" "git status & git push" "git push>log" "(cd sub && git push)"; do
  json=$(jq -n --arg c "$cmd" --arg d "$repo" '{tool_input: {command: $c}, cwd: $d}')
  check "pre-push catches: $cmd" test "$(push_rc "$json")" = 2
done
check "pre-push runs from the top level" \
  test "$(push_rc "{\"tool_input\":{\"command\":\"git push\"},\"cwd\":\"$repo/sub\"}")" = 2
check "pre-push scans from the top level" grep -q "^$repo .* new.py$" "$work/semgrep.args"
# shellcheck disable=SC2016 # commands for the hook, not this shell
for cmd in 'git -C "$REPO" push' 'cd "$(git rev-parse --show-toplevel)" && git push' 'cd - && git push'; do
  json=$(jq -n --arg c "$cmd" --arg d "$repo" '{tool_input: {command: $c}, cwd: $d}')
  check "pre-push falls back to the directory for: $cmd" test "$(push_rc "$json")" = 2
done
check "pre-push blocks a -C it can't enter" \
  test "$(push_rc "{\"tool_input\":{\"command\":\"git -C $work/nowhere push\"},\"cwd\":\"$repo\"}")" = 2
printf '#!/bin/sh\necho "registry unreachable"\nexit 2\n' >"$work/semgrep-bin/semgrep"
check "pre-push warns on semgrep errors" \
  test "$(push_rc "{\"tool_input\":{\"command\":\"git push\"},\"cwd\":\"$repo\"}")" = 0
check "pre-push says semgrep failed" grep -q 'semgrep failed (exit 2)' "$work/push.out"
check "pre-push passes the warning to Claude" grep -q '"additionalContext"' "$work/push.out"
git -C "$repo" checkout -q main
check "pre-push passes without changed files" \
  test "$(push_rc "{\"tool_input\":{\"command\":\"git push\"},\"cwd\":\"$repo\"}")" = 0

# claude-notify: a hook call without a config does nothing; a message without
# a config fails; with a config it posts the message with the profile title
notify=$root/bin/claude-notify
check "notify hook call without config is a no-op" \
  env CLAUDE_NOTIFY_CONFIG="$work/none" bash "$notify" <<<'{"message":"m"}'
check "notify message without config fails" \
  fails env CLAUDE_NOTIFY_CONFIG="$work/none" bash "$notify" hello
printf 'NTFY_URL=https://ntfy.example.invalid/topic\n' >"$work/notify.conf"
mkdir -p "$work/curl-bin"
# The stub records its arguments and the body it gets on stdin
cat >"$work/curl-bin/curl" <<EOF
#!/bin/sh
: >"$work/curl.args"
while [ \$# -gt 0 ]; do
  printf '%s\\n' "\$1" >>"$work/curl.args"
  if [ "\$1" = -K ]; then sed -n 's/^header = "\\(.*\\)"\$/\\1/p' "\$2" >>"$work/curl.args"; fi
  shift
done
cat >"$work/curl.body"
EOF
chmod +x "$work/curl-bin/curl"
notify_run() {
  PATH="$work/curl-bin:$PATH" CLAUDE_NOTIFY_CONFIG="${conf:-$work/notify.conf}" \
    PERSONA="${persona:-}" CLAUDE_CONFIG_DIR="$work/.claude-example" bash "$notify" "$@"
}
notify_run <<<'{"message":"needs you"}'
check "notify posts the hook message" test "$(cat "$work/curl.body")" = 'needs you'
check "notify names the profile" grep -qx 'Title: Claude (example)' "$work/curl.args"
check "notify posts to the configured URL" grep -qx 'https://ntfy.example.invalid/topic' "$work/curl.args"
check "notify sends no token without one" lacks 'Authorization' "$(cat "$work/curl.args")"
notify_run <<<'not json'
check "notify falls back on bad hook input" \
  test "$(cat "$work/curl.body")" = 'Claude needs your attention'
printf 'secret\n' >"$work/secret.txt"
notify_run "@$work/secret.txt"
check "notify never uploads a file named with @" \
  test "$(cat "$work/curl.body")" = "@$work/secret.txt"
notify_run "$(printf 'x%.0s' {1..300})"
check "notify cuts the message at 200 characters" test "$(wc -c <"$work/curl.body")" -eq 200
persona=work notify_run hi
check "notify prefers PERSONA for the title" grep -qx 'Title: Claude (work)' "$work/curl.args"
printf 'NTFY_URL="https://ntfy.example.invalid/q"\r\nNTFY_TOKEN=tk_test' >"$work/notify2.conf"
conf=$work/notify2.conf notify_run hi
check "notify reads quoted, CRLF and unterminated lines" \
  grep -qx 'https://ntfy.example.invalid/q' "$work/curl.args"
check "notify sends the token" grep -qx 'Authorization: Bearer tk_test' "$work/curl.args"
check "notify keeps the token out of argv" lacks 'Bearer tk_test' "$(grep -v '^Authorization' "$work/curl.args")"

# check-plugin-version.sh: the version may stay (it is bumped at a release) or
# go up; a lower or malformed version fails
vcheck=$root/tests/check-plugin-version.sh
vrepo=$work/version-repo
vgit() {
  git -C "$vrepo" -c user.name=t -c user.email=t@example.invalid -c commit.gpgsign=false "$@"
}
# vcommit <version> <file>...: set the version, touch the files, commit
vcommit() {
  local v=$1 f
  shift
  jq --arg v "$v" '.version = $v' "$vrepo/.claude-plugin/plugin.json" >"$work/plugin.json"
  mv "$work/plugin.json" "$vrepo/.claude-plugin/plugin.json"
  for f in "$@"; do mkdir -p "$(dirname "$vrepo/$f")"; echo "$RANDOM" >>"$vrepo/$f"; done
  vgit add -A
  vgit commit -q -m "v$v"
}
vrc() {
  set +e
  (cd "$vrepo" && bash "$vcheck" "$@") >"$work/version.out" 2>&1
  local rc=$?
  set -e
  echo "$rc"
}
git init -q -b main "$vrepo"
mkdir -p "$vrepo/.claude-plugin"
echo '{"name": "p", "version": "0.1.0"}' >"$vrepo/.claude-plugin/plugin.json"
vcommit 0.1.0 skills/a/SKILL.md docs/a.md
base=$(vgit rev-parse HEAD)
check "version needs a base ref" test "$(vrc)" = 64
check "version needs a fetched base" test "$(vrc no-such-ref)" = 1
vcommit 0.1.0 skills/a/SKILL.md docs/b.md
check "version passes content without a bump" test "$(vrc "$base")" = 0
check "version says it is unchanged" grep -q 'unchanged: 0.1.0' "$work/version.out"
vcommit 0.1.10
check "version compares numerically (0.1.10 > 0.1.0)" test "$(vrc "$base")" = 0
vcommit 0.0.9
check "version fails when it goes down" test "$(vrc "$base")" = 1
vcommit 0.2.0-rc.1
check "version fails on a pre-release version" test "$(vrc "$base")" = 1
vgit reset -q --hard "$base"
vcommit 0.1.0-rc.1
first=$(vgit rev-parse HEAD)
vcommit 0.1.0 skills/a/SKILL.md
check "version warns on a base without a comparable version" test "$(vrc "$first")" = 0
check "version says it didn't compare" grep -q '^warning: .*not compared' "$work/version.out"
vgit checkout -q --orphan fresh
vgit rm -q --cached .claude-plugin/plugin.json
vgit commit -q -m empty
orphan=$(vgit rev-parse HEAD)
vgit checkout -q -f main
check "version passes a manifest that is new" test "$(vrc "$orphan")" = 0
check "version says the manifest is new" grep -q 'is new' "$work/version.out"

# Workflow scripts parse: wrapped in an async function, as the Workflow tool
# runs them (top-level await and return), with `export` dropped from meta.
# Compiled with vm.Script: `node --check` can pass a broken file, because it
# retries it as an ES module
parses() {
  node -e 'new (require("vm").Script)(require("fs").readFileSync(process.argv[1], "utf8"))' "$1"
}
if command -v node >/dev/null; then
  for wf in "$root"/workflows/*.js; do
    sed 's/^export const meta/const meta/' "$wf" |
      { printf '(async () => {\n'; cat; printf '\n})\n'; } >"$work/workflow.js"
    check "workflow $(basename "$wf") parses" parses "$work/workflow.js"
  done
  # shellcheck disable=SC2016 # backticks for JavaScript, not this shell
  printf 'const x = `a`b`;\n' >"$work/broken.js"
  check "workflow syntax check catches a stray backtick" fails parses "$work/broken.js"
  check "pre-release-review runs with stub agents (pinned-docs path)" \
    node "$root/tests/workflow-stub.js" "$root/workflows/pre-release-review.js"
else
  echo "skip  workflow syntax (no node)"
fi

echo "$failures failure(s)"
[[ $failures -eq 0 ]]
