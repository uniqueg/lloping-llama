"""How gaps are fixed: one-line descriptions, and the question of an undecided gap."""

from __future__ import annotations

import datetime
from typing import Any

from repo_policy.spec import Item, PolicyException


def fix_text(fix: dict[str, Any]) -> str:
    """Describe a fix in one line.

    Args:
        fix: The fix (``class`` and its fields).

    Returns:
        The description.
    """
    if "question" in fix:
        options = "; ".join(
            f"({chr(ord('a') + index)}) {option}" for index, option in enumerate(fix["options"])
        )
        return (
            f"owner decides: {fix['question']} Options: {options}. "
            f"Recommended: {fix['recommendation']}"
        )
    kind = fix.get("class", "")
    text = {
        "agent-pr": f"agent PR ({fix.get('lane', 'full')} lane)",
        "owner-command": f"owner: `{fix.get('command', '')}`",
        "ui-only": f"owner, in the UI: {fix.get('path', '')}",
        "maintainer": "maintainer",
        "exception": "exception",
    }.get(kind, kind)
    return f"{text} ({fix['note']})" if fix.get("note") else text


def undecided_fix(
    repo: str, item: Item, exception: PolicyException, fix: dict[str, Any], today: datetime.date
) -> dict[str, Any]:
    """Return the fix of a gap whose exception the owner hasn't decided.

    Args:
        repo: The repository name.
        item: The item.
        exception: The exception that doesn't count.
        fix: The item's own fix, with templates filled in.
        today: The date of the run.

    Returns:
        A fix of class ``exception``: the question for the owner, the
        options and the recommendation.
    """
    until = f"until {exception.expires}"
    if exception.expires < today:
        until = f"again, with a new date (the entry expired on {exception.expires})"
    return {
        "class": "exception",
        "question": (
            f"Is `{repo}` excepted from `{item.id}` ({item.title}) {until}? "
            f"Reason given: {exception.reason}."
        ),
        "options": [
            f"meet the item: {fix_text(fix)}",
            f"except it: the owner records an approved decision whose question, `repos` and "
            f"`items` name `{repo}` and `{item.id}`, and the exception cites its ID and ends no "
            "later",
        ],
        "recommendation": "(a), unless the owner confirms the reason given",
    }
