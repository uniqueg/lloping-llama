#!/usr/bin/env bash
# PreToolUse hook (Read|Edit|Write|NotebookEdit|Grep) of the plugin: refuse
# file tools on .env and .env.* files (except .env.example, like the
# sandbox's allowRead), in every folder: permission rules like
# Read(**/.env) only cover the project. Follows symlinks, and checks the
# last part of a glob. Blocks (exit 2) if jq is missing or the input can't
# be parsed. Bash is covered by the sandbox's denyRead list (your own
# sandbox settings), not by this hook.
#
# Limit: Grep on a whole directory isn't caught, only a path or glob naming
# such a file.

set -uo pipefail

is_env() {  # is_env <name>
    [[ $1 != .env.example && ($1 == .env || $1 == .env.*) ]]
}

deny() {
    echo "Blocked: $1 is a .env file, which may hold secrets. Ask the user instead." >&2
    exit 2
}

resolve() {  # resolve <path>: the path with symlinks resolved (GNU or BSD)
    realpath -m -- "$1" 2>/dev/null || readlink -f -- "$1" 2>/dev/null || printf '%s' "$1"
}

if ! command -v jq >/dev/null 2>&1; then
    echo "Blocked: the plugin's .env guard needs jq; install it (e.g. apt install jq)." >&2
    exit 2
fi

input=$(cat)
if ! jq -e 'type == "object"' <<<"$input" >/dev/null 2>&1; then
    echo "Blocked: can't parse the hook input." >&2
    exit 2
fi
paths=$(jq -r '[.tool_input.file_path, .tool_input.notebook_path, .tool_input.path]
               | map(select(type == "string")) | .[]' <<<"$input")

while IFS= read -r path; do
    [[ -n $path ]] || continue
    path=${path/#\~/$HOME}
    is_env "$(basename -- "$path")" && deny "$path"
    is_env "$(basename -- "$(resolve "$path")")" && deny "$path"
done <<<"$paths"

# A glob whose last part matches a .env name, e.g. **/.env* or {a,.env};
# brace alternatives are checked one by one
glob=$(jq -r '.tool_input.glob // empty | strings' <<<"$input")
if [[ -n $glob ]]; then
    last=${glob##*/}
    alternatives=$last
    if [[ $last =~ ^(.*)\{([^{}]*)\}(.*)$ ]]; then
        alternatives=""
        IFS=',' read -ra parts <<<"${BASH_REMATCH[2]}"
        for part in "${parts[@]}"; do
            alternatives+="${BASH_REMATCH[1]}$part${BASH_REMATCH[3]}"$'\n'
        done
    fi
    while IFS= read -r pattern; do
        # Only patterns that name env (a bare * doesn't reach hidden files
        # in Grep, which skips them)
        [[ $pattern == *env* ]] || continue
        for name in .env .env.local; do
            # shellcheck disable=SC2053 # $pattern is a glob on purpose
            [[ $name == $pattern ]] && deny "$glob"
        done
    done <<<"$alternatives"
fi

exit 0
