"""Checks of the repository object: settings, any endpoint, the community profile."""

from __future__ import annotations

from typing import Any

from repo_policy.checks.base import (
    Context,
    NotChecked,
    _fmt,
    _join,
    subset_mismatches,
)
from repo_policy.gh import GhError
from repo_policy.spec import Item


def check_repo_settings(ctx: Context, item: Item) -> list[str]:
    """Compare fields of ``GET repos/<r>`` with the expected values.

    Args:
        ctx: The repository context.
        item: The item; ``check.equals`` maps fields to values.

    Returns:
        One gap per differing field.

    Raises:
        NotChecked: Without admin access, or if fields are missing (GitHub
            leaves admin-only fields out without admin access).
    """
    data = ctx.repo_data()
    if "permissions" in data and not data["permissions"].get("admin"):
        raise NotChecked("no admin access: GitHub leaves admin-only settings out")
    want: dict[str, Any] = item.check["equals"]
    missing = [key for key in want if key not in data]
    if missing:
        raise NotChecked(f"fields not in the API response (admin access?): {_join(missing)}")
    return [
        f"`{key}`: {_fmt(data[key])} (want {_fmt(value)})"
        for key, value in want.items()
        if data[key] != value
    ]


def check_endpoint(ctx: Context, item: Item) -> list[str]:
    """Read any API path and compare the response.

    Args:
        ctx: The repository context.
        item: The item; ``check.path``, optional ``expect`` (subset) and
            ``expect_status`` (``present`` or ``absent``).

    Returns:
        The gaps.
    """
    params = item.check
    path = ctx.fill(params["path"])
    status = params.get("expect_status", "present")
    try:
        data = ctx.gh.json(path)
    except GhError as error:
        if error.status != 404:
            raise
        # GitHub also answers 404 for what the caller can't see: trust it
        # only if the repository is readable and, for admin items, the
        # caller is an admin of it
        repo = ctx.repo_data()
        if item.tier == "admin" and not repo.get("permissions", {}).get("admin"):
            raise NotChecked(f"`{path}`: HTTP 404 without admin access may mean hidden") from error
        return [] if status == "absent" else [f"`{path}`: not found (HTTP 404)"]
    if status == "absent":
        return [f"`{path}`: present (want HTTP 404)"]
    if "expect" in params:
        return subset_mismatches(params["expect"], data)
    return []


def check_community_profile(ctx: Context, item: Item) -> list[str]:
    """Check GitHub's community profile.

    Args:
        ctx: The repository context.
        item: The item; ``check.require`` (keys of ``files``, or top-level
            keys such as ``description``) and optional ``min_health``.

    Returns:
        The gaps.
    """
    params = item.check
    data = ctx.gh.json(f"repos/{ctx.full_name}/community/profile")
    files = data.get("files") or {}
    missing = [key for key in params["require"] if not (files.get(key) or data.get(key))]
    gaps = [f"community profile lacks: {_join(missing)}"] if missing else []
    if "min_health" in params and (data.get("health_percentage") or 0) < params["min_health"]:
        gaps.append(
            f"health percentage {data.get('health_percentage')} (want ≥ {params['min_health']})"
        )
    return gaps
