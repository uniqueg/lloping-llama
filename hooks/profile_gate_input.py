"""Substitutions in a ``gh api`` call, and the files that a command line prints.

Part of the profile gate (``profile_gate.py``). ``-F key=@file`` and
``--input file`` name the file they send; a call may also get a file's
content from its standard input (``--input - < file``, ``cat file | gh api
... --input -``) or from a substitution (``-f body="$(cat file)"``,
``--input <(cat file)``).

The gate doesn't work out which command feeds which: where a call reads its
standard input, a field holds a substitution or the call names a file (which
the line may have written), every file that the line prints, reads with ``<``
or copies counts (``printed_files``), wherever it stands.
Such files are then checked like named ones
(``profile_gate.body_file_denials``).

An unquoted substitution would end the command for the gate's reader
(``profile_gate.tokenize``); ``join_substitutions`` moves it behind the
command, so that the call's later words count.

Only the files of common readers, filters and copiers (``FILE_READERS``,
``FILTERS``, ``COPIERS``) count. Where another program's output feeds a call's standard input
(``feeders``), or a program writes a body file earlier in the line
(``written_files``), the gate can't tell what the call sends.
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
# Those whose -n or -c takes no count: the next word may be a file
COUNTLESS = frozenset({"bat", "cat", "less", "more", "nl", "sort", "uniq"})
# Commands that copy, move or link files; install only as a command of its own
COPIERS = frozenset({"cp", "install", "ln", "mv", "rsync", "scp"})
# Commands that print parts of the files after their script or pattern
FILTERS = frozenset(
    {"awk", "cut", "dd", "egrep", "fgrep", "grep", "jq", "rg", "sed", "xargs", "yq"}
)
# For the filters whose arguments can be told apart: how many words after an
# option aren't files, and the options that hold the script (or pattern),
# which is otherwise the first argument
_JQ = (
    {"--arg": 2, "--argjson": 2, "--slurpfile": 1, "--rawfile": 1, "--indent": 1, "-L": 1}
    | dict.fromkeys(("--args", "--jsonargs"), 1_000_000),
    frozenset({"-f", "--from-file"}),
)
_GREP = (
    dict.fromkeys(("-m", "-A", "-B", "-C", "-g", "-t", "--include", "--exclude"), 1),
    frozenset({"-e", "-f", "--regexp", "--file"}),
)
FILTER_OPTIONS: dict[str, tuple[dict[str, int], frozenset[str]]] = {
    "awk": ({"-v": 1, "-F": 1}, frozenset({"-f"})),
    "cut": (dict.fromkeys(("-b", "-c", "-d", "-f"), 1), frozenset()),
    "egrep": _GREP,
    "fgrep": _GREP,
    "grep": _GREP,
    "jq": _JQ,
    "rg": _GREP,
    "sed": ({"-l": 1}, frozenset({"-e", "-f", "--expression", "--file"})),
    "yq": _JQ,
}
# Commands that print nothing and write no file with content
QUIET = frozenset(
    {"", ":", "[", "[[", "cd", "chmod", "exit", "export", "false", "mkdir", "read"}
) | {*("rm", "set", "shift", "sleep", "test", "touch", "true", "unset", "wait")}
# Commands that write a file they name with what other files hold, or they read
OUTPUTS = frozenset({"cp", "dd", "install", "ln", "mv", "sort", "tee", "uniq", "xxd"})
# Commands that print only the line's own text, what they read, or what GitHub
# holds already; xargs runs another command
PLAIN = (
    FILE_READERS | FILTERS | QUIET | OUTPUTS | {"date", "echo", "gh", "printf", "tr", "wc"}
) - {"xargs"}
# Commands that may name a file without writing it
NON_WRITERS = PLAIN | {"diff", "file", "ls", "stat"}
# An option of timeout, or a duration
TIMEOUT_WORD = re.compile(r"-.*|[\d.]+[smhd]?")
# Words that may stand before a command's name
LEADERS = frozenset({"{", "!", "then", "do", "else", "elif", "time", "if", "while", "until"})
# Commands that end a group, whose whole output goes on
GROUP_ENDS = frozenset({"}", "done", "fi", "esac", "end"})
# First words of a part of a compound command that runs nothing itself
NO_PROGRAM = GROUP_ENDS | {"for", "case", "select", "function"}
# Options whose value is a count: -n 5, --lines 5, and a cluster (tail -fn 5)
COUNT_OPTION = re.compile(r"-[a-zA-Z]*[nc]|--lines|--bytes")
# A count (5, +3, 1k), or a file descriptor before a redirection
COUNT = re.compile(r"[+-]?\d+[a-zA-Z]*")
# A here-document's delimiter
DELIMITER = re.compile(r"-?\w+")
# Starts a word that should be a count, but isn't written out
COUNT_WORD = "\x06"
# Starts an argument of a filter that counts only if it is an existing file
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
# An assignment before a command
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
FIELD_OPTIONS = frozenset({"-f", "-F", "--field", "--raw-field", "--input"})


def printed_files(parts: Iterable[str]) -> list[str]:
    """List the files that the commands of a line or a substitution print.

    Args:
        parts: Its words and operators (see ``split_operators``).

    Returns:
        The words after each of ``FILE_READERS`` and ``FILTERS`` up to the
        end of its command, except options, and the target of every ``<``, as written;
        likewise the words after each of ``COPIERS``, the copy included;
        an argument of a filter that isn't a file by its place is marked
        (``FILTER_WORD``);
        a command in a variable (``$C file``) counts as a filter, with its
        own word, which may hold the file;
        also those of substitutions in quoted words. A word too many (the
        target of a ``>``) only makes the gate stricter.
    """
    files: list[str] = []
    reading = counting = filtering = comment = False
    place: FilterPlace | None = None
    previous = ""
    for part in parts:
        comment = (comment or part == COMMENT) and part != "\n"
        if comment:
            continue
        files += substituted_files(part)
        if part in COMMAND_ENDS:
            reading = counting = filtering = False
            place = None
        elif part and set(part) <= OPERATOR_CHARS:
            pass
        elif previous in ("<", "<>"):
            files.append(part)
        elif previous == "<<" and DELIMITER.fullmatch(part):
            pass
        elif counting and "$" in part and COUNT_OPTION.fullmatch(previous):
            files.append(COUNT_WORD + part)
        elif reading and not part.startswith("-"):
            files.append(part)
        elif filtering:
            sure = place and place.is_file(part) and previous not in (">", ">>")
            files.append(part if sure else FILTER_WORD + part)
            if part.startswith("if="):
                files.append(part.removeprefix("if="))
        if place:
            place.step(part)
        elif not reading and command_name(part) in FILTER_OPTIONS:
            place = FilterPlace(command_name(part))
        name = command_name(part)
        reading = reading or name in FILE_READERS | COPIERS
        counting = counting or name in FILE_READERS - COUNTLESS
        filtering = filtering or name in FILTERS
        if part.startswith("$") and (not previous or previous in SEPARATORS):
            filtering = True
            files.append(FILTER_WORD + part)
        previous = part
    return files


class FilterPlace:
    """Follows the arguments of a filter, to tell its files from its script.

    Attributes:
        counts: How many words after each option aren't files.
        scripts: The options that hold the script.
        skip: How many of the next words aren't files.
        script: Whether the script is still to come as an argument.
        file: Whether an option's file comes next (``--rawfile name file``).
    """

    def __init__(self, name: str) -> None:
        """Start behind the filter's name.

        Args:
            name: The filter, one of ``FILTER_OPTIONS``.
        """
        self.counts, self.scripts = FILTER_OPTIONS[name]
        self.skip = 0
        self.script = name != "cut"
        self.file = False

    def is_file(self, word: str) -> bool:
        """Tell whether the next word is a file by its place.

        Args:
            word: The word.

        Returns:
            Whether it is neither an option, nor an option's value or the script.
        """
        return not self.skip and (self.file or not (self.script or word.startswith("-")))

    def step(self, word: str) -> None:
        """Go on past a word.

        Args:
            word: The word, or an operator of a redirection.
        """
        if self.skip:
            self.skip -= 1
        elif self.file:
            self.file = False
        elif word in self.scripts:
            self.skip, self.script = 1, False
        elif word.startswith("-"):
            self.skip = self.counts.get(word, 0)
            self.file = word in ("--rawfile", "--slurpfile")
            self.script = self.script and not word.startswith(tuple(self.scripts))
        elif not (word and set(word) <= OPERATOR_CHARS):
            self.script = False


def simple_parts(parts: Iterable[str]) -> list[tuple[list[str], str]]:
    """Split a line into its simple commands, without comments.

    Args:
        parts: Its words and operators (see ``split_operators``).

    Returns:
        Each command's words and the operator that ends it (empty at the end).
    """
    commands: list[tuple[list[str], str]] = []
    words: list[str] = []
    comment = False
    for part in parts:
        comment = (comment or part == COMMENT) and part != "\n"
        if comment:
            continue
        if part == "|" and words[-1:] == [">"]:
            # >|, which split_operators takes for two operators
            continue
        if part in SEPARATORS:
            commands.append((words, part))
            words = []
        else:
            words.append(part)
    return [*commands, (words, "")]


def program(words: Sequence[str]) -> str:
    """Get the name of the program that a simple command runs.

    Args:
        words: Its words.

    Returns:
        The name behind keywords and assignments, or an empty string if it
        runs none (an option there continues a command after a substitution);
        ``env`` for commands that print the shell's variables or gh's token.
    """
    # Redirections may stand before the name (< file cmd)
    given = [
        w
        for previous, w in zip(["", *words], words, strict=False)
        if not (_is_operator(previous) or _is_operator(w))
    ]
    names = [w for w in given if w not in LEADERS and not ASSIGNMENT.match(w)]
    if names[:1] == ["timeout"]:
        names = [w for w in names[1:] if not TIMEOUT_WORD.fullmatch(w)] or names
    name = next(iter(names), "")
    if (names[1:] in ([], ["-p"]) and name in ("export", "set")) or names[:2] == ["gh", "auth"]:
        return "env"
    return "" if name.startswith("-") or name in NO_PROGRAM else command_name(name)


def _is_operator(word: str) -> bool:
    """Tell whether a word is a redirection operator, not text.

    Args:
        word: The word.

    Returns:
        Whether it only holds operator characters.
    """
    return bool(word) and set(word) <= OPERATOR_CHARS


def feeders(parts: Sequence[str]) -> list[str]:
    """List the programs whose output may reach a call's standard input.

    Args:
        parts: The line's words and operators, before ``join_substitutions``.

    Returns:
        The programs outside ``PLAIN``, or the variables that hold one, that
        stand in a pipeline before a ``gh`` command, a group or a command in
        a variable, those of a group before the pipe included, and those in
        ``<(...)`` or in a substitution of a here-string (``<<< "$(cmd)"``).
    """
    found: list[str] = []
    before: list[str] = []
    piped: list[str] = []
    # For each open parenthesis, whether the call reads what is printed in it
    groups: list[bool] = []
    for words, end in simple_parts(parts):
        name = program(words)
        takes = name.startswith("$") or any(command_name(w) == "gh" for w in words)
        opens = not name and end != "\n"
        if piped and (takes or opens or (words[:1] and words[0] in LEADERS)):
            found += piped
        if any(groups):
            found.append(name)
        for previous, word in zip(["", *words], words, strict=False):
            if previous == "<<<" and (m := SUBSTITUTED.search(word)):
                found += [program(w) for w, _ in simple_parts(_inner_parts(word[m.end() :]))]
        before.append(name)
        if end in ("|", "|&"):
            piped += before if not words or words[0] in GROUP_ENDS else [name]
        elif words or end != "\n":
            piped = []
        if end == "(":
            groups.append(words[-1:] in (["<"], ["<<<"]) or words[-2:] == ["<<<", "$"])
        elif end == ")" and groups:
            groups.pop()
    return [name for name in dict.fromkeys(found) if name and name not in PLAIN]


def written_files(parts: Sequence[str]) -> list[tuple[str, bool]]:
    """List the words of a line that may name a file it writes.

    Args:
        parts: Its words and operators.

    Returns:
        The targets of ``>``, and the words of the programs that may write a
        file they name (all but ``NON_WRITERS``, and ``sed -i``), each with
        whether the gate can't tell what goes into the file: True unless the
        line's own text or files that count as printed do
        (``printf ... > file``, ``cat file | tee file``).
    """
    files: list[tuple[str, bool]] = []
    piped = False
    before: list[str] = []
    closed = ""
    for words, end in simple_parts(parts):
        name = program(words)
        before.append(name)
        if closed == ")" or (words[:1] and words[0] in GROUP_ENDS):
            # What a group prints: any command before may stand in it
            piped = piped or not PLAIN.issuperset(before)
        closed = end
        in_place = name in ("sed", "yq") and any(w.startswith(("-i", "--in")) for w in words)
        for previous, word in zip(["", *words], words, strict=False):
            if previous and set(previous) <= {">", "&", "|"}:
                files.append((word, piped or name not in PLAIN))
            elif in_place or name not in NON_WRITERS:
                files.append((word, True))
            elif name in OUTPUTS:
                files.append((word, piped))
        piped = end in ("|", "|&") and (piped or name not in PLAIN)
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
    return printed_files(_inner_parts(text[m.end() :]))


def _inner_parts(inner: str) -> list[str]:
    """Split the text of a substitution in a quoted word into words and operators.

    Args:
        inner: The text after its ``$(``.

    Returns:
        The words and operators (see ``split_operators``).
    """
    lexer = shlex.shlex(inner, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        parts = list(lexer)
    except ValueError:
        # Unbalanced quotes
        parts = re.findall(r"[();<>|&\n]+|[^\s();<>|&\"'`]+", inner)
    return split_operators(parts)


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
