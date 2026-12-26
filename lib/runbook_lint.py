"""Find prose in the command blocks of Markdown files (runbooks, to-dos, instruction sets).

Run as ``runbook-lint <file.md>...`` (``bin/runbook-lint``). A command block (a fenced block tagged
``sh``, ``bash``, ``zsh``, ``fish`` or ``shell``) holds only commands and ``#`` comments, so that it
can be pasted as a whole (convention ``K-RUNBOOK``). One line per finding: ``<file>:<line>: prose
in a command block: <text>``.

A shell accepts almost any words as a command, so the lint reports only what is clearly prose, to
stay free of false alarms: a capitalized word followed by a lower-case one (``Then restart ...``),
a list item, or a line of words that ends like a sentence. Other prose passes. Here-documents,
multi-line strings and continued lines are skipped.

Exit status: 0 without findings, 1 with findings, 2 on a usage error or an unreadable file.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

#: Info strings of fenced blocks that hold commands to paste.
SHELLS = frozenset({"sh", "bash", "zsh", "fish", "shell"})

_FENCE = re.compile(r"\s*(?:>\s*)*(?P<fence>`{3,}|~{3,})\s*(?P<info>[\w-]*)(?P<rest>.*)")
_HEREDOC = re.compile(r"(?<!<)<<-?\s*(?P<quote>['\"]?)(?P<word>[A-Za-z_]\w*)(?P=quote)")
_PROSE = re.compile(
    r"[A-Z][a-z']*[,:]? +`?[a-z]+\b(?![./=-]\S)"  # a capitalized word, then a lower-case one
    r"|(?:[-*]|\d+[.)]) +\S"  # a list item
    r"|(?!(?:echo|printf) )[a-z]+(?: +[\w`'\"(),-]+){2,} +[A-Za-z)`]+[.:]$"  # a sentence's end
)


def _open_quote(line: str, quote: str) -> str:
    """Return the quote still open at the end of a line.

    Args:
        line: A line of shell code.
        quote: The quote open at its start, or an empty string.

    Returns:
        ``'``, ``"`` or an empty string.
    """
    escaped = False
    previous = " "
    for char in line:
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "#" and previous.isspace():
            break
        previous = char
    return quote


def _command_blocks(text: str) -> Iterator[list[tuple[int, str]]]:
    """Yield the numbered lines of each fenced block tagged with a shell."""
    fence = ""
    block: list[tuple[int, str]] | None = None
    for number, line in enumerate(text.splitlines(), 1):
        match = _FENCE.match(line)
        if not fence:
            if match:
                fence = match["fence"]
                block = [] if match["info"].lower() in SHELLS else None
        elif match and match["fence"].startswith(fence) and not (match["info"] or match["rest"]):
            if block is not None:
                yield block
            fence, block = "", None
        elif block is not None:
            block.append((number, line))
    if block is not None:
        yield block


def prose_lines(text: str) -> list[tuple[int, str]]:
    """Find the lines of prose in a Markdown text's command blocks.

    Args:
        text: The Markdown text.

    Returns:
        Line number and stripped text of each finding.
    """
    found = []
    for block in _command_blocks(text):
        heredoc = quote = ""
        continued = False
        for number, line in block:
            stripped = line.strip()
            if heredoc:
                heredoc = "" if stripped == heredoc else heredoc
                continue
            if not quote and not continued and _PROSE.match(stripped):
                found.append((number, stripped))
                continue
            if not quote and (match := _HEREDOC.search(line)):
                heredoc = match["word"]
                continued = False
                continue
            quote = _open_quote(line, quote)
            continued = not quote and line.endswith("\\")
    return found


def main(argv: Sequence[str] | None = None) -> int:
    """Check the files named on the command line.

    Args:
        argv: The arguments, by default those of the process.

    Returns:
        The exit status.
    """
    parser = argparse.ArgumentParser(
        prog="runbook-lint", description="Find prose in the command blocks of Markdown files."
    )
    parser.add_argument("files", nargs="+", metavar="file.md", type=Path)
    status = 0
    for path in parser.parse_args(argv).files:
        try:
            findings = prose_lines(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as error:
            print(f"runbook-lint: {path}: {error}", file=sys.stderr)
            status = 2
            continue
        for number, line in findings:
            print(f"{path}:{number}: prose in a command block: {line}")
            status = status or 1
    return status
