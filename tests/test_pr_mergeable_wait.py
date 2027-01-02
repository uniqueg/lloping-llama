"""Tests of ``pr-mergeable --wait`` (``lib/pr_mergeable_wait.py``).

A scripted GitHub answers in-process, and a fake clock moves only when the command sleeps, so no
test waits. Each scenario is a list of events, "at second t, change the PR like this", applied to
the recorded answers of ``tests/fixtures/pr_mergeable/`` (see ``test_pr_mergeable.py``). The
end-to-end tests put a ``gh`` stub first on a restricted ``PATH``.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from test_pr_mergeable import (
    ENTRY,
    SHA,
    check_run,
    contexts,
    green,
    line,
    lines,
    pull,
    rule,
    rules,
    signed_open,
    spread,
    thread_node,
    threads_page,
    workflow_run,
)

import pr_mergeable
import pr_mergeable_wait

# When every scenario starts
T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc).timestamp()
MINUTE = 60.0
OLD = "0ddba11000000000000000000000000000000000"
NEW = "feedbee000000000000000000000000000000000"
BOT = "review-bot"

Change = Callable[[dict[str, Any]], object]


def stamp(second: float) -> str:
    """Give a time as GitHub writes it.

    Args:
        second: Seconds since the scenario's start.

    Returns:
        E.g. ``2026-12-20T12:00:00Z``.
    """
    return datetime.fromtimestamp(T0 + second, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check(name: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Find a check run of a fixture by name.

    Args:
        name: The check run's name.

    Returns:
        A function that gives the node (changes go into the fixture).
    """
    return lambda fx: next(n for n in contexts(fx) if n.get("name") == name)


def running(name: str, second: float = 0) -> Change:
    """Make a check run start.

    Args:
        name: The check run's name.
        second: When it starts.

    Returns:
        The change.
    """
    return lambda fx: check(name)(fx).update(
        status="IN_PROGRESS", conclusion=None, startedAt=stamp(second), completedAt=None
    )


def finished(name: str, second: float, conclusion: str = "SUCCESS") -> Change:
    """Make a check run finish.

    Args:
        name: The check run's name.
        second: When it finishes.
        conclusion: Its conclusion.

    Returns:
        The change.
    """
    return lambda fx: check(name)(fx).update(
        status="COMPLETED", conclusion=conclusion, completedAt=stamp(second)
    )


def bot_check(
    second: float, status: str = "COMPLETED", conclusion: str | None = "SUCCESS"
) -> Change:
    """Add a check run of the review bot's app to the head commit.

    Args:
        second: When it starts (a completed one takes 10 seconds).
        status: Its status.
        conclusion: Its conclusion.

    Returns:
        The change.
    """
    node = {
        "__typename": "CheckRun",
        "name": "Bot review",
        "status": status,
        "conclusion": conclusion,
        "startedAt": stamp(second),
        "completedAt": stamp(second + 10) if conclusion else None,
        "isRequired": False,
        "checkSuite": {"app": {"databaseId": 7, "slug": BOT}},
    }
    return lambda fx: contexts(fx).append(node)


def review_node(
    login: str | None = BOT,
    sha: str = SHA,
    *,
    reply: bool = False,
    kind: str = "Bot",
    body: str = "",
) -> dict[str, Any]:
    """Build a review.

    Args:
        login: Its author, or None for a deleted account.
        sha: The commit it is about.
        reply: Whether it only holds a reply in a review thread.
        kind: The author's type.
        body: Its text.

    Returns:
        The node.
    """
    comment = {"replyTo": {"id": "x"} if reply else None}
    return {
        "author": None if login is None else {"__typename": kind, "login": login},
        "state": "COMMENTED",
        "commit": {"oid": sha},
        "bodyText": body,
        "comments": {"nodes": [comment] if reply else []},
    }


def reviewed(sha: str = SHA, *, reply: bool = False, login: str | None = BOT) -> Change:
    """Post a review.

    Args:
        sha: The commit it is about.
        reply: Whether it only holds a reply in a review thread.
        login: Its author.

    Returns:
        The change.
    """
    return lambda fx: pull(fx)["reviews"]["nodes"].append(review_node(login, sha, reply=reply))


def pr(**fields: Any) -> Change:  # noqa: ANN401 (any GraphQL field)
    """Change fields of the PR.

    Args:
        fields: The fields.

    Returns:
        The change.
    """
    return lambda fx: pull(fx).update(fields)


def ready(second: float) -> Change:
    """Mark the PR ready for review.

    Args:
        second: When.

    Returns:
        The change.
    """
    nodes = [{"createdAt": stamp(second)}]
    return pr(isDraft=False, mergeStateStatus="CLEAN", timelineItems={"nodes": nodes})


def requested(login: str, kind: str = "Bot") -> Change:
    """Request a review.

    Args:
        login: The reviewer.
        kind: The reviewer's type.

    Returns:
        The change.
    """
    reviewer = {"__typename": kind, "login": login}
    return pr(reviewRequests={"nodes": [{"requestedReviewer": reviewer}]})


def base_pr() -> dict[str, Any]:
    """Give an open PR, pushed an hour ago: checks green, nothing blocks, no reviews.

    Returns:
        The fixture.
    """
    fx = green()
    pull(fx).update(
        createdAt=stamp(-7200),
        author={"__typename": "User"},
        reviews={"nodes": []},
        reviewRequests={"nodes": []},
        timelineItems={"nodes": []},
    )
    for node in contexts(fx):
        times = {"startedAt": stamp(-3600), "completedAt": stamp(-3500)}
        node.update(times if node["__typename"] == "CheckRun" else {"createdAt": stamp(-3500)})
    return fx


def merged(logins: list[str], *, kind: str = "User", reply: bool = False) -> dict[str, Any]:
    """Build a merged PR of the repository's history.

    Args:
        logins: The bots that reviewed it.
        kind: Its author's type.
        reply: Whether the bots only replied in threads.

    Returns:
        The node.
    """
    nodes = [review_node(login, reply=reply) for login in logins]
    return {"author": {"__typename": kind}, "reviews": {"nodes": nodes}}


class World:
    """A scripted GitHub with a clock: the caller and the clock of one run."""

    def __init__(
        self,
        fx: dict[str, Any],
        events: list[tuple[float, Change]] | None = None,
        history: list[dict[str, Any]] | None = None,
        failures: dict[str, list[tuple[float, float, str]]] | None = None,
        hooks: dict[tuple[str, int], Change] | None = None,
    ) -> None:
        """Set the scene.

        Args:
            fx: The fixture at the start.
            events: Changes with the second at which they happen.
            history: The repository's merged PRs, newest first.
            failures: By call label: from second, to second, gh's message.
            hooks: Changes right before the n-th call with a label.
        """
        self.fx = fx
        self.events = sorted(events or [], key=lambda e: e[0])
        self.history = history or []
        self.failures = failures or {}
        self.hooks = hooks or {}
        self.now = 0.0
        self.sleeps: list[float] = []
        self.calls: list[tuple[str, list[str]]] = []

    def time(self) -> float:
        """Give the current time.

        Returns:
            Seconds since the epoch.
        """
        return T0 + self.now

    def sleep(self, seconds: float) -> None:
        """Move the clock.

        Args:
            seconds: How far.
        """
        assert seconds > 0, "a busy loop"
        assert len(self.sleeps) < 500, "an endless loop"
        self.sleeps.append(seconds)
        self.now += seconds

    def __call__(self, label: str, args: list[str]) -> Any:  # noqa: ANN401 (parsed JSON)
        """Answer one gh call as GitHub would at this time.

        Args:
            label: The call's name.
            args: The gh arguments.

        Returns:
            The answer.
        """
        self.calls.append((label, args))
        for start, end, message in self.failures.get(label, []):
            if start <= self.now < end:
                raise pr_mergeable.Failed(f"gh failed: {message}")
        while self.events and self.events[0][0] <= self.now:
            self.events.pop(0)[1](self.fx)
        self.hooks.get((label, self.count(label)), lambda fx: None)(self.fx)
        if label == "history":
            return {"data": {"repository": {"pullRequests": {"nodes": self.history}}}}
        return copy.deepcopy(self.fx["answers"][label][0])

    def count(self, label: str) -> int:
        """Count the calls with a label.

        Args:
            label: The label.

        Returns:
            The count.
        """
        return sum(1 for name, _ in self.calls if name == label)


@pytest.fixture
def go(monkeypatch: pytest.MonkeyPatch) -> Callable[..., tuple[int, list[str], list[str]]]:
    """Give a function that runs the command against a `World`.

    Args:
        monkeypatch: pytest's monkeypatch.

    Returns:
        The function: world, minutes and further options; it returns the exit status, the
        output lines and the error lines.
    """

    def run(world: World, minutes: int = 15, *more: str) -> tuple[int, list[str], list[str]]:
        monkeypatch.setattr(pr_mergeable_wait, "now", world.time)
        monkeypatch.setattr(pr_mergeable_wait, "sleep", world.sleep)
        out: list[str] = []
        err: list[str] = []
        argv = [world.fx["repo"], str(world.fx["number"]), "--wait", str(minutes), *more]
        status = pr_mergeable.main(argv, out=out.append, err=err.append, call=world)
        return status, out, err

    return run


Go = Callable[..., tuple[int, list[str], list[str]]]


# CI


def test_nothing_to_wait_for(go: Go) -> None:
    """Checks long green, no reviewer: the report comes at once, without sleeping."""
    world = World(base_pr(), history=[merged([])] * 3)
    status, out, err = go(world)
    assert status == 0
    assert not err
    assert not world.sleeps
    assert line(out, "autoreview") == (
        "note autoreview none expected: no bot reviewed at least half of the last 3 merged PRs "
        "by people"
    )
    assert line(out, "wait") == "note wait nothing is running any more (waited 0 min)"
    assert out[-1].endswith(
        "nothing blocks the merge (merge only this commit: --match-head-commit)"
    )
    assert len(world.calls) == 8


def test_pending_then_green(go: Go) -> None:
    """A required check runs, then passes: exit 0 once it is quiet, one call per poll."""
    fx = base_pr()
    running("CI passed", -30)(fx)
    world = World(fx, [(200, finished("CI passed", 200))])
    status, out, err = go(world)
    assert status == 0
    assert line(out, "checks") == "ok checks CI passed: success (required)"
    assert 260 <= world.now <= 300
    assert err == ["pr-mergeable: waiting up to 15 min for checks: CI passed"]
    polls = len(world.sleeps)
    # The first and the last full read (7 calls each), the history, and the polls between
    assert len(world.calls) <= 7 + 1 + polls + 7
    assert world.count("rules") == 2


def test_many_checks(go: Go) -> None:
    """A check on the second page is awaited; each poll then takes two calls."""
    fx = base_pr()
    late = {**check_run("late"), "startedAt": stamp(-30)}
    spread(fx, [check_run(f"test {n}") for n in range(138)] + [late])
    late.update(status="IN_PROGRESS", conclusion=None)
    done = {"status": "COMPLETED", "conclusion": "SUCCESS", "completedAt": stamp(200)}
    world = World(fx, [(200, lambda _: late.update(done))])
    status, _, err = go(world)
    assert status == 0
    assert err == ["pr-mergeable: waiting up to 15 min for checks: late"]
    assert world.count("contexts") == world.count("pull")
    assert world.count("runs") == 0


def test_later_page_fails_for_a_while(go: Go) -> None:
    """A later page that can't be read is tried again; an old failure doesn't end the wait."""
    fx = base_pr()
    gate = check("CI passed")(fx)
    newer = dict(gate, startedAt=stamp(-300))
    gate["conclusion"] = "FAILURE"
    spread(fx, [check_run(f"test {n}") for n in range(138)] + [newer])
    world = World(fx, failures={"contexts": [(0, 100, "HTTP 502")]})
    status, _, err = go(world)
    assert status == 0
    assert world.now == 120
    assert err == ["pr-mergeable: waiting up to 15 min for the checks that could not be read"]


def test_later_page_stays_unreadable(go: Go) -> None:
    """A later page that never comes: time up, not ok."""
    fx = base_pr()
    spread(fx, [check_run(f"test {n}") for n in range(138)])
    world = World(fx, failures={"contexts": [(0, 10000, "HTTP 502")]})
    status, out, _ = go(world, 5)
    assert status == 4
    assert "UNKNOWN checks not all were read" in lines(out, "checks")[-1]


def test_queued_run_awaited(go: Go) -> None:
    """A queued duplicate run is awaited until it is done, then nothing blocks."""
    fx = base_pr()
    pull(fx)["mergeStateStatus"] = "BLOCKED"
    fx["answers"]["runs"] = [[{"workflow_runs": [workflow_run(2, "queued")]}]]

    def end(fx: dict[str, Any]) -> None:
        fx["answers"]["runs"][0][0]["workflow_runs"][0]["status"] = "completed"
        pull(fx)["mergeStateStatus"] = "CLEAN"

    world = World(fx, [(100, end)])
    status, _, err = go(world)
    assert status == 0
    assert world.now == 120
    assert err == ["pr-mergeable: waiting up to 15 min for workflow runs: CI (run 2): queued"]


def test_run_waiting_for_a_person(go: Go) -> None:
    """A run that waits for an approval is named, not awaited."""
    fx = base_pr()
    pull(fx)["mergeStateStatus"] = "BLOCKED"
    fx["answers"]["runs"] = [[{"workflow_runs": [workflow_run(2, "waiting")]}]]
    world = World(fx)
    status, out, _ = go(world)
    assert status == 1
    assert not world.sleeps
    assert line(out, "runs") == "BLOCKS runs CI (run 2): waiting, no running check listed"


def test_run_needs_approval(go: Go) -> None:
    """Only a run that needs an approval is left: the missing required check isn't awaited."""
    fx = base_pr()
    contexts(fx).remove(check("CI passed")(fx))
    needs = workflow_run(2, "completed", "action_required")
    fx["answers"]["runs"] = [[{"workflow_runs": [needs]}]]
    world = World(fx)
    status, out, _ = go(world)
    assert status == 1
    assert not world.sleeps
    # Another run that is queued may still report it
    fx["answers"]["runs"][0][0]["workflow_runs"].append(workflow_run(3, "queued"))
    status, out, _ = go(World(fx), 5)
    assert status == 4
    assert out[-1].endswith(
        "still waiting for checks: CI passed; workflow runs: CI (run 3): queued"
    )


def test_runs_fail_for_a_while(go: Go) -> None:
    """Workflow runs that can't be read for now are tried again."""
    fx = base_pr()
    pull(fx)["mergeStateStatus"] = "BLOCKED"
    world = World(fx, failures={"runs": [(0, 50, "HTTP 502")]})
    status, out, err = go(world)
    assert status == 1
    assert world.now == 60
    assert not lines(out, "runs")
    assert err == [
        "pr-mergeable: waiting up to 15 min for the workflow runs, which could not be read"
    ]


def test_runs_refused_asked_once(go: Go) -> None:
    """A login that may not read runs isn't asked again at every poll."""
    fx = base_pr()
    contexts(fx).remove(check("CI passed")(fx))
    failures = {"runs": [(0.0, 10000.0, "Resource not accessible (HTTP 403)")]}
    world = World(fx, failures=failures)
    status, out, _ = go(world, 5)
    assert status == 4
    assert line(out, "runs").startswith("note runs this login may not read workflow runs")
    assert world.count("runs") == 2  # The first and the last full report


def test_required_failure_stops_early(go: Go) -> None:
    """A failed required check ends the wait although other checks still run."""
    fx = base_pr()
    running("CI passed", -30)(fx)
    running("Lint", -30)(fx)
    world = World(fx, [(100, finished("CI passed", 100, "FAILURE"))])
    status, out, _ = go(world)
    assert status == 1
    assert world.now == 120
    assert line(out, "wait") == (
        "note wait stopped early, waiting can't change this: required check CI passed failed "
        "(waited 2 min)"
    )
    assert "BLOCKS checks Lint: pending (not required; merge only on green CI)" in lines(
        out, "checks"
    )


def test_optional_failure_waits_for_other_checks(go: Go) -> None:
    """A failed optional check: the others finish first, but reviews aren't awaited."""
    fx = base_pr()
    finished("Lint", -5, "FAILURE")(fx)
    running("CI passed", -30)(fx)
    world = World(fx, [(100, finished("CI passed", 100))], history=[merged([BOT])] * 4)
    status, out, _ = go(world)
    assert status == 1
    assert 160 <= world.now <= 180
    assert "UNKNOWN autoreview review-bot: expected" in line(out, "autoreview")


def test_cancelled_required_check_is_not_final_at_once(go: Go) -> None:
    """A cancelled run may be replaced by a new one: no early stop."""
    fx = base_pr()
    finished("CI passed", -5, "CANCELLED")(fx)
    pull(fx)["createdAt"] = stamp(-7200)
    world = World(fx, [(20, running("CI passed", 20)), (120, finished("CI passed", 120))])
    assert go(world)[0] == 0
    fx = base_pr()
    finished("CI passed", -5, "CANCELLED")(fx)
    world = World(fx)
    assert go(world)[0] == 1
    assert world.now == 60


def test_checks_that_appear_late(go: Go) -> None:
    """Right after a push no check is registered: missing required ones are awaited."""
    fx = base_pr()
    rollup = pull(fx)["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
    pull(fx)["commits"]["nodes"][0]["commit"]["statusCheckRollup"] = None

    def appear(fx: dict[str, Any]) -> None:
        pull(fx)["commits"]["nodes"][0]["commit"]["statusCheckRollup"] = rollup
        for node in contexts(fx):
            node["startedAt"] = stamp(40)
        running("CI passed", 40)(fx)

    world = World(fx, [(40, appear), (150, finished("CI passed", 150))])
    status, _, err = go(world)
    assert status == 0
    assert world.now >= 210
    assert err[0].endswith("for checks: CI passed")


def test_late_checks_without_required_ones(go: Go) -> None:
    """No required checks and none registered: wait a moment before calling it quiet."""
    fx = base_pr()
    rules(fx).remove(next(r for r in rules(fx) if r["type"] == "required_status_checks"))
    nodes = contexts(fx)
    lint = check("Lint")(fx)
    lint["isRequired"] = False
    nodes.clear()

    def appear(fx: dict[str, Any]) -> None:
        contexts(fx).append(lint)
        running("Lint", 25)(fx)

    world = World(fx, [(25, appear), (100, finished("Lint", 100, "FAILURE"))])
    status, out, _ = go(world)
    assert status == 1
    assert "BLOCKS checks Lint: failure (not required; merge only on green CI)" in lines(
        out, "checks"
    )
    # No check ever appears: done after the quiet time
    fx = base_pr()
    rules(fx).remove(next(r for r in rules(fx) if r["type"] == "required_status_checks"))
    contexts(fx).clear()
    world = World(fx)
    status, _, err = go(world)
    assert status == 0
    assert world.now == 60
    assert err == ["pr-mergeable: waiting up to 15 min for checks that may still start"]


def test_check_restarts_during_the_last_read(go: Go) -> None:
    """The final full read shows a check running again: the wait goes on."""
    fx = base_pr()
    finished("CI passed", -10)(fx)
    # Reads of the PR: at the start, polls at 30 and 60 s, then the final one at 60 s
    hooks = {("pull", 4): running("CI passed", 60)}
    world = World(fx, [(90, finished("CI passed", 90))], hooks=hooks)
    status, _, _ = go(world)
    assert status == 0
    assert world.now == 150
    assert world.count("rules") == 3


# Early stops


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (pr(mergeable="CONFLICTING", mergeStateStatus="DIRTY"), "conflicts"),
        (pr(mergeStateStatus="BEHIND"), "behind"),
    ],
)
def test_needs_a_new_commit(go: Go, change: Change, reason: str) -> None:
    """Conflicts and a branch behind its base need a new commit: stop at once."""
    fx = base_pr()
    running("CI passed", -30)(fx)
    world = World(fx, [(45, change)])
    status, out, _ = go(world)
    assert status == 1
    assert world.now == 60
    assert f"waiting can't change this: {reason} (waited 1 min)" in line(out, "wait")


def test_behind_on_a_draft_waits_for_ci(go: Go) -> None:
    """A draft that is behind: its CI result is still wanted."""
    fx = base_pr()
    pull(fx).update(isDraft=True, mergeStateStatus="DRAFT")
    fx["answers"]["compare"][0]["behind_by"] = 2
    running("CI passed", -30)(fx)
    world = World(fx, [(100, finished("CI passed", 100))])
    status, out, _ = go(world)
    assert status == 1
    assert world.now >= 160
    assert line(out, "checks") == "ok checks CI passed: success (required)"
    assert line(out, "autoreview") == (
        "note autoreview none expected on a draft (they start when it is marked ready)"
    )
    assert world.count("history") == 0


def test_unsigned_commits_stop(go: Go) -> None:
    """Unsigned commits under a rule that requires signatures: stop at once."""
    fx = signed_open()
    pull(fx).update({k: v for k, v in pull(base_pr()).items() if k not in pull(fx)})
    fx["answers"]["commits"][0][0][0]["commit"]["verification"]["verified"] = False
    world = World(fx)
    status, out, _ = go(world)
    assert status == 1
    assert not world.sleeps
    assert "waiting can't change this: signatures" in line(out, "wait")


@pytest.mark.parametrize("state", ["CLOSED", "MERGED"])
def test_closed_during_the_wait(go: Go, state: str) -> None:
    """The PR is merged or closed while it waits."""
    fx = base_pr()
    running("CI passed", -30)(fx)
    world = World(fx, [(20, pr(state=state))])
    status, out, _ = go(world)
    assert status == 1
    assert world.now == 30
    assert out[0] == f"BLOCKS  state      {state.lower()}: nothing to merge"
    assert out[-1] == "uniqueg/lloping-llama#174: 1 blocking (state)"


def test_closed_from_the_start(go: Go) -> None:
    """A closed PR: one call, no history."""
    fx = base_pr()
    pull(fx)["state"] = "CLOSED"
    world = World(fx)
    assert go(world)[0] == 1
    assert [label for label, _ in world.calls] == ["pull"]


def test_head_changes(go: Go) -> None:
    """A push during the wait ends it: the new commits need a look before a merge."""
    fx = base_pr()
    running("CI passed", -30)(fx)
    world = World(fx, [(40, pr(headRefOid=NEW))])
    status, out, _ = go(world)
    assert status == 1
    assert world.now == 60
    assert out == [
        f"BLOCKS  head       changed from {SHA} to {NEW} during the wait: check the new commits, "
        "then run again",
        f"uniqueg/lloping-llama#174 at {NEW}: 1 blocking (head)",
    ]


# Automated reviews


def test_late_review(go: Go) -> None:
    """CI is long green, the reviewer posts after 7 minutes, with an open thread."""
    fx = base_pr()
    ready(-5)(fx)

    def post(fx: dict[str, Any]) -> None:
        reviewed()(fx)
        fx["answers"]["threads"] = [threads_page([thread_node(BOT)])]

    world = World(fx, [(420, post)], history=[merged([BOT])] * 9 + [merged([])])
    status, out, err = go(world)
    assert status == 1
    assert world.now == 420
    assert line(out, "autoreview") == "ok autoreview review-bot: reviewed this commit"
    assert "1 unresolved, by review-bot (1)" in line(out, "threads")
    assert err[0] == "pr-mergeable: waiting up to 15 min for reviews: review-bot"
    assert len(err) == 2


def test_expected_review_never_starts(go: Go) -> None:
    """Time up without the expected review: exit 4, and the report says what is missing."""
    fx = base_pr()
    world = World(fx, history=[merged([BOT])] * 5 + [merged([])] * 5)
    status, out, _ = go(world)
    assert status == 4
    assert world.now == 15 * MINUTE
    assert line(out, "autoreview") == (
        "UNKNOWN autoreview review-bot: expected (reviewed 5 of the last 10 merged PRs by "
        "people), not started"
    )
    assert line(out, "wait") == "note wait time up after 15 min"
    assert out[-1] == (
        f"uniqueg/lloping-llama#174 at {SHA}: time up, still waiting for reviews: review-bot"
    )


def test_time_up_during_ci(go: Go) -> None:
    """Time up while checks run: exit 4; many running checks are counted, not listed."""
    fx = base_pr()
    for name in ("CI passed", "Lint", "Plugin", "Docs", "Plugin version"):
        running(name, -30)(fx)
    world = World(fx)
    status, out, _ = go(world, 1)
    assert status == 4
    assert world.now == 60
    waiting = out[-1].split("still waiting for ")[1]
    assert waiting.startswith("checks: CI passed, ")
    assert waiting.endswith(" and 2 more")


def test_who_is_expected(go: Go) -> None:
    """Only bots that reviewed at least half of the last merged PRs by the same kind of author."""
    history = [
        merged([BOT, "rare-bot"]),
        merged(["dep-bot"], kind="Bot"),
        merged([BOT, "reply-bot"]),
        merged([BOT]),
        merged(["reply-bot"], reply=True),
        merged([]),
    ]
    history[0]["reviews"]["nodes"] += [
        review_node("alice", kind="User"),
        review_node(None),
    ]
    world = World(base_pr(), history=history)
    status, out, _ = go(world, 1)
    assert status == 4
    assert lines(out, "autoreview") == [
        "UNKNOWN autoreview review-bot: expected (reviewed 3 of the last 5 merged PRs by people), "
        "not started"
    ]
    # A bot's PR learns from bots' PRs
    fx = base_pr()
    pull(fx)["author"] = {"__typename": "Bot"}
    _, out, _ = go(World(fx, history=history), 1)
    assert "dep-bot: expected (reviewed 1 of the last 1 merged PR by bots)" in out[-3]


def test_no_history(go: Go) -> None:
    """No merged PR to learn from: say that nothing is known, don't say "reviewed"."""
    status, out, _ = go(World(base_pr()))
    assert status == 0
    assert line(out, "autoreview") == (
        "note autoreview none known: no merged PRs by people to learn from (name them with "
        "--reviewers)"
    )


def test_requested_reviewers(go: Go) -> None:
    """A requested bot is awaited, even on a draft; a requested person isn't."""
    fx = base_pr()
    pull(fx).update(isDraft=True, mergeStateStatus="DRAFT")
    requested("helper-bot")(fx)

    def post(fx: dict[str, Any]) -> None:
        pull(fx)["reviewRequests"] = {"nodes": []}
        reviewed(login="helper-bot")(fx)

    world = World(fx, [(100, post)])
    status, out, _ = go(world)
    assert status == 1
    assert world.now == 120
    assert line(out, "autoreview") == "ok autoreview helper-bot: reviewed this commit"
    fx = base_pr()
    requested("alice", "User")(fx)
    world = World(fx)
    assert go(world)[0] == 0
    fx = base_pr()
    requested("helper-bot")(fx)
    status, out, _ = go(World(fx), 1)
    assert status == 4
    assert line(out, "autoreview").endswith("helper-bot: expected (requested), not posted yet")


def test_named_reviewers(go: Go) -> None:
    """--reviewers replaces the history: named logins, or none."""
    history = [merged([BOT])] * 3
    world = World(base_pr(), history=history)
    status, out, _ = go(world, 15, "--reviewers", "none")
    assert status == 0
    assert not world.sleeps
    assert line(out, "autoreview") == "note autoreview not awaited (--reviewers none)"
    assert world.count("history") == 0
    world = World(base_pr(), history=history)
    status, out, _ = go(world, 2, "--reviewers", "other-bot[bot], third-bot")
    assert status == 4
    assert [text.split()[2] for text in lines(out, "autoreview")] == ["other-bot:", "third-bot:"]
    assert "other-bot: expected (--reviewers), not started" in out[-4]


def test_none_ignores_requests_but_reports_reviews(go: Go) -> None:
    """--reviewers none: a requested bot isn't awaited, a posted review is still reported."""
    fx = base_pr()
    requested("helper-bot")(fx)
    reviewed()(fx)
    world = World(fx)
    status, out, _ = go(world, 15, "--reviewers", "none")
    assert status == 0
    assert lines(out, "autoreview") == [
        "ok autoreview review-bot: reviewed this commit",
        "note autoreview not awaited (--reviewers none)",
    ]


def test_named_reviewers_replace_requests(go: Go) -> None:
    """--reviewers with a list: a requested bot that isn't named isn't awaited."""
    fx = base_pr()
    requested("helper-bot")(fx)
    reviewed()(fx)
    world = World(fx)
    status, out, _ = go(world, 15, "--reviewers", BOT)
    assert status == 0
    assert not world.sleeps
    assert lines(out, "autoreview") == ["ok autoreview review-bot: reviewed this commit"]


def test_marked_ready_during_the_wait(go: Go) -> None:
    """A draft becomes ready: from then on the usual reviewers are expected."""
    fx = base_pr()
    pull(fx).update(isDraft=True, mergeStateStatus="DRAFT")
    running("CI passed", -30)(fx)
    events: list[tuple[float, Change]] = [
        (100, ready(100)),
        (120, finished("CI passed", 120)),
        (400, reviewed()),
    ]
    # The history can't be read at first: that must not count as "none expected"
    failures = {"history": [(0.0, 130.0, "gh: Bad Gateway (HTTP 502)")]}
    world = World(fx, events, history=[merged([BOT])] * 10, failures=failures)
    status, out, _ = go(world)
    assert status == 0
    assert world.now >= 400
    assert lines(out, "autoreview") == ["ok autoreview review-bot: reviewed this commit"]
    # One failed call and one that worked
    assert world.count("history") == 2


@pytest.mark.parametrize(
    "body",
    [
        "Copilot was unable to review this pull request because the user has no quota. More.",
        "Sorry @alice, you have reached your weekly rate limit of 500000 diff characters.",
        "Copilot wasn't able to review any files in this pull request.",
        "Copilot wasn\u2019t able to review any files in this pull request.",
        "Sorry @alice, your pull request is larger than the review limit of 150000 characters.",
    ],
)
def test_refused_review(go: Go, body: str) -> None:
    """A bot that posts "can't review" as a review hasn't reviewed: it blocks, without waiting."""
    fx = base_pr()
    pull(fx)["reviews"]["nodes"].append(review_node(body=body))
    world = World(copy.deepcopy(fx), history=[merged([BOT])])
    status, out, _ = go(world)
    assert status == 1
    assert not world.sleeps
    text = line(out, "autoreview")
    assert text.startswith('BLOCKS autoreview review-bot: did not review this commit: "')
    assert body[:40] in text
    # Not expected: only a note
    status, out, _ = go(World(copy.deepcopy(fx)), 15, "--reviewers", "none")
    assert status == 0
    assert line(out, "autoreview").startswith("note autoreview review-bot: did not review")
    # A real review afterwards counts
    reviewed()(fx)
    status, out, _ = go(World(fx, history=[merged([BOT])]))
    assert status == 0
    assert line(out, "autoreview") == "ok autoreview review-bot: reviewed this commit"


def test_refusal_on_an_older_commit(go: Go) -> None:
    """A refusal on an older commit is no review of it, and says nothing about the head."""
    fx = base_pr()
    refusal = "You have reached your weekly rate limit."
    pull(fx)["reviews"]["nodes"] += [review_node(sha=OLD, body=refusal), review_node("other-bot")]
    status, out, _ = go(World(copy.deepcopy(fx), history=[merged([BOT])]), 1)
    assert status == 4
    assert lines(out, "autoreview") == [
        "ok autoreview other-bot: reviewed this commit",
        "UNKNOWN autoreview review-bot: expected (reviewed 1 of the last 1 merged PR by people), "
        "not started",
    ]
    _, out, _ = go(World(fx), 1)
    assert lines(out, "autoreview")[1] == ("note autoreview review-bot: did not review this commit")


def test_review_after_its_check(go: Go) -> None:
    """On a later commit, the review may come a minute after the bot's check turned green."""
    fx = base_pr()
    reviewed(OLD)(fx)
    bot_check(-20)(fx)
    world = World(fx, [(80, reviewed())], history=[merged([BOT])])
    status, out, _ = go(world)
    assert status == 0
    assert world.now == 90
    assert line(out, "autoreview") == "ok autoreview review-bot: reviewed this commit"


def test_occasional_reviewers_are_named(go: Go) -> None:
    """A bot below the threshold isn't awaited, but the note names it."""
    world = World(base_pr(), history=[merged([BOT])] * 4 + [merged([])] * 6)
    status, out, _ = go(world)
    assert status == 0
    assert line(out, "autoreview") == (
        "note autoreview none expected: no bot reviewed at least half of the last 10 merged PRs "
        "by people (review-bot: 4)"
    )


def test_reply_is_no_review(go: Go) -> None:
    """A bot's reply in a thread creates a review on GitHub, which doesn't count."""
    fx = base_pr()
    reviewed(reply=True)(fx)
    status, out, _ = go(World(fx, history=[merged([BOT])]), 1)
    assert status == 4
    assert "not started" in line(out, "autoreview")


def test_second_commit_with_review_check(go: Go) -> None:
    """The bot reviewed an older commit; its check on the head decides."""
    fx = base_pr()
    reviewed(OLD)(fx)
    bot_check(-20, "IN_PROGRESS", None)(fx)

    def done(fx: dict[str, Any]) -> None:
        contexts(fx).pop()
        bot_check(100)(fx)

    world = World(fx, [(110, done)], history=[merged([BOT])])
    status, out, err = go(world)
    assert status == 0
    assert world.now == 240
    assert line(out, "autoreview") == (
        "ok autoreview review-bot: reviewed 0ddba11, an older commit; its check on this one: "
        "success"
    )
    assert err[0].endswith("for checks: Bot review; reviews: review-bot")


def test_first_review_after_its_check(go: Go) -> None:
    """The bot's check finished, but it never posted a review: still awaited."""
    fx = base_pr()
    bot_check(-300)(fx)
    status, out, _ = go(World(fx, history=[merged([BOT])]), 1)
    assert status == 4
    assert line(out, "autoreview").endswith(", no review posted yet (its check: success)")


def test_review_check_skipped(go: Go) -> None:
    """A skipped review check ends the wait for the bot, unless it is from before "ready"."""
    fx = base_pr()
    ready(-300)(fx)
    bot_check(-290, conclusion="SKIPPED")(fx)
    status, out, _ = go(World(fx, history=[merged([BOT])]))
    assert status == 0
    assert line(out, "autoreview") == "note autoreview review-bot: skipped this commit"
    fx = base_pr()
    bot_check(-3000, conclusion="SKIPPED")(fx)
    ready(-300)(fx)
    status, out, _ = go(World(fx, history=[merged([BOT])]), 1)
    assert status == 4
    assert "not started" in line(out, "autoreview")


def test_second_commit_without_review_check(go: Go) -> None:
    """A bot without a check gets 5 minutes to review a new commit; then the report says so."""
    fx = base_pr()
    reviewed(OLD)(fx)
    for node in contexts(fx):
        times = {"startedAt": stamp(-120), "completedAt": stamp(-100)}
        node.update(times if node["__typename"] == "CheckRun" else {"createdAt": stamp(-100)})
    world = World(fx, history=[merged([BOT])])
    status, out, _ = go(world)
    assert status == 0
    assert world.now == 180
    assert line(out, "autoreview") == (
        "note autoreview review-bot: reviewed 0ddba11, an older commit, not this one"
    )
    world = World(copy.deepcopy(fx), history=[merged([BOT])])
    status, out, _ = go(world, 1)
    assert status == 4
    assert "reviewed 0ddba11, an older commit; may still review this one" in line(out, "autoreview")
    # GitHub no longer knows the reviewed commit (force-push)
    pull(fx)["reviews"]["nodes"][0]["commit"] = None
    _, out, _ = go(World(fx))
    assert line(out, "autoreview") == (
        "note autoreview review-bot: reviewed unknown, an older commit, not this one"
    )


def test_mergeability_not_computed(go: Go) -> None:
    """GitHub is still computing: wait for it."""
    fx = base_pr()
    pull(fx).update(mergeable="UNKNOWN", mergeStateStatus="UNKNOWN")
    world = World(fx, [(20, pr(mergeable="MERGEABLE", mergeStateStatus="CLEAN"))])
    status, _, err = go(world)
    assert status == 0
    assert world.now == 30
    assert err == ["pr-mergeable: waiting up to 15 min for GitHub's merge state"]


def test_people_are_not_awaited(go: Go) -> None:
    """A missing approval by a person doesn't keep the wait going."""
    fx = base_pr()
    rule(fx, "pull_request")["required_approving_review_count"] = 1
    pull(fx).update(reviewDecision="REVIEW_REQUIRED", mergeStateStatus="BLOCKED")
    world = World(fx)
    assert go(world)[0] == 1
    assert not world.sleeps


# Failures during the wait


@pytest.mark.parametrize(
    "message",
    [
        "gh: Bad Gateway (HTTP 502)",
        "gh: API rate limit exceeded for user ID 1. (HTTP 403)",
        "error connecting to api.github.com",
        "timed out after 60 s",
    ],
)
def test_transient_failures(go: Go, message: str) -> None:
    """Outages and rate limits are ridden out, with growing pauses."""
    fx = base_pr()
    running("CI passed", -30)(fx)
    world = World(fx, [(100, finished("CI passed", 100))], failures={"pull": [(30, 400, message)]})
    status, _, err = go(world)
    assert status == 0
    assert world.sleeps[:4] == [30, 60, 120, 240]
    assert err[1] == f"pr-mergeable: gh failed: {message}; trying again"


def test_failure_during_the_last_read(go: Go) -> None:
    """The final full read fails once: it is repeated after a pause, not in a busy loop."""
    fx = base_pr()
    finished("CI passed", -30)(fx)
    world = World(fx, failures={"rules": [(30, 60, "gh: Server Error (HTTP 500)")]})
    assert go(world)[0] == 0
    assert world.now == 90


def test_failing_until_time_is_up(go: Go) -> None:
    """Still failing when the time is up: exit 3."""
    fx = base_pr()
    running("CI passed", -30)(fx)
    world = World(fx, failures={"pull": [(30, 9999, "gh: Bad Gateway (HTTP 502)")]})
    status, out, err = go(world, 5)
    assert status == 3
    assert world.now == 300
    assert not out
    assert err[-1] == (
        "pr-mergeable: time up after 5 min without an answer; gh failed: gh: Bad Gateway (HTTP 502)"
    )


@pytest.mark.parametrize("start", [0, 30])
def test_lasting_failure(go: Go, start: int) -> None:
    """Failures that waiting can't cure end the command: exit 3."""
    fx = base_pr()
    running("CI passed", -30)(fx)
    world = World(fx, failures={"pull": [(start, 9999, "gh: Bad credentials (HTTP 401)")]})
    status, _, err = go(world)
    assert status == 3
    assert world.now == start
    assert err[-1] == "pr-mergeable: gh failed: gh: Bad credentials (HTTP 401)"


def test_first_read_must_succeed(go: Go) -> None:
    """The first read fails, e.g. in a sandbox without network: exit 3 at once."""
    world = World(base_pr(), failures={"pull": [(0, 9, "error connecting to api.github.com")]})
    assert go(world)[0] == 3
    assert not world.sleeps


def test_unexpected_answer(go: Go) -> None:
    """A PR object without the expected fields: exit 3."""
    fx = base_pr()
    del pull(fx)["reviews"]
    status, _, err = go(World(fx))
    assert status == 3
    assert err == ["pr-mergeable: unexpected answer from gh"]


def test_interrupt(go: Go) -> None:
    """Ctrl+C: exit 130, one line, no traceback."""
    fx = base_pr()
    running("CI passed", -30)(fx)

    def interrupt(fx: dict[str, Any]) -> None:
        raise KeyboardInterrupt

    status, out, err = go(World(fx, [(60, interrupt)]))
    assert status == 130
    assert not out
    assert err[-1] == "pr-mergeable: interrupted after 1 min"


def test_progress_is_sparse(go: Go) -> None:
    """One line at the start, then one every 5 minutes."""
    fx = base_pr()
    running("CI passed", -30)(fx)
    _, _, err = go(World(fx), 16)
    assert len(err) == 4
    assert err[1] == "pr-mergeable: still waiting after 5 min for checks: CI passed"


def test_calls_are_read_only(go: Go) -> None:
    """Polls and the history are GraphQL queries; nothing turns into a write."""
    world = World(base_pr(), history=[merged([BOT])])
    go(world, 1)
    for _, args in world.calls:
        assert not {"--method", "-X", "--input"} & set(args)
        assert not any("mutation" in a for a in args)
    history = next(args for label, args in world.calls if label == "history")
    assert history[:2] == ["api", "graphql"]
    assert "owner=uniqueg" in history
    assert "EXTRA_FIELDS" not in " ".join(a for _, args in world.calls for a in args)


# Usage and the real caller


@pytest.mark.parametrize(
    "argv",
    [
        ["--wait", "0"],
        ["--wait", "soon"],
        ["--reviewers", "none"],
        ["--wait", "5", "--reviewers", "a b"],
        ["--wait", "5", "--reviewers", ""],
    ],
)
def test_usage(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    """Bad arguments exit with 2.

    Args:
        argv: The arguments after the PR.
        capsys: pytest's output capture.
    """
    with pytest.raises(SystemExit) as exc:
        pr_mergeable.main(["o/r", "1", *argv], call=World(base_pr()))
    assert exc.value.code == 2
    assert "usage: pr-mergeable" in capsys.readouterr().err


STUB = """\
#!{python}
import json, sys, time
joined = " ".join(sys.argv[1:])
if "{mode}" == "hang":
    time.sleep(60)
with open("{fixture}") as f:
    answers = json.load(f)["answers"]
if "pullRequests(" in joined:
    print(json.dumps({{"data": {{"repository": {{"pullRequests": {{"nodes": []}}}}}}}}))
    sys.exit()
labels = [("reviewThreads", "threads"), ("graphql", "pull"), ("/compare/", "compare"),
          ("/rules/", "rules"), ("/pulls/", "commits"), ("/branches/", "branch"), ("", "repo")]
print(json.dumps(answers[next(label for part, label in labels if part in joined)][0]))
"""


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Give a function that puts a gh stub first on a restricted PATH.

    Args:
        tmp_path: pytest's temporary folder.
        monkeypatch: pytest's monkeypatch.

    Returns:
        The function; its argument is ``ok`` or ``hang``.
    """

    def install(mode: str) -> None:
        fixture = tmp_path / "fixture.json"
        fixture.write_text(json.dumps(base_pr()))
        gh = tmp_path / "gh"
        gh.write_text(STUB.format(python=sys.executable, mode=mode, fixture=fixture))
        gh.chmod(0o755)
        monkeypatch.setenv("PATH", str(tmp_path))

    return install


def test_entry_point(stub: Callable[[str], None]) -> None:
    """bin/pr-mergeable --wait runs gh, and returns at once when nothing is awaited."""
    stub("ok")
    result = subprocess.run(
        [sys.executable, str(ENTRY), "uniqueg/lloping-llama", "174", "--wait", "1"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "note    wait       nothing is running any more (waited 0 min)" in result.stdout


def test_hanging_gh(stub: Callable[[str], None], monkeypatch: pytest.MonkeyPatch) -> None:
    """A gh call that hangs is ended, so the time limit holds."""
    stub("hang")
    monkeypatch.setattr(pr_mergeable, "CALL_TIMEOUT", 0.1)
    err: list[str] = []
    assert pr_mergeable.main(["o/r", "1", "--wait", "1"], err=err.append) == 3
    assert err == ["pr-mergeable: gh failed: timed out after 0.1 s"]
