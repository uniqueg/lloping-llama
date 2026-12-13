#!/usr/bin/env bash
# Fail when plugin content changed against a base commit without a version
# bump in .claude-plugin/plugin.json (CI job `version`).
#
# Claude Code caches an installed plugin by its version: content merged
# without a bump never reaches users, because `claude plugin update` and
# `/plugin marketplace update` see "already at the latest version" and keep
# the stale copy. So every change that ships (everything except the paths in
# `not_shipped` below) needs a higher version, and the version must never go
# down. Versions are MAJOR.MINOR.PATCH, without pre-release or build parts.
#
# Usage: bash tests/check-plugin-version.sh <base-ref>   (from anywhere
# inside the repository; the base commit must be fetched)
set -euo pipefail

manifest=.claude-plugin/plugin.json
# Paths that don't change what an installed plugin does: docs, tests, CI,
# repository metadata, the rules users import from their own clone, the
# repo-policy engine (installed from a clone with `pip install ./policy`,
# never run from the plugin) and the sweeper's pyproject.toml (package
# metadata and dev tools: bin/agent-sweep imports the stdlib-only package
# directly and never reads it).
# Templates ship: skills read them from the installed plugin.
# CONTRIBUTING.md ("Versions") names these categories and points here:
# update it when a category changes
not_shipped=(
  ':(exclude).github/'
  ':(exclude)docs/'
  ':(exclude)policy/'
  ':(exclude)rules/'
  ':(exclude)sweeper/pyproject.toml'
  ':(exclude)tests/'
  ':(exclude).gitignore'
  ':(exclude).markdownlint-cli2.yaml'
  ':(exclude).readthedocs.yaml'
  ':(exclude)CITATION.cff'
  ':(exclude)CONTRIBUTING.md'
  ':(exclude)LICENSE'
  ':(exclude)README.md'
  ':(exclude)mkdocs.yml'
  ':(exclude)pyproject.toml'
)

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

changed=$(git diff --name-only "$base...HEAD" -- . "${not_shipped[@]}")
# The version line itself is not a content change of the manifest
if [[ $changed == "$manifest" ]] &&
  [[ $(jq -S 'del(.version)' <<<"$old_json") == "$(jq -S 'del(.version)' "$manifest")" ]]; then
  changed=
fi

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

if [[ $new != "$old" ]] && ! newer "$new" "$old"; then
  echo "error: version went down from $old to $new in $manifest" >&2
  exit 1
fi
if [[ -z $changed ]]; then
  echo "ok: no plugin content changed (version $new)"
  exit 0
fi
if [[ $new == "$old" ]]; then
  echo "error: plugin content changed, but $manifest still has version $old." >&2
  echo "Bump it (patch for fixes, minor for features, major for breaking changes)," >&2
  echo "or Claude Code keeps serving the cached $old to everyone. Changed files:" >&2
  while IFS= read -r f; do printf '  %s\n' "$f"; done <<<"$changed" >&2
  exit 1
fi
echo "ok: plugin content changed and the version went from $old to $new"
