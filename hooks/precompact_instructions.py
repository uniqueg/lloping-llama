#!/usr/bin/env python3
"""PreCompact hook that prints standing instructions for the compaction summary.

Claude Code runs this hook before a manual ``/compact`` and before automatic compaction (see
``hooks.json``) and uses its stdout as instructions for the summary that replaces the
conversation. The text lives in ``compact-instructions.md`` next to this script, so it can be
read, reviewed and extended in one place. Text the user passes to ``/compact <instructions>``
reaches the summary on its own (the hook gets it as ``custom_instructions``); when there is
some, the hook adds a note that the user's text wins where the two conflict.

The hook never blocks compaction and never asks: it always exits 0, prints only plain text (a
JSON object on stdout would be read as a hook decision), and on any error prints what it has, or
nothing, so compaction goes ahead with Claude Code's default instructions. Output is cut to
``LIMIT`` characters, Claude Code's cap for PreCompact stdout. Only the Python standard library
is used.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TextIO

#: The file with the standing summary instructions.
INSTRUCTIONS = Path(__file__).resolve().parent / "compact-instructions.md"

#: Claude Code's cap for a PreCompact hook's stdout, in characters.
LIMIT = 10_000

#: Added when the user passed instructions to ``/compact``.
CUSTOM_NOTE = (
    "The user also gave instructions with /compact for this summary: where they conflict with "
    "the instructions above, follow the user's."
)


def has_custom(payload: str) -> bool:
    """Tell whether the hook input carries non-empty ``/compact`` instructions.

    Args:
        payload: The hook input as read from stdin.

    Returns:
        True if ``custom_instructions`` is a non-blank string; False for anything else,
        unparseable input included.
    """
    try:
        event = json.loads(payload)
    except ValueError:
        return False
    if not isinstance(event, dict):
        return False
    custom = event.get("custom_instructions")
    return isinstance(custom, str) and bool(custom.strip())


def build(text: str, custom: bool) -> str:
    """Build the hook output.

    Args:
        text: The standing instructions.
        custom: Whether the user passed instructions to ``/compact``.

    Returns:
        The output, ending in a newline and at most ``LIMIT`` characters long; empty if the
        instructions are blank.
    """
    text = text.strip()
    if not text:
        return ""
    if custom:
        text = f"{text}\n\n{CUSTOM_NOTE}"
    return text[: LIMIT - 1] + "\n"


def main(stdin: TextIO, stdout: TextIO, stderr: TextIO, path: Path = INSTRUCTIONS) -> int:
    """Run the hook.

    Args:
        stdin: The hook input stream.
        stdout: Where the instructions go.
        stderr: Where errors go.
        path: The instructions file.

    Returns:
        Always 0: the hook never blocks compaction.
    """
    try:
        payload = stdin.read()
    except (OSError, ValueError):  # unreadable input: the instructions still apply
        payload = ""
    try:
        custom = has_custom(payload)
        stdout.write(build(path.read_text(encoding="utf-8"), custom))
    except Exception as error:  # noqa: BLE001 - fail open: never block compaction
        print(f"precompact_instructions: no instructions after an error: {error!r}", file=stderr)
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised by the subprocess test
    sys.exit(main(sys.stdin, sys.stdout, sys.stderr))
