"""Wait until a pull request's CI and automated reviews are done, then report once.

Run as ``pr-mergeable --wait <minutes> <owner>/<repo> <n> [--reviewers <login>,...|none]``. The
report is that of ``pr_mergeable.py`` plus one ``autoreview`` line per automated reviewer and a
``wait`` note that says why the wait ended:

- **Done:** no check runs or is missing (unless the workflow runs left need a person's approval),
  no workflow run that the report names is queued or runs, GitHub has computed the merge state,
  every expected automated review is in, and nothing started or finished in the last minute
  (checks register a few seconds after a push or after "ready for review", some only after
  another one finished).
- **Waiting can't help:** the PR is closed or merged, a required check failed, or the PR needs a
  new commit (conflicts, unsigned commits, behind a base that requires up-to-date branches; a
  draft that is behind still waits for its CI). A failed check that isn't required ends the wait
  once the other checks are done, without the reviews.
- **The head changed:** the commits to merge aren't those the caller asked about.
- **The time is up.**

Reviews by people are never awaited. Which automated reviews to expect is learned from GitHub, so
that it needs no configuration: bots whose review is requested, and, once the PR isn't a draft,
bots that reviewed at least half of the last merged PRs by the same kind of author (a person or a
bot: many reviewers skip dependency updates). ``--reviewers`` names them instead. A bot is done
when it reviewed the head commit (a reply in a thread is no review). If it only reviewed an older
commit, the check run of its app (slug = login) on the head decides, `REVIEW_LAG` seconds after it
finished; a bot without one gets `REREVIEW` seconds to review again, and the report then says
which commit it reviewed. A bot that posts that it can't review (e.g. its quota is used up) blocks
if its review was expected, but isn't awaited any longer.

It polls with one GraphQL query (one per 100 checks) every `INTERVAL` seconds, plus one call for
the workflow runs when they may explain what blocks (`read_runs`); the full report (7 calls or a
few more) is read at the start and at the end. After the first read, outages and rate limits are
ridden out with growing pauses. Nothing is printed while it waits, except a line on stderr at the
start, every 5 minutes and when a call fails.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from time import sleep
from time import time as now
from typing import Any

from pr_mergeable import (
    BLOCKS,
    NOTE,
    OK,
    PROG,
    PULL_TEMPLATE,
    UNKNOWN,
    Caller,
    Failed,
    Line,
    Reading,
    blocking,
    check_results,
    graphql,
    head_contexts,
    latest,
    parsing,
    place,
    plural,
    read,
    read_pull,
    read_runs,
    report,
    summary,
)

# Seconds between polls, and the longest pause after failures
INTERVAL = 30
MAX_INTERVAL = 300
# Seconds without a start or an end of a check until nothing more is expected to start
QUIET = 60
# Seconds after a push in which a bot without a check run may review the new commit
REREVIEW = 300
# Seconds after a bot's check finished in which its review may still be posted
REVIEW_LAG = 120
# Seconds between progress lines
PROGRESS = 300
# Merged PRs that show which bots review
HISTORY = 10

FIELDS = """
      createdAt author { __typename }
      reviewRequests(first: 20) {
        nodes { requestedReviewer { __typename ... on Bot { login } } }
      }
      timelineItems(last: 1, itemTypes: [READY_FOR_REVIEW_EVENT]) {
        nodes { ... on ReadyForReviewEvent { createdAt } }
      }
      reviews(last: 100) {
        nodes {
          author { __typename login }
          commit { oid }
          bodyText
          comments(first: 1) { nodes { replyTo { id } } }
        }
      }
"""
WAIT_QUERY = PULL_TEMPLATE.replace("EXTRA_FIELDS", FIELDS)

# More PRs than HISTORY, because only those by the same kind of author count
HISTORY_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(first: 30, states: [MERGED], orderBy: {field: CREATED_AT, direction: DESC}) {
      nodes {
        author { __typename }
        reviews(first: 30) {
          nodes {
            author { __typename login }
            comments(first: 1) { nodes { replyTo { id } } }
          }
        }
      }
    }
  }
}
"""

# Failures of gh that pass: outages, rate limits, network trouble
TRANSIENT_RE = re.compile(
    r"HTTP (5\d\d|429)|rate limit|timed out|timeout|connect|EOF|no such host|something went wrong",
    re.IGNORECASE,
)
# How bots start a "review" that says they didn't review (quota, rate limit, size)
REFUSAL_RE = re.compile(
    r"(unable|not able|n['\u2019]t able) to review|(reached|exceeded) your [^.]{0,60}(limit|quota)"
    r"|larger than the review limit",
    re.IGNORECASE,
)
# Characters of a review's text in which a refusal is looked for
REFUSAL_START = 300
# Conclusions of a check that a new run may still replace (e.g. cancel-in-progress)
REPLACEABLE = frozenset({"cancelled", "stale"})
# Report lines that only a new commit clears
NEEDS_COMMIT = ("conflicts", "signatures", "behind")


@dataclass(frozen=True)
class Job:
    """What to wait for.

    Attributes:
        repo: The repository (``owner/name``).
        number: The PR number.
        method: The merge method to check.
        minutes: The longest wait.
        reviewers: The bots to wait for (empty: none), or None to learn them.
        call: The function that runs one gh call.
    """

    repo: str
    number: int
    method: str
    minutes: int
    reviewers: list[str] | None
    call: Caller


@dataclass(frozen=True)
class Expected:
    """Which automated reviews to expect.

    Attributes:
        why: The expected bots, each with the reason.
        nobody: Why no further bot is expected.
        requests: Whether bots whose review is requested are expected too.
    """

    why: dict[str, str]
    nobody: str
    requests: bool = True


@dataclass(frozen=True)
class State:
    """Where the wait stands.

    Attributes:
        lines: The report's lines.
        ended: Why waiting can't help any more, or None.
        awaited: What is still awaited (empty: done).
    """

    lines: list[Line]
    ended: str | None
    awaited: str


def moment(value: str | None) -> float | None:
    """Parse one of GitHub's times.

    Args:
        value: E.g. ``2026-12-20T12:00:00Z``, or None.

    Returns:
        Seconds since the epoch, or None.
    """
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else None


def newest(*times: float | None) -> float:
    """Give the latest of some times.

    Args:
        times: The times; None if unknown.

    Returns:
        The latest known one, or 0.
    """
    return max((t for t in times if t is not None), default=0.0)


def bot_reviews(nodes: Iterable[Any]) -> list[tuple[str, Any]]:
    """Give the reviews by bots.

    A reply in a review thread makes GitHub create a review too; those don't count.

    Args:
        nodes: Review nodes, oldest first.

    Returns:
        The bot's login and the review node, oldest first.
    """
    found = []
    for node in nodes:
        author = node["author"] or {}
        comments = node["comments"]["nodes"]
        if author.get("__typename") == "Bot" and not (comments and comments[0]["replyTo"]):
            found.append((author["login"], node))
    return found


def learn(job: Job, pr: Any) -> Expected:  # noqa: ANN401 (parsed JSON)
    """Find out which automated reviews to expect.

    Args:
        job: What to wait for.
        pr: The pullRequest object.

    Returns:
        The bots named by the caller, or those that usually review.
    """
    if job.reviewers is not None:
        why = dict.fromkeys(job.reviewers, "--reviewers")
        return Expected(why, "not awaited (--reviewers none)", requests=False)
    if pr["isDraft"]:
        return Expected({}, "none expected on a draft (they start when it is marked ready)")
    args = graphql(HISTORY_QUERY, job.repo, None)
    nodes = job.call("history", args)["data"]["repository"]["pullRequests"]["nodes"]
    kind = (pr["author"] or {}).get("__typename")
    who = "bots" if kind == "Bot" else "people"
    past = [n for n in nodes if ((n["author"] or {}).get("__typename") == "Bot") == (kind == "Bot")]
    past = past[:HISTORY]
    if not past:
        return Expected(
            {}, f"none known: no merged PRs by {who} to learn from (name them with --reviewers)"
        )
    counts: dict[str, int] = {}
    for node in past:
        for login in {login for login, _ in bot_reviews(node["reviews"]["nodes"])}:
            counts[login] = counts.get(login, 0) + 1
    sample = f"the last {plural(len(past), 'merged PR')} by {who}"
    why = {
        login: f"reviewed {count} of {sample}"
        for login, count in sorted(counts.items())
        if 2 * count >= len(past)
    }
    seen = ", ".join(f"{login}: {count}" for login, count in sorted(counts.items()))
    nobody = f"none expected: no bot reviewed at least half of {sample}"
    return Expected(why, nobody + (f" ({seen})" if seen else ""))


def review_state(
    login: str,
    pr: Any,  # noqa: ANN401 (parsed JSON)
    why: str | None,
    since: float,
    ready: float,
) -> Line:
    """Say where one bot's review stands.

    Args:
        login: The bot.
        pr: The pullRequest object.
        why: Why its review is expected, or None if it isn't.
        since: When the head commit became reviewable (pushed or marked ready).
        ready: When the PR was last marked ready, or 0.

    Returns:
        The line: ``UNKNOWN`` if the review is still awaited.
    """

    def say(status: str, text: str) -> Line:
        return Line(status, "autoreview", f"{login}: {text}")

    commits: list[str] = []
    refusal = ""
    for who, review in bot_reviews(pr["reviews"]["nodes"]):
        if who != login:
            continue
        # GitHub gives no commit for one that is gone after a force-push
        commit = (review["commit"] or {"oid": "unknown"})["oid"]
        text = " ".join(review["bodyText"][:REFUSAL_START].split())
        if not REFUSAL_RE.search(text):
            commits.append(commit)
        elif commit == pr["headRefOid"]:
            refusal = text
    if why == "requested":
        return say(UNKNOWN, "expected (requested), not posted yet")
    if pr["headRefOid"] in commits:
        return say(OK, "reviewed this commit")
    if refusal:
        return say(BLOCKS if why else NOTE, f'did not review this commit: "{refusal[:120]}"')
    # The bot's own check on the head; one from before "ready" says nothing (skipped as a draft)
    checks = [
        node
        for node in latest(head_contexts(pr)[0])
        if ((node.get("checkSuite") or {}).get("app") or {}).get("slug") == login
        and newest(moment(node["startedAt"])) >= ready
    ]
    result = (checks[-1]["conclusion"] or "").lower() if checks else ""
    if result == "skipped":
        return say(NOTE, "skipped this commit")
    older = f"reviewed {commits[-1][:7]}, an older commit" if commits else ""
    if older and result and now() - newest(moment(checks[-1]["completedAt"])) >= REVIEW_LAG:
        return say(OK if result == "success" else NOTE, f"{older}; its check on this one: {result}")
    if why is None or (older and not checks and now() - since >= REREVIEW):
        return say(NOTE, f"{older}, not this one" if older else "did not review this commit")
    if older:
        return say(UNKNOWN, f"{older}; may still review this one")
    if result:
        return say(UNKNOWN, f"expected ({why}), no review posted yet (its check: {result})")
    return say(UNKNOWN, f"expected ({why}), {'running' if checks else 'not started'}")


def review_lines(
    pr: Any,  # noqa: ANN401 (parsed JSON)
    expected: Expected,
    since: float,
    ready: float,
) -> list[Line]:
    """Report the automated reviews: those seen and those still expected.

    Args:
        pr: The pullRequest object.
        expected: Which reviews to expect.
        since: When the head commit became reviewable.
        ready: When the PR was last marked ready, or 0.

    Returns:
        One line per bot, or one that says why none is expected.
    """
    why: dict[str, str | None] = {login: None for login, _ in bot_reviews(pr["reviews"]["nodes"])}
    why.update(expected.why)
    if expected.requests:
        for node in pr["reviewRequests"]["nodes"]:
            reviewer = node["requestedReviewer"] or {}
            if reviewer.get("__typename") == "Bot":
                why[reviewer["login"]] = "requested"
    lines = [review_state(login, pr, why[login], since, ready) for login in sorted(why)]
    if not any(why.values()):
        lines.append(Line(NOTE, "autoreview", expected.nobody))
    return lines


def some(names: list[str]) -> str:
    """List a few names and count the rest.

    Args:
        names: The names.

    Returns:
        E.g. ``a, b, c and 2 more``.
    """
    rest = len(names) - 3
    return ", ".join(names[:3]) + (f" and {rest} more" if rest > 0 else "")


def assess(job: Job, reading: Reading, expected: Expected, start: float) -> State:
    """Decide whether to go on waiting.

    Args:
        job: What to wait for.
        reading: What GitHub answered.
        expected: Which automated reviews to expect.
        start: When the wait started.

    Returns:
        The report, and why the wait is over or what it still waits for.
    """
    pr = reading.pr
    lines = report(reading, job.method)
    if pr["state"] != "OPEN":
        return State(lines, pr["state"].lower(), "")

    contexts, unread = head_contexts(pr)
    ready = newest(*(moment(n["createdAt"]) for n in pr["timelineItems"]["nodes"]))
    # GitHub doesn't tell when the head was pushed: the first check started right after it
    starts = [moment(n.get("startedAt") or n.get("createdAt")) for n in contexts]
    pushed = min((t for t in starts if t is not None), default=start)
    since = newest(pushed, ready, moment(pr["createdAt"]))
    reviews = review_lines(pr, expected, since, ready)
    lines += reviews

    checks = check_results(reading.rules, contexts)
    failed = [
        c.name
        for c in checks
        if c.required
        and not unread  # A newer run may be among the rest
        and any(s == BLOCKS and text not in REPLACEABLE | {"pending"} for s, text in c.states)
    ]
    if failed:
        return State(lines, f"required check {some(failed)} failed", "")
    stuck = [
        line.name
        for line in lines
        if line.status == BLOCKS
        and line.name in NEEDS_COMMIT
        and not (line.name == "behind" and pr["isDraft"])
    ]
    if stuck:
        return State(lines, ", ".join(stuck), "")

    awaited = []
    held = [str(run) for run in reading.runs.found if not run.needs_person]
    # If only runs that need a person are left, the missing checks won't come by waiting
    stalled = bool(reading.runs.found) and not held
    pending = [
        c.name
        for c in checks
        if (not c.states and not stalled) or any(t == "pending" for _, t in c.states)
    ]
    if pending:
        awaited.append(f"checks: {some(pending)}")
    if unread:
        awaited.append("the checks that could not be read")
    if held:
        awaited.append(f"workflow runs: {some(held)}")
    if reading.runs.unread:
        awaited.append("the workflow runs, which could not be read")
    if any(line.status == UNKNOWN and line.name in ("conflicts", "github") for line in lines):
        awaited.append("GitHub's merge state")
    red = any(status == BLOCKS for c in checks for status, _ in c.states)
    missing = [line.reason.split(":")[0] for line in reviews if line.status == UNKNOWN]
    if missing and (pending or not red):
        awaited.append(f"reviews: {some(missing)}")
    ends = [moment(n.get("completedAt") or n.get("createdAt")) for n in contexts]
    if not awaited and now() - newest(since, *ends) < QUIET:
        awaited.append("checks that may still start")
    return State(lines, None, "; ".join(awaited))


def finish(
    job: Job, reading: Reading, state: State, start: float, out: Callable[[str], None]
) -> int:
    """Print the report.

    Args:
        job: What to wait for.
        reading: What GitHub answered.
        state: Where the wait stands.
        start: When the wait started.
        out: Function that prints one output line.

    Returns:
        The exit status.
    """
    waited = f"(waited {round((now() - start) / 60)} min)"
    if state.ended:
        why = f"stopped early, waiting can't change this: {state.ended} {waited}"
    elif state.awaited:
        why = f"time up after {job.minutes} min"
    else:
        why = f"nothing is running any more {waited}"
    for line in [*state.lines, Line(NOTE, "wait", why)]:
        out(str(line))
    where = place(job.repo, job.number, reading.pr)
    if state.awaited:
        out(f"{where}: time up, still waiting for {state.awaited}")
        return 4
    out(summary(where, state.lines))
    return 1 if blocking(state.lines) else 0


def wait(job: Job, out: Callable[[str], None], err: Callable[[str], None]) -> int:
    """Wait, then print the report.

    Args:
        job: What to wait for.
        out: Function that prints one output line.
        err: Function that prints one error line.

    Returns:
        The exit status.

    Raises:
        Failed: If gh fails and waiting can't help, or until the time is up.
    """
    start = now()
    try:
        return watch(job, start, out, err)
    except KeyboardInterrupt:
        err(f"{PROG}: interrupted after {round((now() - start) / 60)} min")
        return 130


def watch(job: Job, start: float, out: Callable[[str], None], err: Callable[[str], None]) -> int:
    """Poll until the wait is over, then print the report.

    Args:
        job: What to wait for.
        start: When the wait started.
        out: Function that prints one output line.
        err: Function that prints one error line.

    Returns:
        The exit status.

    Raises:
        Failed: If gh fails and waiting can't help, or until the time is up.
    """
    deadline = start + 60 * job.minutes
    reading = read(job.repo, job.number, job.call, WAIT_QUERY)
    head = reading.pr["headRefOid"]
    with parsing():
        drafted = reading.pr["isDraft"]
        opened = reading.pr["state"] == "OPEN"
        expected = learn(job, reading.pr) if opened else Expected({}, "")
    complete = True  # Whether `reading` is a full one, not only a new poll of the PR
    failures = 0
    told = 0.0
    while True:
        if reading.pr["headRefOid"] != head:
            text = f"changed from {head} to {reading.pr['headRefOid']} during the wait: "
            lines = [Line(BLOCKS, "head", f"{text}check the new commits, then run again")]
            out(str(lines[0]))
            out(summary(place(job.repo, job.number, reading.pr), lines))
            return 1
        with parsing():
            state = assess(job, reading, expected, start)
        over = bool(state.ended) or not state.awaited or now() >= deadline
        if over and complete:
            return finish(job, reading, state, start, out)
        if not over and now() - told >= PROGRESS:
            spent = f"still waiting after {round((now() - start) / 60)} min"
            text = spent if told else f"waiting up to {job.minutes} min"
            err(f"{PROG}: {text} for {state.awaited}")
            told = now()
        if failures or not over:
            pause = min(INTERVAL * 2**failures, MAX_INTERVAL)
            sleep(min(pause, max(deadline - now(), 1)))
        try:
            if over:
                fresh = read(job.repo, job.number, job.call, WAIT_QUERY)
            else:
                pr = read_pull(job.repo, job.number, job.call, WAIT_QUERY)
                runs = reading.runs
                if not runs.refused:  # Don't ask again what the login may not read
                    with parsing():
                        runs = read_runs(job.repo, pr, reading.rules, job.call)
                fresh = replace(reading, pr=pr, runs=runs)
            with parsing():
                if fresh.pr["isDraft"] != drafted:
                    # Marked ready: now the usual reviewers start. If this call fails, the old
                    # reading stays, so that the wait can't end without knowing them
                    expected = learn(job, fresh.pr)
                    drafted = fresh.pr["isDraft"]
            reading, complete = fresh, over
            failures = 0
        except Failed as exc:
            if not TRANSIENT_RE.search(str(exc)):
                raise
            if now() >= deadline:
                limit = f"time up after {job.minutes} min without an answer"
                raise Failed(f"{limit}; {exc}") from None
            failures += 1
            err(f"{PROG}: {exc}; trying again")
