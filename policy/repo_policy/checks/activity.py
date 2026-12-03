"""Activity on dormant repositories, for the built-in item ``lifecycle.dormant``.

A dormant repository isn't maintained (design 5.1): a new commit or pull
request by a person asks whether it should be revived. Bots (Dependabot and
other ``[bot]`` accounts) don't count, because they keep proposing security
updates, which dormant repositories still get. The engine turns the findings
into a result; this module only reads.
"""

from __future__ import annotations

import datetime
from typing import Any

from repo_policy.checks.base import Context
from repo_policy.gh import GhError
from repo_policy.spec import RepoEntry

#: Without ``since``, activity within this many days counts.
DORMANT_WINDOW_DAYS = 90

#: The page size of the reads; a full page is reported as "or more".
PAGE = 100

#: How many pull request numbers a finding lists.
LISTED = 10


def activity_cutoff(entry: RepoEntry, today: datetime.date) -> datetime.date:
    """Return the first day whose activity counts.

    Args:
        entry: The repository's spec entry.
        today: The date of the run.

    Returns:
        The day after ``since``, or the start of the default window.
    """
    if entry.since is not None:
        return entry.since + datetime.timedelta(days=1)
    return today - datetime.timedelta(days=DORMANT_WINDOW_DAYS)


def _is_bot(account: dict[str, Any] | None, name: str = "") -> bool:
    """Return whether an account (or an unlinked author name) is a bot.

    Args:
        account: The GitHub account (``login``, ``type``), if linked.
        name: The author name of an unlinked commit.

    Returns:
        Whether the account type is ``Bot`` or the login or name ends in ``[bot]``.
    """
    if account is None:
        return name.endswith("[bot]")
    return account.get("type") == "Bot" or str(account.get("login", "")).endswith("[bot]")


def _list(ctx: Context, path: str) -> list[Any]:
    """Read the first page of a list endpoint.

    Args:
        ctx: The repository context.
        path: The API path.

    Returns:
        The items of the first page.

    Raises:
        GhError: If the request fails or the response isn't a list.
    """
    data = ctx.gh.json(path)
    if not isinstance(data, list):
        raise GhError(path, None, "not a list")
    return data


def _count(found: list[Any], full: bool, noun: str) -> str:
    """Return a count with its noun, e.g. ``2 commits`` or ``100 or more commits``.

    Args:
        found: The items found.
        full: Whether the page was full (there may be more).
        noun: The singular noun.

    Returns:
        The count.
    """
    if full:
        return f"{len(found)} or more {noun}s"
    return f"1 {noun}" if len(found) == 1 else f"{len(found)} {noun}s"


def dormant_activity(ctx: Context, cutoff: datetime.date) -> list[str]:
    """Report commits and pull requests by people from a day on.

    Reads the commits of the default branch and the newest pull requests
    (any state), one page each.

    Args:
        ctx: The repository context.
        cutoff: The first day that counts.

    Returns:
        One line for the commits and one for the pull requests, if any.

    Raises:
        GhError: If a request fails (an empty repository's HTTP 409 for
            commits means no commits).
    """
    day = cutoff.isoformat()
    found: list[str] = []
    try:
        commits = _list(ctx, f"repos/{ctx.full_name}/commits?since={day}T00:00:00Z&per_page={PAGE}")
    except GhError as error:
        if error.status != 409:  # 409: the repository is empty
            raise
        commits = []
    human = [
        commit
        for commit in commits
        if not _is_bot(commit.get("author"), commit["commit"]["author"]["name"])
    ]
    if human:
        latest = human[0]
        found.append(
            f"{_count(human, len(commits) >= PAGE, 'commit')} on the default branch since {day} "
            f"(latest {latest['sha'][:7]} on {latest['commit']['committer']['date'][:10]})"
        )
    path = f"repos/{ctx.full_name}/pulls?state=all&sort=created&direction=desc&per_page={PAGE}"
    pulls = _list(ctx, path)
    recent = [pull for pull in pulls if pull["created_at"][:10] >= day]
    human = [pull for pull in recent if not _is_bot(pull.get("user"))]
    if human:
        numbers = [f"#{pull['number']}" for pull in human[:LISTED]]
        if len(human) > LISTED:
            numbers.append("…")
        found.append(
            f"{_count(human, len(recent) >= PAGE, 'pull request')} opened since {day}: "
            + ", ".join(numbers)
        )
    return found
