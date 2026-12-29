"""Substitutions in a ``gh api`` call, and the files that a command line prints.

Part of the profile gate (``profile_gate.py``). ``-F key=@file`` and
``--input file`` name the file they send; a call may also get a file's
content from its standard input (``--input - < file``, ``cat file | gh api
... --input -``) or from a substitution (``-f body="$(cat file)"``,
``--input <(cat file)``).

The gate doesn't work out which command feeds which: where a call reads its
standard input or a field holds a substitution, every file that the line
prints or reads with ``<`` counts (``printed_files``), wherever it stands.
Such files are then checked like named ones
(``profile_gate.body_file_denials``).

An unquoted substitution would end the command for the gate's reader
(``profile_gate.tokenize``); ``join_substitutions`` moves it behind the
command, so that the call's later words count.

Only files that common readers and filters (``FILE_READERS``, ``FILTERS``)
print count.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterable, Sequence
from pathlib import Path

from profile_gate_common import COMMENT, command_name
from profile_gate_syntax import OPERATOR_CHARS, QUOTED, SEPARATORS, split_operators

# Commands that print the files they are given
FILE_READERS = frozenset({"base64", "bat", "cat", "fold", "head", "less", "more", "nl", "od"}) | {
    *("paste", "rev", "sort", "strings", "tac", "tail", "uniq", "xxd", "zcat")
}
# Commands that print parts of the files after their script or pattern
FILTERS = frozenset({"awk", "cut", "dd", "egrep", "grep", "jq", "rg", "sed", "xargs", "yq"})
# Options whose value is a count: -n 5, --lines 5, and a cluster (tail -fn 5)
COUNT_OPTION = re.compile(r"-[a-zA-Z]*[nc]|--lines|--bytes")
# A count (5, +3, 1k), or a file descriptor before a redirection
COUNT = re.compile(r"[+-]?\d+[a-zA-Z]*")
# A here-document's delimiter
DELIMITER = re.compile(r"-?\w+")
# Starts a word that should be a count, but isn't written out
COUNT_WORD = "\x06"
# Starts an argument of a filter, which may be a file or its script
FILTER_WORD = "\x07"
# Ends of a simple command; parentheses don't count (cat $(x) file)
COMMAND_ENDS = SEPARATORS - {"(", ")"}
# Where a substitution starts in a quoted word, as profile_gate.tokenize leaves
# it. A literal one ('$(x)') has a mark after its $
SUBSTITUTED = re.compile(r"\$ ?\(")
# What join_substitutions leaves of <(...) and >(...); no quoted text holds it
PROCESS = f"<({QUOTED})"
# A field: -f key=, --field=key=, key= (after -f), not an endpoint
FIELD = re.compile(r"(?:-[fF]=?|--(?:raw-)?field=)?[^=\s/?$<>()-][^=\s/?$<>()]*=")
FIELD_OPTIONS = frozenset({"-f", "-F", "--field", "--raw-field", "--input"})


def printed_files(parts: Iterable[str]) -> list[str]:
    """List the files that the commands of a line or a substitution print.

    Args:
        parts: Its words and operators (see ``split_operators``).

    Returns:
        The words after each of ``FILE_READERS`` and ``FILTERS`` up to the
        end of its command, except options, and the target of every ``<``, as written;
        a command in a variable (``$C file``) counts as a filter, with its
        own word, which may hold the file;
        also those of substitutions in quoted words. A word too many (the
        target of a ``>``) only makes the gate stricter.
    """
    files: list[str] = []
    reading = filtering = comment = False
    previous = ""
    for part in parts:
        comment = (comment or part == COMMENT) and part != "\n"
        if comment:
            continue
        files += substituted_files(part)
        if part in COMMAND_ENDS:
            reading = filtering = False
        elif part and set(part) <= OPERATOR_CHARS:
            pass
        elif previous in ("<", "<>"):
            files.append(part)
        elif previous == "<<" and DELIMITER.fullmatch(part):
            pass
        elif reading and "$" in part and COUNT_OPTION.fullmatch(previous):
            files.append(COUNT_WORD + part)
        elif reading and not part.startswith("-"):
            files.append(part)
        elif filtering:
            files.append(FILTER_WORD + part)
        reading = reading or command_name(part) in FILE_READERS
        filtering = filtering or command_name(part) in FILTERS
        if part.startswith("$") and (not previous or previous in SEPARATORS):
            filtering = True
            files.append(FILTER_WORD + part)
        previous = part
    return files


def substituted_files(text: str) -> list[str]:
    """List the files that the substitutions in a quoted word or a text print.

    Args:
        text: The word, e.g. ``body=$(cat file)``, or a here-document's body.

    Returns:
        The files (see ``printed_files``). Text after a substitution is read
        as if it were part of one, since the word has lost its quotes.
    """
    m = SUBSTITUTED.search(text)
    if not m:
        return []
    inner = text[m.end() :]
    lexer = shlex.shlex(inner, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        parts = list(lexer)
    except ValueError:
        # Unbalanced quotes
        parts = re.findall(r"[();<>|&\n]+|[^\s();<>|&\"'`]+", inner)
    return printed_files(split_operators(parts))


def has_substitution(words: Sequence[str]) -> bool:
    """Tell whether a field of a ``gh api`` call holds a substitution.

    Args:
        words: The call's words, with their marks.

    Returns:
        Whether one does (``-f body="$(cat file)"``, or ``-f body=$``, cut at
        an unquoted one), or a process substitution stands in any word
        (``--input <(cat file)``).
    """
    return any(
        PROCESS in word
        or (
            (before in FIELD_OPTIONS or FIELD.match(word))
            and (word.endswith("$") or SUBSTITUTED.search(word))
        )
        for before, word in zip(["", *words], words, strict=False)
    )


def file_names(words: Iterable[str], cwd: Path | None) -> list[str]:
    """Get the names that the words found by ``printed_files`` may stand for.

    Args:
        words: The words, expanded.
        cwd: The current directory, or None if unknown.

    Returns:
        Each word and, if it holds spaces, each part of it, since a variable
        may hold several names; no counts, and of a filter's arguments only
        those that are files (``dd``'s without ``if=``).
    """
    names: list[str] = []
    for word in words:
        text = word.lstrip(COUNT_WORD + FILTER_WORD)
        for given in dict.fromkeys([text, *text.split()]):
            name = given.removeprefix("if=") if word.startswith(FILTER_WORD) else given
            if (
                COUNT.fullmatch(name)
                or (word.startswith(COUNT_WORD) and "$" in name)
                or (word.startswith(FILTER_WORD) and not _is_file(name, cwd))
            ):
                continue
            names.append(name)
    return names


def _is_file(name: str, cwd: Path | None) -> bool:
    """Tell whether an argument of a filter is a file and not its script.

    Args:
        name: The argument.
        cwd: The current directory; if None, only absolute paths and those
            from ``~`` count.

    Returns:
        Whether it is the path of a file.
    """
    path = os.path.expanduser(name)
    return (cwd is not None or os.path.isabs(path)) and os.path.isfile(Path(cwd or "/", path))


def join_substitutions(tokens: Sequence[str]) -> list[str]:
    """Move unquoted substitutions in gh and glab commands behind the command.

    ``-f body=$ ( cat f ) --jq .x`` becomes ``-f body=$ --jq .x ( cat f )``:
    the word keeps its ``$``, so it still counts as cut
    (``cut_at_substitution``). A process substitution leaves a word
    (``PROCESS``).

    Args:
        tokens: Output of ``profile_gate.tokenize``.

    Returns:
        The tokens, with such commands in one piece (also those that a
        variable may name).
    """
    parts = split_operators(tokens)
    out: list[str] = []
    moved: list[str] = []
    call = comment = False
    i = 0
    while i < len(parts):
        part = parts[i]
        before = out[-1] if out else ""
        comment = (comment or part == COMMENT) and part != "\n"
        if not comment and call and part == "(" and (before.endswith("$") or before in ("<", ">")):
            end = _group_end(parts, i)
            if before in ("<", ">"):
                out[-1] = PROCESS
                if out[-2].endswith(("=", "@")):
                    out[-2:] = [out[-2] + PROCESS]
            moved += ["(", *join_substitutions(parts[i + 1 : end]), ")"]
            i = end + 1
            continue
        if not comment and part in SEPARATORS:
            out, moved, call = out + moved, [], False
        call = call or command_name(part) in ("gh", "glab") or part.startswith("$")
        out.append(part)
        i += 1
    return out + moved


def _group_end(parts: Sequence[str], start: int) -> int:
    """Find the ``)`` that closes a group.

    Args:
        parts: The words and operators.
        start: The index of its ``(``.

    Returns:
        The index of the ``)``, or the number of parts if it isn't closed.
    """
    for cases in (True, False):
        # For each open parenthesis, how many case commands are open in it
        opened: list[int] = []
        for i in range(start, len(parts)):
            if parts[i] == "(":
                opened.append(0)
            elif parts[i] in ("case", "esac"):
                opened[-1] += 1 if parts[i] == "case" else -1
            elif parts[i] == ")" and not (cases and opened[-1] > 0):
                # Not in case x in x) ...: that ) closes nothing
                opened.pop()
                if not opened:
                    return i
    return len(parts)
