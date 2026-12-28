"""Files whose content a ``gh api`` call sends without naming them as body files.

Part of the profile gate (``profile_gate.py``). ``-F key=@file`` and ``--input
file`` name their file; a call may also get a file's content from its
standard input (``--input - < file``, ``cat file | gh api ... --input -``) or
from a substitution (``-f body="$(cat file)"``, ``--input <(cat file)``).
``mark_sources`` finds those files while the line's redirections and
substitutions are still there and leaves a marked word per file in the
command, so that the gate expands its variables like any other word's;
``take_sources`` takes them out again. The files are then checked like named
ones (``profile_gate.body_file_denials``).

An unquoted substitution ends the command for the gate's reader
(``profile_gate.tokenize``), so the call's words after it (``-f x=$(date)
--input file``) are passed on in the same way.

Only files that plain readers (``FILE_READERS``) print as they are count.
"""

from __future__ import annotations

import itertools
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass

from profile_gate_common import COMMENT, command_name
from profile_gate_syntax import OPERATOR_CHARS, SEPARATORS, split_operators

# Commands that print the files they are given, with their options that take
# the next word as a value
_COUNTS = frozenset({"-n", "-c", "--lines", "--bytes"})
FILE_READERS = {
    "base64": frozenset({"-w", "--wrap"}),
    "cat": frozenset[str](),
    "head": _COUNTS,
    "nl": frozenset({"-b", "-d", "-f", "-h", "-i", "-l", "-n", "-s", "-v", "-w"}),
    "od": frozenset({"-A", "-N", "-j", "-t"}),
    "strings": frozenset({"-e", "-n", "-t"}),
    "tac": frozenset({"-s", "--separator"}),
    "tail": _COUNTS | {"-s", "--pid", "--sleep-interval"},
    "xxd": frozenset({"-c", "-g", "-l", "-o", "-s"}),
}
# Words before a reader, and the words that open and close a group
PREFIXES = frozenset({"!", "builtin", "command", "do", "else", "sudo", "then", "time", "{"})
GROUPS = {")": "(", "}": "{", "done": "do", "fi": "then"}
# Starts a word that names a file whose content the call gets on its standard
# input, or in a field value or a process substitution, and one that stands
# for a word of the call after an unquoted substitution
STDIN_SOURCE = "\x04<"
VALUE_SOURCE = "\x04$"
LATER_WORD = "\x04."
# A field: -f key=, --field=key=, key= (after -f), not an endpoint
FIELD = re.compile(r"(?:-[fF]=?|--(?:raw-)?field=)?[^=\s/?$<>()-][^=\s/?$<>()]*=")
# A substitution inside a quoted word, as profile_gate.tokenize leaves it
QUOTED_SUBSTITUTION = re.compile(r"\$ ?\(([^()]*)\)")
# A count (head -n 5, tail -n +3, head -c 1k), or a file descriptor before a redirection
COUNT = re.compile(r"[+-]?\d+[a-zA-Z]*")


@dataclass(frozen=True)
class Sources:
    """What the words of a call don't show, expanded like them.

    Attributes:
        stdin: Files that are the call's standard input.
        values: Files that a substitution puts into the call.
        later: The call's words after an unquoted substitution.
    """

    stdin: tuple[str, ...] = ()
    values: tuple[str, ...] = ()
    later: tuple[str, ...] = ()


def files_read(parts: Sequence[str]) -> list[str]:
    """List the files that a command line prints as they are.

    Args:
        parts: The line's words and operators (see ``split_operators``).

    Returns:
        The arguments and ``<`` targets of its ``FILE_READERS``, and the
        target of a ``<`` without a command (``$(< file)``).
    """
    files: list[str] = []
    words: list[str] = []
    targets: list[str] = []
    previous = ""
    for part in [*parts, ";"]:
        if part in SEPARATORS:
            while words and words[0] in PREFIXES:
                del words[0]
            if words and command_name(words[0]) in FILE_READERS:
                files += _operands(words) + targets
            elif not words:
                files += targets
            words, targets = [], []
        elif previous == "<":
            targets.append(part)
        elif not _is_operator(part) and not _is_operator(previous, separators=False):
            words.append(part)
        previous = part
    return files


def _operands(words: Sequence[str]) -> list[str]:
    """List the files that a reader is given.

    Args:
        words: The command, one of ``FILE_READERS``.

    Returns:
        Its arguments without options, their values and counts.
    """
    name = command_name(words[0])
    options = FILE_READERS[name]
    files: list[str] = []
    for before, word in itertools.pairwise(words):
        # tail -fn 5: the last letter of a cluster takes the value
        cluster = name in ("head", "tail") and before[:1] == "-" != before[1:2]
        option = f"-{before[-1]}" if cluster else before
        if not word.startswith("-") and option not in options and not COUNT.fullmatch(word):
            files.append(word)
    return files


def _pipe_start(parts: Sequence[str], first: int, pipe: int) -> int:
    """Find where the command that a pipe reads starts.

    Args:
        parts: The words and operators.
        first: The start of the simple command before the pipe.
        pipe: The index of the pipe.

    Returns:
        ``first``, or the start of the group, loop or ``if`` that ends there.
    """
    end = pipe - 1
    close = parts[end] if end >= 0 else ""
    # A closing word counts only where a command would start (not echo done)
    if close not in GROUPS or (close != ")" and end and parts[end - 1] not in SEPARATORS):
        return first
    depth = 0
    for i in range(end, -1, -1):
        depth += (parts[i] == close) - (parts[i] == GROUPS[close])
        if depth == 0:
            substitution = i > 0 and (parts[i - 1] in ("<", ">") or parts[i - 1].endswith("$"))
            return first if substitution else i
    return first


def _is_operator(part: str, separators: bool = True) -> bool:
    """Tell whether a part of a line is an operator.

    Args:
        part: The word or operator.
        separators: Whether the operators between commands count too, not
            only redirections.

    Returns:
        Whether it is one.
    """
    if not part or not set(part) <= OPERATOR_CHARS:
        return False
    return separators or part not in SEPARATORS


def _quoted_files(word: str) -> list[str]:
    """List the files that the substitutions in a quoted word print.

    Args:
        word: The word, e.g. ``body=$(cat file)``.

    Returns:
        The files.
    """
    files: list[str] = []
    for m in QUOTED_SUBSTITUTION.finditer(word):
        lexer = shlex.shlex(m[1], posix=True, punctuation_chars="();<>|&\n")
        lexer.whitespace_split = True
        lexer.commenters = ""
        try:
            parts = list(lexer)
        except ValueError:
            parts = m[1].split()
        files += files_read(split_operators(parts))
    return files


def _group_end(parts: Sequence[str], start: int) -> int:
    """Find the ``)`` that closes a group.

    Args:
        parts: The words and operators.
        start: The index of its ``(``.

    Returns:
        The index of the ``)``, or the number of parts if it isn't closed.
    """
    depth = 0
    for i in range(start, len(parts)):
        depth += (parts[i] == "(") - (parts[i] == ")")
        if depth == 0:
            return i
    return len(parts)


def mark_sources(tokens: Sequence[str]) -> list[str]:
    """Mark the files whose content the ``gh api`` calls of a line get.

    Args:
        tokens: Output of ``profile_gate.tokenize``.

    Returns:
        The tokens; after the word ``api`` of a command that gets the
        content of files, one word per file (``STDIN_SOURCE`` or
        ``VALUE_SOURCE`` and the path as written), and one per word after
        an unquoted substitution (``LATER_WORD``).
    """
    return _mark(split_operators(tokens)) if "api" in tokens else list(tokens)


def _mark(parts: Sequence[str]) -> list[str]:
    """Mark the files of a line or a substitution (see ``mark_sources``).

    Args:
        parts: Its words and operators.

    Returns:
        The parts with the marked words.
    """
    out: list[str] = []
    api = -1  # where the current command's word api is in out
    first = 0  # where the current command starts in parts
    found: list[str] = []
    cut = False  # whether a substitution ended the call for the gate's reader
    comment = False  # runs to the end of the line
    i = 0
    while i < len(parts):
        part, before = parts[i], parts[i - 1] if i else ""
        comment = (comment or part == COMMENT) and part != "\n"
        if comment:
            out.append(part)
            i += 1
            continue
        if part == "(" and (before == "<" or before.endswith("$")):
            # A substitution: the command goes on after it
            end = _group_end(parts, i)
            group = parts[i + 1 : end]
            herestring = parts[i - 2 : i - 1] == ["<<<"]
            if api >= 0 and (before == "<" or FIELD.match(before)):
                found += [VALUE_SOURCE + f for f in files_read(group)]
            elif herestring:
                found += [STDIN_SOURCE + f for f in files_read(group)]
            cut = api >= 0
            out += [part, *_mark(group), *parts[end : end + 1]]
            i = end + 1
            continue
        if part in SEPARATORS:
            if api >= 0:
                out[api + 1 : api + 1] = found
            piped = part in ("|", "|&")
            read = files_read(parts[_pipe_start(parts, first, i) : i]) if piped else []
            found = [STDIN_SOURCE + f for f in read]
            api, first, cut = -1, i + 1, False
        elif before == "<":
            found.append(STDIN_SOURCE + part)
        elif before == "<<<":
            found += [STDIN_SOURCE + f for f in _quoted_files(part)]
        elif api < 0 and part == "api":
            api = len(out)
        elif api >= 0 and not _is_operator(part):
            if FIELD.match(part):
                found += [VALUE_SOURCE + f for f in _quoted_files(part)]
            if cut:
                found.append(LATER_WORD + part)
        out.append(part)
        i += 1
    if api >= 0:
        out[api + 1 : api + 1] = found
    return out


def split_marks(words: Sequence[str]) -> tuple[list[str], list[str]]:
    """Separate a command's own words from the marked ones.

    Args:
        words: The command's words.

    Returns:
        The words as they were written, and the marked ones.
    """
    marks = (STDIN_SOURCE, VALUE_SOURCE, LATER_WORD)
    marked = [w for w in words if w.startswith(marks)]
    return [w for w in words if not w.startswith(marks)], marked


def take_sources(words: Sequence[str]) -> tuple[list[str], Sources]:
    """Take the marked words out of a command.

    Args:
        words: The command's words, expanded.

    Returns:
        The command as it was written, and its files.
    """
    found: dict[str, list[str]] = {STDIN_SOURCE: [], VALUE_SOURCE: [], LATER_WORD: []}
    kept: list[str] = []
    for word in words:
        if word[:2] in found:
            found[word[:2]].append(word[2:])
        else:
            kept.append(word)
    return kept, Sources(*(tuple(files) for files in found.values()))
