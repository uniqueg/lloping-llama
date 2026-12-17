#!/usr/bin/env bash
# Fail when the version in .claude-plugin/plugin.json went down against a base
# commit or is malformed (CI job `version`).
#
# The version is bumped at a release, not in every PR (CONTRIBUTING.md,
# "Versions"). Claude Code caches a plugin installed from GitHub by its
# version and offers only a changed one, so a version that went down or is
# used twice for different releases would leave stale copies. Versions are
# MAJOR.MINOR.PATCH, without pre-release or build parts.
#
# Usage: bash tests/check-plugin-version.sh <base-ref>   (from anywhere
# inside the repository; the base commit must be fetched)
set -euo pipefail

manifest=.claude-plugin/plugin.json

if [[ $# -ne 1 || -z $1 ]]; then
  echo "usage: $0 <base-ref>" >&2
  exit 64
fi
base=$1
top=$(git rev-parse --show-toplevel)
cd "$top"

if ! git rev-parse --verify --quiet "$base^{commit}" >/dev/null; then
  echo "error: base $base is not a commit here (fetch it first)" >&2
  exit 1
fi

# version <json>: the version field, or nothing
version() { jq -r '.version // empty' 2>/dev/null <<<"$1" || true; }
semver='^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'

new=$(version "$(cat "$manifest")")
if [[ ! $new =~ $semver ]]; then
  echo "error: $manifest has no MAJOR.MINOR.PATCH version (found '${new}')" >&2
  exit 1
fi
if ! old_json=$(git show "$base:$manifest" 2>/dev/null); then
  echo "ok: $manifest is new; version $new"
  exit 0
fi
old=$(version "$old_json")

if [[ ! $old =~ $semver ]]; then
  echo "warning: the base has no MAJOR.MINOR.PATCH version ('${old}'): not compared;" \
    "version $new" >&2
  exit 0
fi
# newer <a> <b>: a is a higher version than b
newer() {
  local -a x y
  IFS=. read -r -a x <<<"$1"
  IFS=. read -r -a y <<<"$2"
  local i
  for i in 0 1 2; do
    ((10#${x[i]} > 10#${y[i]})) && return 0
    ((10#${x[i]} < 10#${y[i]})) && return 1
  done
  return 1
}

if [[ $new == "$old" ]]; then
  echo "ok: version unchanged: $new"
elif newer "$new" "$old"; then
  echo "ok: version went from $old to $new"
else
  echo "error: version went down from $old to $new in $manifest" >&2
  exit 1
fi
