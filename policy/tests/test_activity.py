"""Tests of the activity reader behind the built-in item ``lifecycle.dormant``."""

from __future__ import annotations

import datetime
from typing import Any

import pytest
from conftest import ORG, FakeRunner, make_ctx

from repo_policy.checks.activity import MAX_PAGES, PAGE, activity_cutoff, dormant_activity
from repo_policy.checks.base import NotChecked
from repo_policy.gh import Gh, GhError
from repo_policy.spec import RepoEntry

CUTOFF = datetime.date(2026, 6, 2)
COMMITS = f"repos/{ORG}/alpha/commits?since=2026-06-02T00:00:00Z&per_page=100"
PULLS = f"repos/{ORG}/alpha/pulls?state=all&sort=updated&direction=desc&per_page=100"


def _commit(sha: str, date: str, login: str | None = "alice", kind: str = "User") -> dict[str, Any]:
    """Return a commit object of the commits API.

    Args:
        sha: The commit SHA.
        date: The committer date (ISO timestamp).
        login: The linked GitHub account; ``None`` for an unlinked author.
        kind: The account type (``User`` or ``Bot``).

    Returns:
        The commit object.
    """
    name = login or "Someone"
    return {
        "sha": sha,
        "commit": {"author": {"name": name}, "committer": {"date": date}},
        "author": {"login": login, "type": kind} if login else None,
    }


def _pull(
    number: int,
    created: str,
    login: str = "alice",
    kind: str = "User",
    merged: str | None = None,
) -> dict[str, Any]:
    """Return a pull request object of the pulls API.

    Args:
        number: The PR number.
        created: When it was opened (ISO timestamp).
        login: Who opened it.
        kind: The account type (``User`` or ``Bot``).
        merged: When it was merged, if it was; also its last update.

    Returns:
        The pull request object.
    """
    return {
        "number": number,
        "created_at": created,
        "updated_at": merged or created,
        "merged_at": merged,
        "user": {"login": login, "type": kind},
    }


def test_cutoff() -> None:
    """Activity counts from the day after ``since``, else within the last 90 days."""
    today = datetime.date(2026, 12, 1)
    assert activity_cutoff(RepoEntry("a", "dormant", since=datetime.date(2026, 6, 1)), today) == (
        CUTOFF
    )
    assert activity_cutoff(RepoEntry("a", "dormant"), today) == datetime.date(2026, 9, 2)


def test_no_activity(gh: Gh, runner: FakeRunner) -> None:
    """Without commits or pull requests after the cutoff there is no finding."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    runner.json(COMMITS, [])
    runner.json(PULLS, [_pull(3, "2026-06-01T23:59:59Z")])
    assert dormant_activity(ctx, CUTOFF) == []


def test_human_activity_is_reported(gh: Gh, runner: FakeRunner) -> None:
    """Commits and pull requests by people count; bots don't."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    runner.json(
        COMMITS,
        [
            _commit("b" * 40, "2026-11-20T10:00:00Z", login="dependabot[bot]", kind="Bot"),
            _commit("a" * 40, "2026-11-19T10:00:00Z"),
            _commit("c" * 40, "2026-07-01T10:00:00Z", login=None),
            {
                "sha": "d" * 40,
                "commit": {"author": {"name": "renovate[bot]"}, "committer": {"date": "x"}},
                "author": None,
            },
        ],
    )
    runner.json(
        PULLS,
        [
            _pull(9, "2026-11-21T08:00:00Z", login="dependabot[bot]", kind="Bot"),
            _pull(8, "2026-11-02T08:00:00Z", login="github-actions[bot]"),
            _pull(7, "2026-10-02T08:00:00Z"),
            _pull(6, "2026-06-02T00:00:00Z", login="bob"),
            _pull(5, "2026-05-30T08:00:00Z"),
        ],
    )
    assert dormant_activity(ctx, CUTOFF) == [
        "2 commits on the default branch since 2026-06-02 (latest aaaaaaa on 2026-11-19)",
        "2 pull requests opened or merged since 2026-06-02: #7, #6",
    ]


def _human_commits(count: int, start: int = 0) -> list[dict[str, Any]]:
    """Return commits by a person.

    Args:
        count: How many.
        start: The first number (SHAs are unique per number).

    Returns:
        The commit objects.
    """
    return [_commit(f"{n:040x}", "2026-11-19T10:00:00Z") for n in range(start, start + count)]


def _bot_commits(count: int) -> list[dict[str, Any]]:
    """Return commits by Dependabot.

    Args:
        count: How many.

    Returns:
        The commit objects.
    """
    return [
        _commit(f"{n:040x}", "2026-11-19T10:00:00Z", login="dependabot[bot]", kind="Bot")
        for n in range(count)
    ]


def _page(path: str, number: int) -> str:
    """Return the path of a later page.

    Args:
        path: The path of the first page.
        number: The page number.

    Returns:
        The path.
    """
    return path if number == 1 else f"{path}&page={number}"


def test_pages_are_read_up_to_the_cap(gh: Gh, runner: FakeRunner) -> None:
    """Full pages are read on; at the cap, counts read "or more"."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    for number in range(1, MAX_PAGES + 1):
        runner.json(_page(COMMITS, number), _human_commits(PAGE, number * PAGE))
        top = 1000 - number * PAGE
        runner.json(
            _page(PULLS, number),
            [_pull(n, "2026-11-19T10:00:00Z") for n in range(top, top - PAGE, -1)],
        )
    details = dormant_activity(ctx, CUTOFF)
    assert details[0].startswith("500 or more commits on the default branch since 2026-06-02")
    assert details[1].startswith(
        "500 or more pull requests opened or merged since 2026-06-02: #900, #899"
    )
    assert details[1].endswith("#891, …")
    assert len(runner.calls) == 2 * MAX_PAGES


def test_short_page_or_cutoff_ends_reading(gh: Gh, runner: FakeRunner) -> None:
    """A short page ends the commits; a page reaching the cutoff ends the pull requests."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    runner.json(COMMITS, _human_commits(PAGE))
    runner.json(_page(COMMITS, 2), _human_commits(50, PAGE))
    pulls = [_pull(n, "2026-11-19T10:00:00Z") for n in range(200, 101, -1)]
    runner.json(PULLS, [*pulls, _pull(101, "2026-05-01T10:00:00Z")])
    details = dormant_activity(ctx, CUTOFF)
    assert details[0].startswith("150 commits on the default branch")
    assert details[1].startswith("99 pull requests opened or merged since 2026-06-02")
    assert len(runner.calls) == 3


def test_bots_up_to_the_cap_are_not_checked(gh: Gh, runner: FakeRunner) -> None:
    """When bots fill every page read, people's activity may hide behind: not checked."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    for number in range(1, MAX_PAGES + 1):
        runner.json(_page(COMMITS, number), _bot_commits(PAGE))
    runner.json(PULLS, [])
    with pytest.raises(NotChecked, match="the 500 newest commits since 2026-06-02 are all by bots"):
        dormant_activity(ctx, CUTOFF)
    runner.json(COMMITS, [])
    bots = [_pull(n, "2026-11-19T10:00:00Z", login="dependabot[bot]") for n in range(PAGE)]
    for number in range(1, MAX_PAGES + 1):
        runner.json(_page(PULLS, number), bots)
    with pytest.raises(
        NotChecked, match="the 500 most recently updated pull requests since 2026-06-02"
    ):
        dormant_activity(ctx, CUTOFF)


def test_old_pull_requests_merged_later(gh: Gh, runner: FakeRunner) -> None:
    """A person's old pull request merged after the cutoff counts; a bot's doesn't."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    runner.json(COMMITS, [])
    runner.json(
        PULLS,
        [
            _pull(4, "2025-03-01T10:00:00Z", merged="2026-11-20T10:00:00Z"),
            _pull(
                3, "2025-02-01T10:00:00Z", login="dependabot[bot]", merged="2026-11-19T10:00:00Z"
            ),
            _pull(2, "2025-01-01T10:00:00Z", merged="2025-01-02T10:00:00Z"),
        ],
    )
    assert dormant_activity(ctx, CUTOFF) == ["1 pull request opened or merged since 2026-06-02: #4"]


def test_capped_bot_commits_with_human_pull(gh: Gh, runner: FakeRunner) -> None:
    """A person's pull request is reported even when bot commits fill every page."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    for number in range(1, MAX_PAGES + 1):
        runner.json(_page(COMMITS, number), _bot_commits(PAGE))
    runner.json(PULLS, [_pull(4, "2026-11-19T10:00:00Z")])
    assert dormant_activity(ctx, CUTOFF) == ["1 pull request opened or merged since 2026-06-02: #4"]


def test_merge_commits_do_not_count(gh: Gh, runner: FakeRunner) -> None:
    """A person's merge commit of a bot's branch isn't activity of its own."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    merge = _commit("e" * 40, "2026-11-20T10:00:00Z")
    merge["parents"] = [{"sha": "1" * 40}, {"sha": "2" * 40}]
    bot = _commit("f" * 40, "2026-11-19T10:00:00Z", login="dependabot[bot]", kind="Bot")
    bot["parents"] = [{"sha": "1" * 40}]
    runner.json(COMMITS, [merge, bot])
    runner.json(PULLS, [])
    assert dormant_activity(ctx, CUTOFF) == []


def test_one_each(gh: Gh, runner: FakeRunner) -> None:
    """One commit and one pull request read in the singular."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    runner.json(COMMITS, [_commit("a" * 40, "2026-11-19T10:00:00Z")])
    runner.json(PULLS, [_pull(4, "2026-11-19T10:00:00Z")])
    assert dormant_activity(ctx, CUTOFF) == [
        "1 commit on the default branch since 2026-06-02 (latest aaaaaaa on 2026-11-19)",
        "1 pull request opened or merged since 2026-06-02: #4",
    ]


def test_empty_repository(gh: Gh, runner: FakeRunner) -> None:
    """An empty repository (HTTP 409 for commits) has no commits."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    runner.error(COMMITS, "gh: Git Repository is empty. (HTTP 409)")
    runner.json(PULLS, [])
    assert dormant_activity(ctx, CUTOFF) == []


def test_errors_propagate(gh: Gh, runner: FakeRunner) -> None:
    """Other failed requests reach the engine, which reports them as not checked."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    runner.error(COMMITS, "gh: Server Error (HTTP 500)")
    with pytest.raises(GhError):
        dormant_activity(ctx, CUTOFF)
    runner.json(COMMITS, {"message": "odd"})
    with pytest.raises(GhError, match="not a list"):
        dormant_activity(ctx, CUTOFF)
