"""Checks against public HTTPS APIs (Read the Docs, Zenodo, Codecov)."""

from __future__ import annotations

from repo_policy.checks.base import PLACEHOLDER, Context, NotChecked, join, subset_mismatches
from repo_policy.spec import Item


def check_external(ctx: Context, item: Item) -> list[str]:
    """Read a public HTTPS API (Read the Docs, Zenodo, Codecov) and compare.

    Args:
        ctx: The repository context.
        item: The item; ``check.url`` (a template) and optional ``expect``.

    Returns:
        The gaps.

    Raises:
        NotChecked: If the URL has a placeholder without a value.
    """
    url = ctx.fill(item.check["url"])
    unfilled = PLACEHOLDER.findall(url)
    if unfilled:
        raise NotChecked(
            f"no value for {join(unfilled)} in `vars` of repository `{ctx.entry.name}`"
        )
    data = ctx.fetch(url)
    return subset_mismatches(item.check.get("expect", {}), data)
