#!/usr/bin/env bash
# PreToolUse hook (Bash) of the plugin: run semgrep and ast-grep on the files
# a branch changes before Claude runs `git push`. Blocks the push (exit 2)
# and shows the findings to Claude if a check finds something. Other
# commands pass through.
#
# - semgrep: uses $SEMGREP_CONFIGS (default: "p/python p/secrets"; set it
#   to "" to disable), plus the repository's .semgrep.yml / .semgrep/ if
#   present.
# - ast-grep: runs only if the repository has an sgconfig.yml.
# Missing tools and tool errors (e.g. no network for registry rules) are
# reported as a warning, not a block.

set -uo pipefail

input=$(cat)
command=$(jq -r '.tool_input.command // empty' <<<"$input")
cwd=$(jq -r '.cwd // empty' <<<"$input")

# Find a `git push` in the command: in any part of a chain (&&, ||, ;, |),
# after variable assignments, with git's global options (-C <dir>, -c
# <key=value>, ...) and quoted arguments; a `cd <dir>` earlier in the chain
# and -C change the directory, relative ones against the session's.
at() {  # at <base> <dir>: <dir> resolved against <base>
    local d=${2/#\~/$HOME}
    [[ $d == /* ]] && printf '%s' "$d" || printf '%s' "$1/$d"
}
dir=${cwd:-$PWD}
repo=""
nl=$'\n'
segments=${command//&&/$nl}
segments=${segments//||/$nl}
segments=${segments//;/$nl}
segments=${segments//|/$nl}
while IFS= read -r segment && [[ -z $repo ]]; do
    tokens=()
    # xargs splits like a shell, quotes included; on bad quoting, skip
    mapfile -t tokens < <(xargs -n 1 printf '%s\n' <<<"$segment" 2>/dev/null)
    i=0
    while [[ $i -lt ${#tokens[@]} && ${tokens[i]} =~ ^[A-Za-z_][A-Za-z0-9_]*= ]]; do
        i=$((i + 1))
    done
    [[ $i -lt ${#tokens[@]} ]] || continue
    case ${tokens[i]##*/} in
        cd) [[ -n ${tokens[i + 1]:-} ]] && dir=$(at "$dir" "${tokens[i + 1]}") ;;
        git)
            here=$dir
            i=$((i + 1))
            while [[ $i -lt ${#tokens[@]} && ${tokens[i]} == -* ]]; do
                case ${tokens[i]} in
                    -C) here=$(at "$here" "${tokens[i + 1]:-.}"); i=$((i + 2)) ;;
                    -c | --git-dir | --work-tree | --namespace | --exec-path) i=$((i + 2)) ;;
                    *) i=$((i + 1)) ;;
                esac
            done
            [[ ${tokens[i]:-} == push ]] && repo=$here
            ;;
    esac
done <<<"$segments"
[[ -n $repo ]] || exit 0
if ! cd "$repo" 2>/dev/null; then
    echo "Push blocked by pre-push checks: can't enter $repo to check it." >&2
    exit 2
fi
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || exit 0
# git diff lists paths from the top level, where the repository's rules are
cd "$(git rev-parse --show-toplevel)" || exit 0

# Base: merge base with the remote's default branch
base_ref=$(git rev-parse --abbrev-ref origin/HEAD 2>/dev/null)
for ref in "$base_ref" origin/dev origin/main origin/master; do
    if [[ -n $ref ]] && git rev-parse --verify -q "$ref" >/dev/null; then
        base_ref=$ref
        break
    fi
done
base=$(git merge-base "$base_ref" HEAD 2>/dev/null) || exit 0

# Rule tests contain findings on purpose, and semgrep scans files passed by
# name even if .semgrepignore lists them
mapfile -t files < <(git diff --name-only --diff-filter=ACMR "$base" HEAD |
    grep -vE '^\.semgrep/|(^|/)rule-tests/')
[[ ${#files[@]} -eq 0 ]] && exit 0

status=0
report=""

if command -v semgrep >/dev/null 2>&1; then
    configs=()
    # Repository rules add to the defaults; ${VAR-default}: an explicitly
    # empty SEMGREP_CONFIGS disables the defaults
    for c in ${SEMGREP_CONFIGS-p/python p/secrets}; do
        configs+=(--config "$c")
    done
    [[ -e .semgrep.yml ]] && configs+=(--config .semgrep.yml)
    [[ -d .semgrep ]] && configs+=(--config .semgrep)
    if [[ ${#configs[@]} -eq 0 ]]; then
        report+=$'warning: no semgrep rules configured; skipped\n'
    else
        out=$(semgrep scan --error --quiet --metrics=off "${configs[@]}" -- "${files[@]}" 2>&1)
        rc=$?
        if [[ $rc -eq 1 ]]; then
            status=2
            report+=$'semgrep findings:\n'"$out"$'\n\n'
        elif [[ $rc -ne 0 ]]; then
            # Not findings: a tool or registry error (e.g. offline)
            report+="warning: semgrep failed (exit $rc), not checked:"$'\n'"$out"$'\n\n'
        fi
    fi
else
    report+=$'warning: semgrep not installed; skipped\n'
fi

if [[ -e sgconfig.yml ]]; then
    if command -v ast-grep >/dev/null 2>&1; then
        if ! out=$(ast-grep scan -- "${files[@]}" 2>&1); then
            status=2
            report+=$'ast-grep findings:\n'"$out"$'\n\n'
        fi
    else
        report+=$'warning: ast-grep not installed; skipped\n'
    fi
fi

if [[ $status -ne 0 ]]; then
    echo "Push blocked by pre-push checks (changed files since $base_ref):" >&2
    echo "$report" >&2
    echo "Fix the findings (or justify ignoring them with an inline suppression), commit, and push again." >&2
    exit 2
fi
[[ -n $report ]] && echo "$report" >&2
exit 0
