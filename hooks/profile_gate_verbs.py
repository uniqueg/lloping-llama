"""Commands of the profile gate whose program or subcommand it can't tell (#195).

Part of the profile gate (``profile_gate.py``), with one rule: if a value that
the gate doesn't know decides what a ``git``, ``gh`` or ``glab`` command does,
it asks (``verb_doubt``). Every other value stays unknown without a question.
Reads words only: it neither follows values nor changes the shell state.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from profile_gate_common import GIT_VALUE_OPTIONS, SHELLS, command_name

TOOLS = frozenset({"git", "gh", "glab"})
# The gated subcommands of gh's and glab's command groups; those of the groups
# not listed change nothing the gate checks
GATED_GROUPS: dict[str, dict[str, frozenset[str]]] = {
    "gh": {"pr": frozenset({"merge", "edit"})},
    "glab": {
        "mr": frozenset({"merge", "accept", "create", "new", "rebase", "for"}),
        "release": frozenset({"create"}),
        "stack": frozenset({"sync"}),
    },
}
# Commands that never run their arguments: they are text, files or a list of words
DATA_COMMANDS = frozenset(
    {"[", "[[", "awk", "case", "echo", "egrep", "fgrep", "for", "grep", "man", "print", "printf"}
    | {"rg", "sed", "select", "test", "type", "ugrep", "which"}
    | {"basename", "cat", "chmod", "cp", "diff", "dirname", "head", "install", "jq", "ln", "ls"}
    | {"mkdir", "mv", "rm", "shellcheck", "stat", "tail", "tee", "touch", "wc"}
    | {"cd", "chgrp", "chown", "cmp", "comm", "cut", "du", "file", "pushd", "readlink", "realpath"}
    | {"rsync", "set", "sha256sum", "sort", "tar", "true"}
)
# How many words that name a tool are read as a command behind another program
MAX_CALLS = 20
SUBSTITUTED = re.compile(r"\$\([^)]*\)|`[^`]*`")


def is_unknown(word: str) -> bool:
    """Tell whether a word holds an expansion that the gate couldn't put a value to.

    Args:
        word: The word, expanded as far as the gate can.

    Returns:
        Whether a ``$`` or a backquote is left in it.
    """
    return "$" in word or "`" in word


def deciding_word(words: Sequence[str]) -> str:
    """Find the word that makes a git, gh or glab command a gated or an unknown one.

    Args:
        words: The words from the tool on.

    Returns:
        The gated subcommand, or the unknown word in its place; an empty
        string if the command can't be a gated one, or only prints help.
    """
    tool = command_name(words[0])
    values = GIT_VALUE_OPTIONS if tool == "git" else {"-R", "--repo"}
    head: list[str] = []
    skip = False
    for word in words[1:]:
        if len(head) == 2:
            break
        if not skip and not word.startswith("-"):
            head.append(word)
        skip = not skip and word in values
    first, second = [*head, "", ""][:2]
    gated = GATED_GROUPS.get(tool, {}).get(first, frozenset())
    if is_unknown(first) or first == ("push" if tool == "git" else "api"):
        found = first
    else:
        found = second if gated and (is_unknown(second) or second in gated) else ""
    return "" if found and "--help" in words else found


def tool_calls(assignments: Iterable[tuple[str, str]]) -> set[tuple[str, str]]:
    """Pick the assigned values that name git, gh or glab as a command.

    Args:
        assignments: Names and values, as written.

    Returns:
        The names, each with its value from the tool on (``git -C $D``).
    """
    found: set[tuple[str, str]] = set()
    for name, value in assignments:
        words = value.split()
        at = next((i for i, word in enumerate(words) if command_name(word) in TOOLS), None)
        if at is not None:
            found.add((name, " ".join(words[at:])))
    return found


def verb_doubt(words: Sequence[str], tools: Iterable[tuple[str, str]]) -> str:
    """Tell why the gate can't know whether a command is a gated one.

    Args:
        words: The command's words without known wrappers, expanded as far
            as the gate can.
        tools: The values of the line that name a tool (see ``tool_calls``).

    Returns:
        The reason, or an empty string. In doubt is

        - an unknown subcommand of ``git``, ``gh`` or ``glab``
          (``git $V``, ``gh pr $V``);
        - an unknown program, if its arguments would make it a gated command
          of one of the tools (``$V push``) or a value that the line gives it
          names one (``V='gh pr' && $V $W 5``);
        - a program the gate doesn't know, before a gated or unknown command
          of a tool (``setsid git push``), which it may run.
    """
    program, args = command_name(SUBSTITUTED.sub("$", words[0])), words[1:]
    if program in TOOLS:
        word = deciding_word(words)
        return f"cannot tell which {program} command {word!r} runs" if is_unknown(word) else ""
    if is_unknown(program):
        names = set(re.findall(r"\w+", program))
        calls = [value.split() for name, value in tools if name in names]
        gated = args[:1] == ["merge"] or any(
            (word := deciding_word([tool, *args])) and not is_unknown(word) for tool in TOOLS
        )
        if gated or any(deciding_word([*call, *args]) for call in calls):
            return f"cannot tell which command {words[0]!r} runs"
    if program in SHELLS | DATA_COMMANDS or program.startswith("-"):
        return ""
    calls_at = [i for i, arg in enumerate(args) if command_name(arg) in TOOLS]
    for i in calls_at[:MAX_CALLS]:
        # A subcommand holds no slash: $D/gh $D/x are paths
        if (word := deciding_word(args[i:])) and "/" not in word:
            tool = command_name(args[i])
            return f"cannot tell whether {words[0]!r} runs `{tool} {word}`"
    if len(calls_at) > MAX_CALLS:
        return f"cannot tell what {words[0]!r} runs"
    return ""
