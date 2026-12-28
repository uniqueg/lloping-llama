#!/usr/bin/env bash
# TEMPLATE for a resumable bulk change (labels on many items, many
# repositories, board fields), for the align-repo skill. Copy it into your
# overlay (e.g. <overlay>/projects/<project>/scripts/<name>-<YYYY-MM-DD>.sh),
# fill in check_one and apply_one, generate the ACTIONS file read-only, and
# run the dry run. The main session reviews the script and the dry-run log;
# the owner approves; the main session runs --apply. Agents never run --apply.
#
# Contract:
# - dry run by default; --apply makes the changes
# - one action per line in a TSV (ACTIONS), generated read-only beforehand and
#   reviewed with the script; lines starting with # are skipped
# - state file: finished actions are recorded and skipped on the next run
#   (delete it to start over)
# - log: "WOULD CHANGE" in a dry run, "CHANGED" with the result (apply_one's
#   output, so print no secrets) after a change, and a summary line at the end,
#   also when the run stops early
# - stops at the first unexpected result (failed change, unexpected state) and
#   exits non-zero; 0 means every action is done (or, in a dry run, checked)
# - check_one and apply_one run in subshells with `set -e`, so a failing
#   command anywhere in a kind stops the run (not only the last one);
#   "already done" is exit code 10, which no failing command gives by accident
#
# Usage: <script> [--apply]
# Needs: gh (logged in, write access), jq.
set -euo pipefail

NAME=${NAME:-$(basename "$0" .sh)}
HERE=$(cd "$(dirname "$0")" && pwd)
ACTIONS=${ACTIONS:-$HERE/$NAME.actions.tsv} # columns: id<TAB>repo<TAB>kind<TAB>arg
STATE=${STATE:-$HERE/$NAME.state}
LOG=${LOG:-$HERE/$NAME.log}
case $# in
  0) APPLY=false ;;
  *) [[ $# -eq 1 && $1 == --apply ]] || { echo "usage: $0 [--apply]" >&2; exit 2; }
    APPLY=true ;;
esac
touch "$STATE"
changed=0 done_before=0 failed=0

log() { printf '%s %s\n' "$(date -Is)" "$*" | tee -a "$LOG"; }
summary() {
  if $APPLY; then log "END   apply: $changed changed, $done_before already done, $failed failed$1"
  else log "END   dry run: $changed would change, $done_before already done, $failed failed$1"; fi
}

# check_one <owner/repo> <kind> <arg>: exit 0 if the action is still needed,
# 10 if already done, anything else if the state is unexpected (stop)
check_one() {
  local repo=$1 kind=$2 arg=$3
  case $kind in
    # example: add-label) gh issue view "${arg%%:*}" --repo "$repo" --json labels \
    #   | jq -e --arg l "${arg#*:}" 'any(.labels[]; .name == $l)' >/dev/null && return 10 || return 0 ;;
    *) echo "unknown kind for $repo: $kind ($arg)" >&2; return 2 ;;
  esac
}

# apply_one <owner/repo> <kind> <arg>: make the change and print its result
# (e.g. the new URL); non-zero = stop
apply_one() {
  local repo=$1 kind=$2 arg=$3
  case $kind in
    # example: add-label) gh issue edit "${arg%%:*}" --repo "$repo" --add-label "${arg#*:}" ;;
    *) echo "unknown kind for $repo: $kind ($arg)" >&2; return 2 ;;
  esac
}

# (|| [[ -n $id ]]: also the last line if the file doesn't end in a newline)
while IFS=$'\t' read -r id repo kind arg || [[ -n ${id:-} ]]; do
  [[ -z $id || $id == \#* ]] && continue
  if grep -qxF "$id" "$STATE"; then done_before=$((done_before + 1)); continue; fi
  # </dev/null: a command that reads stdin would swallow the remaining actions
  set +e; (set -e; check_one "$repo" "$kind" "$arg") </dev/null; rc=$?; set -e
  case $rc in
    0) ;;
    10) log "SKIP  $id $repo $kind $arg (already done)"; done_before=$((done_before + 1))
      $APPLY && echo "$id" >>"$STATE"; continue ;;
    *) log "STOP  $id $repo $kind $arg (unexpected state)"; summary ", stopped early"; exit 1 ;;
  esac
  if ! $APPLY; then
    log "WOULD CHANGE $id $repo $kind $arg"; changed=$((changed + 1)); continue
  fi
  set +e; out=$(set -e; apply_one "$repo" "$kind" "$arg" 2>&1 </dev/null); rc=$?; set -e
  out=${out//$'\n'/; }
  if [[ $rc -ne 0 ]]; then
    failed=$((failed + 1))
    log "FAIL  $id $repo $kind $arg (exit $rc): ${out:-no output}"
    summary ", stopped early"
    exit 1
  fi
  echo "$id" >>"$STATE"
  changed=$((changed + 1))
  log "CHANGED $id $repo $kind $arg: ${out:-ok}"
done <"$ACTIONS"
summary ""
