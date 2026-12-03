"""Tests of the activity reader behind the built-in item ``lifecycle.dormant``."""

from __future__ import annotations

import datetime
from typing import Any

import pytest
from conftest import ORG, FakeRunner, make_ctx

from repo_policy.checks.activity import activity_cutoff, dormant_activity
from repo_policy.gh import Gh, GhError
from repo_policy.spec import RepoEntry

CUTOFF = datetime.date(2026, 6, 2)
COMMITS = f"repos/{ORG}/alpha/commits?since=2026-06-02T00:00:00Z&per_page=100"
PULLS = f"repos/{ORG}/alpha/pulls?state=all&sort=created&direction=desc&per_page=100"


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


def _pull(number: int, created: str, login: str = "alice", kind: str = "User") -> dict[str, Any]:
    """Return a pull request object of the pulls API.

    Args:
        number: The PR number.
        created: When it was opened (ISO timestamp).
        login: Who opened it.
        kind: The account type (``User`` or ``Bot``).

    Returns:
        The pull request object.
    """
    return {"number": number, "created_at": created, "user": {"login": login, "type": kind}}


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
        "2 pull requests opened since 2026-06-02: #7, #6",
    ]


def test_full_pages(gh: Gh, runner: FakeRunner) -> None:
    """A full first page is reported as 100 or more."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    runner.json(COMMITS, [_commit(f"{n:040x}", "2026-11-19T10:00:00Z") for n in range(100)])
    runner.json(PULLS, [_pull(n, "2026-11-19T10:00:00Z") for n in range(200, 100, -1)])
    details = dormant_activity(ctx, CUTOFF)
    assert details[0].startswith("100 or more commits on the default branch since 2026-06-02")
    assert details[1].startswith("100 or more pull requests opened since 2026-06-02: #200, #199")
    assert details[1].endswith("#191, …")


def test_one_each(gh: Gh, runner: FakeRunner) -> None:
    """One commit and one pull request read in the singular."""
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    runner.json(COMMITS, [_commit("a" * 40, "2026-11-19T10:00:00Z")])
    runner.json(PULLS, [_pull(4, "2026-11-19T10:00:00Z")])
    assert dormant_activity(ctx, CUTOFF) == [
        "1 commit on the default branch since 2026-06-02 (latest aaaaaaa on 2026-11-19)",
        "1 pull request opened since 2026-06-02: #4",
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
