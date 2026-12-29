"""Shell syntax helpers of the profile gate: operators, quote nesting, here-document readers.

Part of the profile gate (``profile_gate.py``): splitting joined operator
tokens, the state its quote scanners (``profile_gate.join_continuations``,
``profile_gate.split_heredocs``, ``profile_gate.decode_quotes``) keep for substitutions in double
quotes (``Nesting``) and for parentheses (``Parens``), and the commands that
read a line's here-document bodies (``heredoc_readers``). Imports nothing
from the gate.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

# Tokens that end a simple command
SEPARATORS = frozenset({"&&", "||", ";", ";;", "|", "|&", "&", "\n", "(", ")"})
# Follows a $name in double quotes (see ``profile_gate.mark_literals``)
QUOTED = "\x04"
# Characters of shell operators, and the operators in a token that shlex joined
OPERATOR_CHARS = frozenset("();<>|&\n")
OPERATOR = re.compile(r"&&|\|\||;;|\|&|[<>]+&?|&>|[;&|()\n]")
# Characters before a word: a # after one of them starts a comment
# (not ")": whether one ends a word depends on its "(", see ``Parens``)
WORD_BREAKS = frozenset(" \t\n;&|(<>")


def split_operators(tokens: Sequence[str]) -> list[str]:
    """Split operator tokens that shlex joined (``&&`` and a newline, ``);``).

    Args:
        tokens: Output of ``profile_gate.tokenize``.

    Returns:
        The tokens, with each operator on its own.
    """
    out: list[str] = []
    for token in tokens:
        if token and set(token) <= OPERATOR_CHARS:
            out += OPERATOR.findall(token)
        else:
            out.append(token)
    return out


def _starts_word(pieces: Sequence[str]) -> bool:
    r"""Tell whether a character after these pieces of a command starts a word.

    Args:
        pieces: The pieces of the command before it, as ``profile_gate.split_heredocs``
            keeps them: an escape (``\ ``, ``\;``) is one piece.

    Returns:
        True at the start of the command and after a word break (see
        ``WORD_BREAKS``); an escaped character continues the word, and a
        line continuation (backslash and newline) counts as nothing
        (``x \<newline>#y``: a comment; ``x\<newline>#y``: the word ``x#y``).
    """
    for piece in reversed(pieces):
        if piece == "\\\n":
            continue
        if len(piece) == 2 and piece.startswith("\\"):
            return False
        return piece[-1:] in WORD_BREAKS
    return True


class Nesting:
    """Substitutions in double quotes, whose text has quotes and comments of its own.

    In ``"$(cmd 'a"b')"`` and ``"`cmd 'a"b'`"``, the shell reads the
    substitution's command as a line of its own: its single quotes count,
    and its double quotes don't close the outer ones. A scanner that meets
    ``$(`` (not ``$((``) or a backquote in double quotes leaves the quotes
    (``enters``) and returns to them where the substitution ends
    (``leaves``, ``leaves_backquotes``). Used by ``profile_gate.join_continuations``,
    ``profile_gate.split_heredocs`` and ``profile_gate.decode_quotes``.

    Attributes:
        stack: For each substitution entered from double quotes, the number
            of open parentheses (see ``Parens``) before its ``(``, or -1
            for backquotes.
    """

    def __init__(self) -> None:
        """Start outside substitutions."""
        self.stack: list[int] = []

    def enters(self, command: str, i: int, parens: Parens) -> bool:
        """Tell whether a substitution in double quotes starts at ``command[i]``.

        Args:
            command: The command line.
            i: The index, in double quotes.
            parens: The scanner's parentheses.

        Returns:
            Whether ``$(`` or a backquote starts there; if so, it is entered.
        """
        if command.startswith("$(", i) and not command.startswith("$((", i):
            self.stack.append(len(parens.open))
            return True
        if command[i] == "`":
            self.stack.append(-1)
            return True
        return False

    def leaves(self, parens: Parens) -> str:
        """Tell the quote after a ``)`` that the scanner just closed.

        Args:
            parens: The scanner's parentheses, after the ``)``.

        Returns:
            ``'"'`` if the ``)`` ends a substitution entered from double
            quotes, which is left; otherwise an empty string.
        """
        if self.stack and self.stack[-1] == len(parens.open):
            self.stack.pop()
            return '"'
        return ""

    def leaves_backquotes(self, backquoted: bool) -> str:
        """Tell the quote after a backquote outside quotes.

        Args:
            backquoted: Whether the backquote opened backquotes.

        Returns:
            ``'"'`` if it closes backquotes entered from double quotes,
            which are left; otherwise an empty string.
        """
        if not backquoted and self.stack and self.stack[-1] == -1:
            self.stack.pop()
            return '"'
        return ""


class Parens:
    """What the parentheses a scanner meets open, to tell where a ``#`` starts a comment.

    A ``)`` that closes a subshell or ``((...))`` ends a word, so a ``#``
    right after it starts a comment, as in bash and zsh. One that closes
    ``$(``, ``$((``, ``<(``, ``>(``, zsh's ``=(`` or a zsh glob group
    (``a(b)``) is part of a word, and the word goes on (``$(x)#y``). After
    an array (``x=(a)#``: a word in bash, a comment in zsh) or a ``)``
    without a ``(`` (a ``case`` pattern, also in a substitution), the gate
    can't tell. Used by ``profile_gate.join_continuations`` and ``profile_gate.split_heredocs``.

    Attributes:
        open: What each ``(`` not yet closed opened: ``"word"``,
            ``"group"`` or ``"unsure"``.
        closed: What the ``)`` at each index of the scanner's pieces closed.
    """

    def __init__(self) -> None:
        """Start with no parentheses."""
        self.open: list[str] = []
        self.closed: dict[int, str] = {}

    def opening(self, pieces: Sequence[str]) -> None:
        """Record a ``(`` after these pieces of the command.

        Args:
            pieces: The pieces before it (see ``_starts_word``).
        """
        last = _last_piece(pieces)
        before = pieces[last] if last >= 0 else ""
        if before in ("$", "<", ">"):
            kind = "word"
        elif before == "=":
            kind = "word" if _starts_word(pieces[:last]) else "unsure"
        else:
            kind = "group" if _starts_word(pieces) else "word"
        self.open.append(kind)

    def closing(self, pieces: Sequence[str]) -> None:
        """Record a ``)`` that comes next after these pieces of the command.

        Args:
            pieces: The pieces before it; it becomes the next one.
        """
        self.closed[len(pieces)] = self.open.pop() if self.open else "unsure"

    def comment_at(self, pieces: Sequence[str]) -> bool:
        """Tell whether a ``#`` after these pieces starts a comment.

        Args:
            pieces: The pieces before it.

        Returns:
            Whether it starts a word (see ``_starts_word``), or follows a
            ``)`` that closed a subshell or ``((...))``.

        Raises:
            ValueError: If it follows a ``)`` the gate can't tell.
        """
        kind = self.closed.get(_last_piece(pieces))
        if kind == "unsure":
            raise ValueError("cannot tell whether a # after ) starts a comment")
        return kind == "group" if kind else _starts_word(pieces)


def _last_piece(pieces: Sequence[str]) -> int:
    """Find the last piece that isn't a line continuation.

    Args:
        pieces: Pieces of a command (see ``_starts_word``).

    Returns:
        Its index, or -1 if there is none.
    """
    i = len(pieces) - 1
    while i >= 0 and pieces[i] == "\\\n":
        i -= 1
    return i


def heredoc_readers(tokens: Sequence[str]) -> list[list[str]]:
    """Find the commands of a line that read its here-document bodies.

    Args:
        tokens: Output of ``profile_gate.tokenize`` for the operator's line.

    Returns:
        Each command with a ``<<`` and each command it pipes into (``|``,
        ``|&``), without redirections; none if no command has a ``<<``.
    """
    segments: list[list[str]] = [[]]
    separators: list[str] = []
    for token in split_operators(tokens):
        if token in SEPARATORS:
            segments.append([])
            separators.append(token)
        else:
            segments[-1].append(token)
    readers: list[list[str]] = []
    for i, segment in enumerate(segments):
        if not any(t.startswith("<<") and not t.startswith("<<<") for t in segment):
            continue
        readers.append(segment)
        while i < len(separators) and separators[i] in ("|", "|&"):
            i += 1
            readers.append(segments[i])
    words: list[list[str]] = []
    for segment in readers:
        kept: list[str] = []
        redirect = False
        for token in segment:
            operator = bool(token) and set(token) <= OPERATOR_CHARS
            if not redirect and not operator:
                kept.append(token)
            redirect = operator and not set(token).isdisjoint("<>")
        words.append(kept)
    return words
