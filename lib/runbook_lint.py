"""Find prose in the command blocks of Markdown files (convention ``K-RUNBOOK``).

Run as ``runbook-lint <file.md>...`` (``bin/runbook-lint``). One line per finding: ``<file>:<line>:
prose in a command block: <text>``. A shell accepts almost any words as a command, so only clear
cases are reported, to stay free of false alarms; other prose passes.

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

_FENCE = re.compile(
    r"(?P<quoted>\s*(?:>\s*)*)(?P<fence>`{3,}(?!.*`)|~{3,})\s*(?P<info>[\w-]*)(?P<rest>.*)"
)
_QUOTE_PREFIX = re.compile(r"\s*(?:>\s?)+")
_HEREDOC = re.compile(r"<<-?\s*\\?(?P<quote>['\"]?)(?P<word>[A-Za-z_]\w*)(?P=quote)")
_PROSE = re.compile(
    r"[A-Z][a-z']*[,:]? +`?[a-z]+\b(?![./=-]\S)"  # a capitalized word, then a lower-case one
    r"|(?:[-*]|\d+\.) +\S"  # a list item
    r"|(?!(?:echo|printf) )[a-z]+(?: +[\w`'\"(),-]+){2,} +[A-Za-z)`]+\.$"  # a sentence's end
)


def _scan(line: str, open_: list[str]) -> tuple[list[str], bool]:
    """Follow the quotes and brackets of a line of shell code.

    Args:
        line: The line.
        open_: The quotes and brackets open at its start, innermost last; updated in place.

    Returns:
        The end words of the here-documents it starts, and whether the next line continues it.
    """
    words: list[str] = []
    i = 0
    while i < len(line):
        char, inner = line[i], open_[-1] if open_ else ""
        step = 1
        if inner == "'":
            if char == "'":
                open_.pop()
        elif char == "\\":
            if i == len(line) - 1:
                return words, True
            step = 2
        elif char == '"':
            if inner == '"':
                open_.pop()
            else:
                open_.append('"')
        elif inner == '"' and not line.startswith("$(", i):
            pass
        elif line.startswith(("((", "$((", "$("), i):
            step = line.index("(", i) - i + 1
            if line.startswith("(", i + step):
                step += 1
                open_.append("((")
            else:
                open_.append("(")
        elif char in "'(":
            open_.append(char)
        elif char == ")":
            if inner == "((":
                step = 2
            if inner:
                open_.pop()
        elif char == "#" and (i == 0 or line[i - 1].isspace()):
            break
        elif line.startswith("<<<", i):
            step = 3
        elif "((" not in open_ and (match := _HEREDOC.match(line, i)):
            words.append(match["word"])
            step = match.end() - i
        i += step
    return words, False


def _command_blocks(text: str) -> Iterator[list[tuple[int, str]]]:
    """Yield the numbered lines of each fenced block tagged with a shell."""
    fence = ""
    quoted = False
    block: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines(), 1):
        if fence and quoted:
            prefix = _QUOTE_PREFIX.match(line)
            if prefix:
                line = line[prefix.end() :]
            else:  # the quote ends, and its block with it
                yield block
                fence, block = "", []
        match = _FENCE.match(line)
        if not fence:
            if match:
                fence, quoted = match["fence"], ">" in match["quoted"]
                shell = match["info"].lower() in SHELLS
        elif match and match["fence"].startswith(fence) and not (match["info"] or match["rest"]):
            yield block
            fence, block = "", []
        elif shell:
            block.append((number, line))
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
        heredocs: list[str] = []
        open_: list[str] = []
        continued = False
        for number, line in block:
            stripped = line.strip()
            if heredocs:
                if stripped == heredocs[0]:
                    heredocs.pop(0)
            elif not open_ and not continued and _PROSE.match(stripped):
                found.append((number, stripped))
            else:
                heredocs, continued = _scan(line, open_)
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
