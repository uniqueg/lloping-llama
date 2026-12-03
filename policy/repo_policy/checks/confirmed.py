"""Checks of recorded confirmations of facts no API shows."""

from __future__ import annotations

from repo_policy.checks.base import (
    Context,
)
from repo_policy.spec import Item


def check_confirmed(ctx: Context, item: Item) -> list[str]:
    """Check a recorded confirmation of a fact no API shows.

    Args:
        ctx: The repository context.
        item: The item; ``check.question``.

    Returns:
        A gap if no confirmation is recorded or it expired.
    """
    question = item.check["question"]
    confirmation = ctx.entry.confirmations.get(item.id)
    if confirmation is None:
        return [f"not confirmed: {question}"]
    if confirmation.expires < ctx.today:
        return [
            f"confirmation by {confirmation.by} of {confirmation.date} expired on "
            f"{confirmation.expires}: {question}"
        ]
    return []
