"""Tests of the pr-mergeable command (``lib/pr_mergeable.py``, run as ``bin/pr-mergeable``).

The answers come from GitHub, recorded with read-only ``gh`` calls and trimmed to the fields the
command reads (``tests/fixtures/pr_mergeable/``): uniqueg/lloping-llama#174 (open, behind its
base) and a merged PR whose base requires signed commits, squash merges and linear history
(``example-signed-merged``, recorded from a real repository, names replaced by placeholders).
The other scenarios change one recorded answer each. No test reaches GitHub: in-process tests
pass a fake caller, and the end-to-end tests put a ``gh`` stub first on a restricted ``PATH``.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import pr_mergeable

ROOT = Path(__file__).resolve().parent.parent
ENTRY = ROOT / "bin" / "pr-mergeable"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pr_mergeable"
# Head commit of the recorded lloping-llama#174
SHA = "86833a3e413ffb2200126c86aad52ac15c777000"

STUB = """\
#!{python}
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["GH_STUB_LOG"], "a") as f:
    f.write(json.dumps(argv) + "\\n")
mode = os.environ.get("GH_STUB_MODE", "fixture")
if mode == "fail":
    sys.stderr.write("HTTP 404: Not Found\\n")
    sys.exit(1)
if mode == "fail-silent":
    sys.exit(4)
if mode == "garbage":
    print("not json")
    sys.exit(0)
with open(os.environ["GH_STUB_FIXTURE"]) as f:
    answers = json.load(f)["answers"]
joined = " ".join(argv)
if argv[:2] == ["api", "graphql"]:
    label = "threads" if "reviewThreads" in joined else "pull"
elif "/actions/runs" in joined:
    label = "runs"
elif "/compare/" in joined:
    label = "compare"
elif "/rules/" in joined:
    label = "rules"
elif "/pulls/" in joined:
    label = "commits"
elif "/branches/" in joined:
    label = "branch"
else:
    label = "repo"
print(json.dumps(answers[label][0]))
"""


def load(name: str) -> dict[str, Any]:
    """Load a recorded fixture.

    Args:
        name: The fixture's file name without ``.json``.

    Returns:
        The fixture (``repo``, ``number``, ``answers`` by call label).
    """
    with (FIXTURES / f"{name}.json").open() as f:
        data: dict[str, Any] = json.load(f)
    data["answers"]["runs"] = [[{"workflow_runs": []}]]
    return data


def behind() -> dict[str, Any]:
    """Give a copy of lloping-llama#174 as recorded: open, 2 commits behind, all checks green.

    Returns:
        The fixture.
    """
    return copy.deepcopy(load("lloping-llama-174-behind"))


def green() -> dict[str, Any]:
    """Give lloping-llama#174 as if it were up to date: nothing blocks.

    Returns:
        The fixture.
    """
    fx = behind()
    pull(fx)["mergeStateStatus"] = "CLEAN"
    fx["answers"]["compare"][0]["behind_by"] = 0
    return fx


def signed_open() -> dict[str, Any]:
    """Give the signed-commits PR as if it were still open and clean.

    Returns:
        The fixture.
    """
    fx = copy.deepcopy(load("example-signed-merged"))
    pr = pull(fx)
    pr.update(state="OPEN", mergeable="MERGEABLE", mergeStateStatus="CLEAN")
    fx["answers"]["compare"][0]["behind_by"] = 0
    return fx


def pull(fx: dict[str, Any]) -> dict[str, Any]:
    """Give the pull request part of a fixture's pull answer.

    Args:
        fx: The fixture.

    Returns:
        The pullRequest object (changes go into the fixture).
    """
    pr: dict[str, Any] = fx["answers"]["pull"][0]["data"]["repository"]["pullRequest"]
    return pr


def contexts(fx: dict[str, Any]) -> list[dict[str, Any]]:
    """Give the head commit's check contexts of a fixture.

    Args:
        fx: The fixture.

    Returns:
        The context nodes (changes go into the fixture).
    """
    nodes: list[dict[str, Any]] = pull(fx)["commits"]["nodes"][0]["commit"]["statusCheckRollup"][
        "contexts"
    ]["nodes"]
    return nodes


def rules(fx: dict[str, Any]) -> list[dict[str, Any]]:
    """Give the base branch's rules of a fixture (first page).

    Args:
        fx: The fixture.

    Returns:
        The rules (changes go into the fixture).
    """
    page: list[dict[str, Any]] = fx["answers"]["rules"][0][0]
    return page


def rule(fx: dict[str, Any], kind: str) -> dict[str, Any]:
    """Give one rule of a fixture by type.

    Args:
        fx: The fixture.
        kind: The rule's type.

    Returns:
        The rule's parameters (changes go into the fixture).
    """
    found = next(r for r in rules(fx) if r["type"] == kind)
    params: dict[str, Any] = found["parameters"]
    return params


def thread_node(login: str | None, *, resolved: bool = False) -> dict[str, Any]:
    """Build a review thread node.

    Args:
        login: The first comment's author, or None for a deleted account.
        resolved: Whether the thread is resolved.

    Returns:
        The node.
    """
    author = None if login is None else {"login": login}
    return {"isResolved": resolved, "comments": {"nodes": [{"author": author}]}}


def threads_page(nodes: list[dict[str, Any]], cursor: str | None = None) -> dict[str, Any]:
    """Build one page of the threads answer.

    Args:
        nodes: The thread nodes.
        cursor: The next page's cursor, or None on the last page.

    Returns:
        The answer.
    """
    info = {"hasNextPage": cursor is not None, "endCursor": cursor}
    connection = {"pageInfo": info, "nodes": nodes}
    return {"data": {"repository": {"pullRequest": {"reviewThreads": connection}}}}


def check_run(name: str) -> dict[str, Any]:
    """Build a check run that passed and isn't required.

    Args:
        name: Its name.

    Returns:
        The node.
    """
    return {
        "__typename": "CheckRun",
        "name": name,
        "status": "COMPLETED",
        "conclusion": "SUCCESS",
        "startedAt": "2026-12-20T10:00:00Z",
        "completedAt": "2026-12-20T10:01:00Z",
        "isRequired": False,
        "checkSuite": {"app": {"databaseId": 15368, "slug": "github-actions"}},
    }


def workflow_run(number: int, status: str, conclusion: str | None = None) -> dict[str, Any]:
    """Build a workflow run.

    Args:
        number: Its ID.
        status: Its status.
        conclusion: Its conclusion.

    Returns:
        The run.
    """
    return {"id": number, "name": "CI", "status": status, "conclusion": conclusion}


def page_of(answer: dict[str, Any]) -> dict[str, Any]:
    """Give the checks of a later page's answer.

    Args:
        answer: The answer.

    Returns:
        The contexts connection (changes go into the answer).
    """
    page: dict[str, Any] = answer["data"]["repository"]["object"]["statusCheckRollup"]["contexts"]
    return page


def spread(fx: dict[str, Any], nodes: list[dict[str, Any]]) -> None:
    """Add checks to a fixture, in pages of 100 as GitHub gives them.

    Args:
        fx: The fixture.
        nodes: The checks to add after the recorded ones.
    """
    every = contexts(fx) + nodes
    for index, node in enumerate(every):
        node["id"] = f"N{index}"
    pages = [
        {
            "totalCount": len(every),
            "pageInfo": {"hasNextPage": start + 100 < len(every), "endCursor": f"C{index}"},
            "nodes": every[start : start + 100],
        }
        for index, start in enumerate(range(0, len(every), 100), 1)
    ]
    commit = pull(fx)["commits"]["nodes"][0]["commit"]
    commit.update(oid=SHA, statusCheckRollup={"contexts": pages[0]})
    fx["answers"]["contexts"] = [
        {"data": {"repository": {"object": {"statusCheckRollup": {"contexts": page}}}}}
        for page in pages[1:]
    ]


class Fake:
    """A gh caller that answers from a fixture and records every call."""

    def __init__(self, fx: dict[str, Any]) -> None:
        """Keep the fixture's answers.

        Args:
            fx: The fixture.
        """
        self.answers = {label: list(values) for label, values in fx["answers"].items()}
        self.calls: list[tuple[str, list[str]]] = []

    def __call__(self, label: str, args: list[str]) -> Any:  # noqa: ANN401 (parsed JSON)
        """Answer one call with the label's next recorded answer.

        Args:
            label: The call's name.
            args: The gh arguments.

        Returns:
            The answer.
        """
        self.calls.append((label, args))
        return self.answers[label].pop(0)


def run(fx: dict[str, Any]) -> tuple[int, list[str], list[str], Fake]:
    """Run the command in-process against a fixture.

    Args:
        fx: The fixture.

    Returns:
        The exit status, the output lines, the error lines and the caller.
    """
    out: list[str] = []
    err: list[str] = []
    fake = Fake(fx)
    status = pr_mergeable.main(
        [fx["repo"], str(fx["number"])], out=out.append, err=err.append, call=fake
    )
    return status, out, err, fake


def line(out: list[str], name: str) -> str:
    """Give the first output line of a requirement, with spaces collapsed.

    Args:
        out: The output lines.
        name: The requirement.

    Returns:
        The line.
    """
    return next(" ".join(o.split()) for o in out if o.split()[1:2] == [name])


def lines(out: list[str], name: str) -> list[str]:
    """Give all output lines of a requirement, with spaces collapsed.

    Args:
        out: The output lines.
        name: The requirement.

    Returns:
        The lines.
    """
    return [" ".join(o.split()) for o in out if o.split()[1:2] == [name]]


# Recorded scenarios


def test_recorded_behind() -> None:
    """lloping-llama#174 as recorded: behind a base that requires up-to-date branches."""
    status, out, err, fake = run(behind())
    assert status == 1
    assert not err
    assert line(out, "behind").startswith(
        "BLOCKS behind 2 commits behind the base (up to date required); gh pr update-branch"
    )
    assert line(out, "github") == "BLOCKS github BEHIND"
    assert line(out, "checks") == "ok checks CI passed: success (required)"
    assert line(out, "signatures") == "ok signatures 1 commit, all verified (not required)"
    assert line(out, "threads") == "ok threads no unresolved review threads (required by the rules)"
    assert line(out, "reviews") == "ok reviews no review required"
    assert line(out, "methods") == (
        "ok methods squash allowed: merge, squash, rebase (rules allow merge, squash, rebase)"
    )
    assert out[-1] == f"uniqueg/lloping-llama#174 at {SHA}: 2 blocking (behind, github)"
    assert not lines(out, "rules")
    labels = [label for label, _ in fake.calls]
    assert labels == ["pull", "threads", "commits", "rules", "branch", "repo", "compare"]
    assert (
        "repos/uniqueg/lloping-llama/compare/main...86833a3e413ffb2200126c86aad52ac15c777000"
        "?per_page=1" in fake.calls[-1][1]
    )


def test_recorded_merged() -> None:
    """The signed-commits PR as recorded: merged, so only the state line, after one call."""
    status, out, _, fake = run(load("example-signed-merged"))
    assert status == 1
    assert out == [
        "BLOCKS  state      merged: nothing to merge",
        "example-org/example-repo#1: 1 blocking (state)",
    ]
    assert [label for label, _ in fake.calls] == ["pull"]


def test_all_green() -> None:
    """Up to date, checks green, no threads: nothing blocks, exit 0."""
    status, out, _, _ = run(green())
    assert status == 0
    assert all(o.split()[0] == "ok" for o in out[:-1])
    assert line(out, "github") == "ok github CLEAN"
    assert out[-1] == (
        f"uniqueg/lloping-llama#174 at {SHA}: nothing blocks the merge "
        "(merge only this commit: --match-head-commit)"
    )


def test_calls_are_read_only() -> None:
    """The exact gh calls: GraphQL queries and REST GETs (no flag that turns gh api into POST)."""
    _, _, _, fake = run(green())
    base = "repos/uniqueg/lloping-llama"
    rest = [args for label, args in fake.calls if args[:2] != ["api", "graphql"]]
    assert rest == [
        ["api", "--paginate", "--slurp", f"{base}/pulls/174/commits"],
        ["api", "--paginate", "--slurp", f"{base}/rules/branches/main"],
        ["api", f"{base}/branches/main"],
        ["api", base],
        ["api", f"{base}/compare/main...{SHA}?per_page=1"],
    ]
    for _, args in fake.calls:
        assert not {"--method", "-X", "--input"} & set(args)
        assert not any("mutation" in a for a in args)
    for args in (a for _, a in fake.calls if a[:2] == ["api", "graphql"]):
        assert args[2::2] == ["-f", "-f", "-f", "-F"]
        assert args[3].startswith("query=\nquery(")
        assert args[4:] == ["-f", "owner=uniqueg", "-f", "name=lloping-llama", "-F", "number=174"]


# Threads


def test_threads_open() -> None:
    """Unresolved threads block and name their authors; resolved ones don't count."""
    fx = green()
    nodes = [
        thread_node("sourcery-ai"),
        thread_node("sourcery-ai"),
        thread_node(None),
        thread_node("copilot", resolved=True),
        {"isResolved": False, "comments": {"nodes": []}},
    ]
    fx["answers"]["threads"] = [threads_page(nodes)]
    pull(fx)["mergeStateStatus"] = "BLOCKED"
    status, out, _, _ = run(fx)
    assert status == 1
    assert line(out, "threads") == (
        "BLOCKS threads 4 unresolved, by ghost (2), sourcery-ai (2) "
        "(required by the rules); see pr-reply --list"
    )
    # Something above blocks already: the github line names only the state
    assert line(out, "github") == "BLOCKS github BLOCKED"


def test_threads_not_required_still_block() -> None:
    """Open threads block even where the rules don't require resolved threads."""
    fx = green()
    rule(fx, "pull_request")["required_review_thread_resolution"] = False
    fx["answers"]["threads"] = [threads_page([thread_node("someone")])]
    _, out, _, _ = run(fx)
    assert line(out, "threads") == (
        "BLOCKS threads 1 unresolved, by someone (1) (not required by the rules); "
        "see pr-reply --list"
    )


def test_threads_paged() -> None:
    """Threads are read page by page, with the cursor of the previous page."""
    fx = green()
    fx["answers"]["threads"] = [
        threads_page([thread_node("a", resolved=True)], cursor="CUR1"),
        threads_page([thread_node("b")]),
    ]
    _, out, _, fake = run(fx)
    assert "1 unresolved, by b (1)" in line(out, "threads")
    pages = [args for label, args in fake.calls if label == "threads"]
    assert len(pages) == 2
    assert "cursor=CUR1" not in pages[0]
    assert "cursor=CUR1" in pages[1]


# Signatures


def test_unsigned_commits_required() -> None:
    """Unsigned commits block where the rules require signed commits."""
    fx = signed_open()
    pages = fx["answers"]["commits"][0]
    for commit in pages[0][:6]:
        commit["commit"]["verification"]["verified"] = False
    status, out, _, _ = run(fx)
    assert status == 1
    shas = ", ".join(c["sha"][:7] for c in pages[0][:6])
    assert line(out, "signatures") == (
        f"BLOCKS signatures 6 of 9 commits not verified: {shas} (required by the rules)"
    )
    assert out[-1].endswith(": 1 blocking (signatures)")


def test_signed_commits_required() -> None:
    """Signed commits pass a rule that requires them; squash passes its method rules."""
    status, out, _, _ = run(signed_open())
    assert status == 0
    assert line(out, "signatures") == "ok signatures 9 commits, all verified (required)"
    assert line(out, "methods") == (
        "ok methods squash allowed: squash (rules allow squash; linear history required)"
    )
    assert not lines(out, "rules")


def test_unsigned_commits_not_required() -> None:
    """Unsigned commits don't block where the rules don't require signatures."""
    fx = green()
    commit = fx["answers"]["commits"][0][0][0]
    commit["commit"]["verification"] = None
    _, out, _, _ = run(fx)
    sha = commit["sha"][:7]
    assert line(out, "signatures") == (
        f"ok signatures 1 of 1 commit not verified: {sha} (not required)"
    )


def test_commits_paged() -> None:
    """Commits of all pages count."""
    fx = green()
    page = fx["answers"]["commits"][0][0]
    fx["answers"]["commits"][0] = [page, copy.deepcopy(page)]
    _, out, _, fake = run(fx)
    assert "2 commits, all verified" in line(out, "signatures")
    assert fake.calls[2][1][:3] == ["api", "--paginate", "--slurp"]


def test_more_commits_than_readable() -> None:
    """Over 250 commits where signatures are required: the rest is UNKNOWN."""
    fx = signed_open()
    pull(fx)["commits"]["totalCount"] = 300
    status, out, _, _ = run(fx)
    assert status == 1
    assert line(out, "signatures") == (
        "UNKNOWN signatures only 9 of 300 commits readable (the REST API lists at most 250); "
        "check the rest on GitHub (required by the rules)"
    )


# Behind


def test_behind_not_required() -> None:
    """Behind the base without a rule for up-to-date branches doesn't block."""
    fx = behind()
    rule(fx, "required_status_checks")["strict_required_status_checks_policy"] = False
    pull(fx)["mergeStateStatus"] = "CLEAN"
    status, out, _, _ = run(fx)
    assert status == 0
    assert line(out, "behind") == ("ok behind 2 commits behind the base (up to date not required)")


def test_behind_by_github_only() -> None:
    """GitHub says BEHIND although compare counts 0 (e.g. a race): it blocks."""
    fx = green()
    pull(fx)["mergeStateStatus"] = "BEHIND"
    fx["answers"]["compare"][0]["behind_by"] = 0
    _, out, _, _ = run(fx)
    assert line(out, "behind").startswith("BLOCKS behind 0 commits behind the base")


def test_one_commit_behind() -> None:
    """One commit behind, in singular."""
    fx = behind()
    fx["answers"]["compare"][0]["behind_by"] = 1
    _, out, _, _ = run(fx)
    assert line(out, "behind").startswith("BLOCKS behind 1 commit behind the base")


# Draft, conflicts, state


def test_draft() -> None:
    """A draft blocks."""
    fx = green()
    pull(fx).update(isDraft=True, mergeStateStatus="DRAFT")
    status, out, _, _ = run(fx)
    assert status == 1
    assert line(out, "draft") == "BLOCKS draft draft: mark it ready"
    assert line(out, "github") == "BLOCKS github DRAFT"
    assert out[-1] == f"uniqueg/lloping-llama#174 at {SHA}: 2 blocking (draft, github)"


def test_conflicts() -> None:
    """Merge conflicts block."""
    fx = green()
    pull(fx).update(mergeable="CONFLICTING", mergeStateStatus="DIRTY")
    _, out, _, _ = run(fx)
    assert line(out, "conflicts") == "BLOCKS conflicts merge conflicts with the base"
    assert line(out, "github") == "BLOCKS github DIRTY"


def test_not_computed_yet() -> None:
    """GitHub hasn't computed mergeability: UNKNOWN, which also exits 1."""
    fx = green()
    pull(fx).update(mergeable="UNKNOWN", mergeStateStatus="UNKNOWN")
    status, out, _, _ = run(fx)
    assert status == 1
    assert line(out, "conflicts") == "UNKNOWN conflicts not computed yet; run again shortly"
    assert line(out, "github").startswith("UNKNOWN github UNKNOWN: GitHub is still computing")
    assert out[-1] == f"uniqueg/lloping-llama#174 at {SHA}: 2 blocking (conflicts, github)"


def test_closed() -> None:
    """A closed PR has nothing to merge."""
    fx = green()
    pull(fx)["state"] = "CLOSED"
    _, out, _, _ = run(fx)
    assert out[0] == "BLOCKS  state      closed: nothing to merge"


@pytest.mark.parametrize("state", ["HAS_HOOKS", "UNSTABLE"])
def test_github_states_that_pass(state: str) -> None:
    """GitHub states that allow the merge."""
    fx = green()
    pull(fx)["mergeStateStatus"] = state
    status, out, _, _ = run(fx)
    assert status == 0
    assert line(out, "github") == f"ok github {state}"


def test_blocked_for_unchecked_reason() -> None:
    """GitHub blocks although every checked line passes: say so."""
    fx = green()
    pull(fx)["mergeStateStatus"] = "BLOCKED"
    status, out, _, _ = run(fx)
    assert status == 1
    assert line(out, "github").startswith("BLOCKS github BLOCKED for a reason not checked above")


# Reviews


def test_review_approved_with_rules() -> None:
    """Approved; the line names what the rules require."""
    fx = green()
    params = rule(fx, "pull_request")
    params.update(
        required_approving_review_count=2,
        require_code_owner_review=True,
        require_last_push_approval=True,
    )
    pull(fx)["reviewDecision"] = "APPROVED"
    _, out, _, _ = run(fx)
    assert line(out, "reviews") == (
        "ok reviews approved (rules: 2 approvals, code owners, approval after the last push)"
    )


@pytest.mark.parametrize(
    ("decision", "text"),
    [("CHANGES_REQUESTED", "changes requested"), ("REVIEW_REQUIRED", "review required")],
)
def test_review_blocks(decision: str, text: str) -> None:
    """Requested changes and missing reviews block."""
    fx = green()
    rule(fx, "pull_request")["required_approving_review_count"] = 1
    pull(fx)["reviewDecision"] = decision
    _, out, _, _ = run(fx)
    assert line(out, "reviews") == f"BLOCKS reviews {text} (rules: 1 approval)"


# Checks


def test_required_check_failed_and_optional_failures() -> None:
    """Failed or running checks block, required or not (merge only on green CI)."""
    fx = green()
    nodes = contexts(fx)
    gate = next(n for n in nodes if n.get("name") == "CI passed")
    gate["conclusion"] = "FAILURE"
    lint = next(n for n in nodes if n.get("name") == "Lint")
    lint["status"] = "IN_PROGRESS"
    lint["conclusion"] = None
    docs = next(n for n in nodes if n["__typename"] == "StatusContext")
    docs["state"] = "ERROR"
    status, out, _, _ = run(fx)
    assert status == 1
    assert lines(out, "checks") == [
        "BLOCKS checks CI passed: failure (required)",
        "BLOCKS checks Lint: pending (not required; merge only on green CI)",
        "BLOCKS checks docs/readthedocs.org:lloping-llama: error (not required; merge only on "
        "green CI)",
    ]


def test_required_check_missing() -> None:
    """A required check that hasn't reported yet blocks."""
    fx = green()
    pull(fx)["commits"]["nodes"][0]["commit"]["statusCheckRollup"] = None
    _, out, _, _ = run(fx)
    assert lines(out, "checks") == ["BLOCKS checks CI passed: not reported yet (required)"]


def test_no_head_commit() -> None:
    """No commits node at all: required checks are missing."""
    fx = green()
    pull(fx)["commits"]["nodes"] = []
    _, out, _, _ = run(fx)
    assert "not reported yet" in line(out, "checks")


def test_required_check_from_other_app() -> None:
    """A check of the required name from another app doesn't count."""
    fx = green()
    gate = next(n for n in contexts(fx) if n.get("name") == "CI passed")
    gate["checkSuite"] = {"app": {"databaseId": 999}}
    _, out, _, _ = run(fx)
    assert line(out, "checks") == "BLOCKS checks CI passed: not reported yet (required)"


def test_required_check_without_app() -> None:
    """A check pinned to an app isn't satisfied by a run without an app or a status context."""
    fx = green()
    gate = next(n for n in contexts(fx) if n.get("name") == "CI passed")
    gate["checkSuite"] = None
    contexts(fx).append({"__typename": "StatusContext", "context": "CI passed", "state": "SUCCESS"})
    _, out, _, _ = run(fx)
    assert line(out, "checks") == "BLOCKS checks CI passed: not reported yet (required)"


def test_required_status_context_states() -> None:
    """Required status contexts: success passes, pending blocks."""
    fx = green()
    rule(fx, "required_status_checks")["required_status_checks"].append(
        {"context": "docs/readthedocs.org:lloping-llama"}
    )
    _, out, _, _ = run(fx)
    assert "ok checks docs/readthedocs.org:lloping-llama: success (required)" in lines(
        out, "checks"
    )
    docs = next(n for n in contexts(fx) if n["__typename"] == "StatusContext")
    docs["state"] = "PENDING"
    _, out, _, _ = run(fx)
    assert "BLOCKS checks docs/readthedocs.org:lloping-llama: pending (required)" in lines(
        out, "checks"
    )


def test_required_by_github_only() -> None:
    """A check GitHub marks required that no readable rule names (e.g. classic protection)."""
    fx = green()
    rules(fx).remove(next(r for r in rules(fx) if r["type"] == "required_status_checks"))
    lint = next(n for n in contexts(fx) if n.get("name") == "Lint")
    lint["isRequired"] = True
    gate = next(n for n in contexts(fx) if n.get("name") == "CI passed")
    gate["isRequired"] = False
    _, out, _, _ = run(fx)
    assert lines(out, "checks") == ["ok checks Lint: success (required)"]


def test_no_required_checks() -> None:
    """No rule and no GitHub flag requires a check."""
    fx = green()
    rules(fx).remove(next(r for r in rules(fx) if r["type"] == "required_status_checks"))
    for node in contexts(fx):
        node["isRequired"] = False
    _, out, _, _ = run(fx)
    assert lines(out, "checks") == ["ok checks no required checks"]


def test_classic_protection_checks() -> None:
    """Classic branch protection adds required checks and contexts."""
    fx = green()
    fx["answers"]["branch"][0]["protection"] = {
        "enabled": True,
        "required_status_checks": {
            "enforcement_level": "non_admins",
            "contexts": ["Docs", "Legacy"],
            "checks": [
                {"context": "Docs", "app_id": 15368},
                {"context": "CI passed", "app_id": 15368},
                {"context": "docs/readthedocs.org:lloping-llama"},
            ],
        },
    }
    _, out, _, _ = run(fx)
    assert lines(out, "checks") == [
        "ok checks CI passed: success (required)",
        "ok checks Docs: success (required)",
        "ok checks docs/readthedocs.org:lloping-llama: success (required)",
        "BLOCKS checks Legacy: not reported yet (required)",
    ]


def test_classic_protection_off() -> None:
    """Classic protection with enforcement off adds nothing."""
    fx = green()
    fx["answers"]["branch"][0]["protection"] = {
        "enabled": True,
        "required_status_checks": {"enforcement_level": "off", "contexts": ["Legacy"]},
    }
    _, out, _, _ = run(fx)
    assert lines(out, "checks") == ["ok checks CI passed: success (required)"]


def test_many_checks_passed() -> None:
    """More than 100 checks: all pages are read, the required check is on the last one."""
    fx = green()
    gate = next(n for n in contexts(fx) if n.get("name") == "CI passed")
    contexts(fx).remove(gate)
    spread(fx, [check_run(f"test {n}") for n in range(230)] + [gate])
    status, out, _, fake = run(fx)
    assert status == 0
    assert lines(out, "checks") == ["ok checks CI passed: success (required)"]
    pages = [args for label, args in fake.calls if label == "contexts"]
    assert [a for args in pages for a in args if a.startswith("cursor=")] == [
        "cursor=C1",
        "cursor=C2",
    ]
    for args in pages:
        assert args[-2:] == ["-f", f"oid={SHA}"]
        assert args[3].startswith("query=\nquery(")
        assert "CONTEXTS" not in args[3]
    assert len(fake.calls) == 9


@pytest.mark.parametrize(
    ("status", "conclusion", "text"),
    [("COMPLETED", "FAILURE", "failure"), ("IN_PROGRESS", None, "pending")],
)
def test_many_checks_one_blocks(status: str, conclusion: str | None, text: str) -> None:
    """A failed or pending check on a later page blocks.

    Args:
        status: The check's status.
        conclusion: Its conclusion.
        text: Its state in the report.
    """
    fx = green()
    bad = {**check_run("late"), "status": status, "conclusion": conclusion}
    spread(fx, [check_run(f"test {n}") for n in range(138)] + [bad])
    code, out, _, _ = run(fx)
    assert code == 1
    assert f"BLOCKS checks late: {text} (not required; merge only on green CI)" in lines(
        out, "checks"
    )


def test_superseded_by_later_page() -> None:
    """A newer run of a check on a later page counts, not the older one on the first."""
    fx = green()
    gate = next(n for n in contexts(fx) if n.get("name") == "CI passed")
    gate["startedAt"] = "2026-12-20T10:00:00Z"
    newer = dict(gate, conclusion="FAILURE", startedAt="2026-12-20T11:00:00Z")
    spread(fx, [check_run(f"test {n}") for n in range(120)] + [newer])
    _, out, _, _ = run(fx)
    assert lines(out, "checks") == ["BLOCKS checks CI passed: failure (required)"]


def refuse(answer: object) -> object:
    """Fail as gh does.

    Args:
        answer: The answer it would have given.
    """
    del answer
    raise pr_mergeable.Failed("gh failed: HTTP 502:\nBad gateway")


def grown(answer: Any) -> object:  # noqa: ANN401 (parsed JSON)
    """Make the number of checks change between two pages.

    Args:
        answer: The later page.

    Returns:
        The changed page.
    """
    page_of(answer)["totalCount"] += 1
    return answer


def skipping(answer: Any) -> object:  # noqa: ANN401 (parsed JSON)
    """Repeat a check in place of another one, with the same total.

    Args:
        answer: The later page.

    Returns:
        The changed page.
    """
    nodes = page_of(answer)["nodes"]
    nodes[-1] = nodes[0]
    return answer


@pytest.mark.parametrize(
    ("spoil", "why"),
    [
        (refuse, "gh failed: HTTP 502: Bad gateway"),
        (grown, "the checks changed meanwhile"),
        (skipping, "the checks changed meanwhile"),
        (lambda _: {"data": {"repository": {"object": None}}}, "unexpected answer from gh"),
    ],
)
def test_later_page_unreadable(spoil: Callable[[Any], object], why: str) -> None:
    """A later page that can't be read: what it may hold is UNKNOWN, never ok.

    Args:
        spoil: Changes the later page's answer.
        why: The reason in the report.
    """
    fx = green()
    gate = next(n for n in contexts(fx) if n.get("name") == "CI passed")
    contexts(fx).remove(gate)
    spread(fx, [check_run(f"test {n}") for n in range(138)] + [gate])
    fake = Fake(fx)

    def call(label: str, args: list[str]) -> Any:  # noqa: ANN401 (parsed JSON)
        answer = fake(label, args)
        return spoil(answer) if label == "contexts" else answer

    out: list[str] = []
    assert pr_mergeable.main([fx["repo"], "174"], out=out.append, call=call) == 1
    first, last = lines(out, "checks")
    assert last == f"UNKNOWN checks not all were read ({why}); run again shortly"
    if spoil is not grown:  # Here the page with the required check came all the same
        assert first == "UNKNOWN checks CI passed: not among the checks that were read (required)"
    assert "runs" not in [label for label, _ in fake.calls]


def test_queued_duplicate_run() -> None:
    """A queued duplicate run without checks holds up the merge: it is named."""
    fx = green()
    pull(fx)["mergeStateStatus"] = "BLOCKED"
    fx["answers"]["runs"] = [
        [
            {"workflow_runs": [workflow_run(1, "completed"), workflow_run(2, "queued")]},
            {"workflow_runs": [{**workflow_run(3, "in_progress"), "name": None}]},
        ]
    ]
    status, out, _, fake = run(fx)
    assert status == 1
    assert lines(out, "runs") == [
        "BLOCKS runs CI (run 2): queued, no running check listed",
        "BLOCKS runs unnamed (run 3): in progress, no running check listed",
    ]
    assert line(out, "github") == "BLOCKS github BLOCKED"
    path = f"repos/uniqueg/lloping-llama/actions/runs?head_sha={SHA}&per_page=100"
    assert fake.calls[-1] == ("runs", ["api", "--paginate", "--slurp", path])


def test_runs_read_for_missing_check() -> None:
    """A missing required check: the run that will report it is named."""
    fx = green()
    contexts(fx).remove(next(n for n in contexts(fx) if n.get("name") == "CI passed"))
    fx["answers"]["runs"] = [[{"workflow_runs": [workflow_run(2, "waiting")]}]]
    _, out, _, _ = run(fx)
    assert line(out, "checks") == "BLOCKS checks CI passed: not reported yet (required)"
    assert line(out, "runs") == "BLOCKS runs CI (run 2): waiting, no running check listed"


def test_run_needs_approval() -> None:
    """A fork's run that needs an approval is "completed" for GitHub, and named all the same."""
    fx = green()
    contexts(fx).remove(next(n for n in contexts(fx) if n.get("name") == "CI passed"))
    runs = [
        workflow_run(2, "completed", "action_required"),
        workflow_run(1, "completed", "success"),
    ]
    fx["answers"]["runs"] = [[{"workflow_runs": runs}]]
    _, out, _, _ = run(fx)
    assert lines(out, "runs") == [
        "BLOCKS runs CI (run 2): needs approval to run, no running check listed"
    ]


def test_runs_not_read_while_a_check_runs() -> None:
    """A listed check that runs explains BLOCKED: no further call."""
    fx = green()
    pull(fx)["mergeStateStatus"] = "BLOCKED"
    next(n for n in contexts(fx) if n.get("name") == "Lint")["status"] = "QUEUED"
    _, _, _, fake = run(fx)
    assert len(fake.calls) == 7


@pytest.mark.parametrize(
    ("message", "refused"),
    [
        ("gh: Resource not accessible by personal access token (HTTP 403)", True),
        ("gh: Not Found (HTTP 404)", True),
        ("gh: API rate limit exceeded (HTTP 403)", False),
        ("gh: Bad gateway (HTTP 502)", False),
    ],
)
def test_runs_not_readable(message: str, refused: bool) -> None:
    """A login that may not read workflow runs gets a note, a passing failure is UNKNOWN.

    GitHub's verdict still blocks.

    Args:
        message: gh's message.
        refused: Whether it says that the login may not read them.
    """
    fx = green()
    pull(fx)["mergeStateStatus"] = "BLOCKED"
    fake = Fake(fx)

    def call(label: str, args: list[str]) -> Any:  # noqa: ANN401 (parsed JSON)
        if label == "runs":
            raise pr_mergeable.Failed(f"gh failed: {message}")
        return fake(label, args)

    out: list[str] = []
    assert pr_mergeable.main([fx["repo"], "174"], out=out.append, call=call) == 1
    if not refused:
        assert line(out, "runs") == (
            f"UNKNOWN runs not read (gh failed: {message}); run again shortly"
        )
        assert line(out, "github") == "BLOCKS github BLOCKED"
        return
    assert line(out, "runs") == (
        "note runs this login may not read workflow runs: look for a pending one on GitHub"
    )
    assert line(out, "github").startswith("BLOCKS github BLOCKED for a reason not checked above")
    assert out[-1].endswith(": 1 blocking (github)")


def test_queued_check_without_start_time() -> None:
    """A queued duplicate of a passed check has no start time yet, and still is the newest."""
    fx = green()
    gate = next(n for n in contexts(fx) if n.get("name") == "CI passed")
    gate["startedAt"] = "2026-12-20T10:00:00Z"
    contexts(fx).insert(0, dict(gate, status="QUEUED", conclusion=None, startedAt=None))
    _, out, _, _ = run(fx)
    assert lines(out, "checks") == ["BLOCKS checks CI passed: pending (required)"]


def test_superseded_runs() -> None:
    """Only the newest run of a check counts: a cancelled or failed older run doesn't block."""
    fx = green()
    nodes = contexts(fx)
    gate = next(n for n in nodes if n.get("name") == "CI passed")
    lint = next(n for n in nodes if n.get("name") == "Lint")
    gate["startedAt"] = "2026-12-20T10:54:43Z"
    lint["startedAt"] = "2026-12-20T10:53:12Z"
    old_gate = dict(gate, conclusion="CANCELLED", startedAt="2026-12-20T10:50:00Z")
    old_lint = dict(lint, conclusion="FAILURE", startedAt="2026-12-20T10:50:00Z")
    nodes += [old_gate, old_lint]
    status, out, _, _ = run(fx)
    assert status == 0
    assert lines(out, "checks") == ["ok checks CI passed: success (required)"]
    # The newest run failed: it blocks
    gate["startedAt"] = "2026-12-20T10:00:00Z"
    _, out, _, _ = run(fx)
    assert lines(out, "checks") == ["BLOCKS checks CI passed: cancelled (required)"]


def test_superseded_runs_without_start_times() -> None:
    """Without start times, the later entry of the rollup counts."""
    fx = green()
    nodes = contexts(fx)
    gate = next(n for n in nodes if n.get("name") == "CI passed")
    nodes.append(dict(gate, conclusion="FAILURE"))
    _, out, _, _ = run(fx)
    assert lines(out, "checks") == ["BLOCKS checks CI passed: failure (required)"]


def test_classic_linear_history_unreadable() -> None:
    """Merge commits under classic protection: the methods line says linear history is unread."""
    fx = green()
    fx["answers"]["branch"][0]["protection"]["enabled"] = True
    out: list[str] = []
    pr_mergeable.main([fx["repo"], "174", "--method", "merge"], out=out.append, call=Fake(fx))
    assert line(out, "methods").endswith(
        "classic protection may require linear history, unreadable without admin rights"
    )


# Rules


def test_rule_notes() -> None:
    """Merge queue and unknown rule types become notes."""
    fx = green()
    rules(fx).extend(
        [
            {"type": "merge_queue", "parameters": {}},
            {"type": "update", "ruleset_source": "org/x"},
            {"type": "required_deployments"},
            {"type": "pull_request", "parameters": {}},
        ]
    )
    _, out, _, _ = run(fx)
    assert lines(out, "rules") == [
        "note rules merges go through the merge queue",
        "note rules rule update (ruleset of org/x) not checked: see the github line",
        "note rules rule required_deployments (ruleset of ?) not checked: see the github line",
    ]


def test_method_forbidden_by_rules() -> None:
    """Squash where the rules allow only merge commits blocks, even if GitHub says CLEAN."""
    fx = green()
    rule(fx, "pull_request")["allowed_merge_methods"] = ["merge"]
    status, out, _, _ = run(fx)
    assert status == 1
    assert line(out, "methods") == (
        "BLOCKS methods squash not allowed; allowed: merge (rules allow merge)"
    )


def test_methods_contradicting_rules() -> None:
    """Rules whose merge methods don't overlap allow no merge at all."""
    fx = green()
    rules(fx).extend(
        [
            {"type": "pull_request", "parameters": {"allowed_merge_methods": ["squash"]}},
            {"type": "pull_request", "parameters": {"allowed_merge_methods": ["rebase"]}},
        ]
    )
    _, out, _, _ = run(fx)
    assert line(out, "methods") == (
        "BLOCKS methods squash not allowed; allowed: none (rules allow none)"
    )


def test_merge_commit_with_linear_history() -> None:
    """--method merge under a linear-history rule blocks."""
    fx = signed_open()
    out: list[str] = []
    status = pr_mergeable.main(
        [fx["repo"], "1", "--method", "merge"], out=out.append, call=Fake(fx)
    )
    assert status == 1
    assert line(out, "methods") == (
        "BLOCKS methods merge not allowed; allowed: squash "
        "(rules allow squash; linear history required)"
    )


def test_method_off_in_repository_settings() -> None:
    """A method the repository's settings turn off blocks; unknown settings don't."""
    fx = green()
    fx["answers"]["repo"][0] = {"allow_squash_merge": False}
    _, out, _, _ = run(fx)
    assert line(out, "methods").startswith(
        "BLOCKS methods squash not allowed; allowed: merge, rebase"
    )
    fx = green()
    fx["answers"]["repo"][0] = {}
    del rule(fx, "pull_request")["allowed_merge_methods"]
    _, out, _, _ = run(fx)
    assert line(out, "methods") == "ok methods squash allowed: merge, squash, rebase"


def test_rules_paged() -> None:
    """Rules of all pages count."""
    fx = green()
    page = rules(fx)
    fx["answers"]["rules"][0] = [page[:1], page[1:]]
    _, out, _, _ = run(fx)
    assert line(out, "checks") == "ok checks CI passed: success (required)"


def test_base_with_special_characters() -> None:
    """The base branch name is quoted in REST paths; slashes stay."""
    fx = green()
    pull(fx)["baseRefName"] = "release/1.0#x"
    _, _, _, fake = run(fx)
    paths = [args[-1] for label, args in fake.calls if label in ("rules", "branch", "compare")]
    assert paths[0] == "repos/uniqueg/lloping-llama/rules/branches/release/1.0%23x"
    assert paths[1] == "repos/uniqueg/lloping-llama/branches/release/1.0%23x"
    assert paths[2].startswith("repos/uniqueg/lloping-llama/compare/release/1.0%23x...")


# Failures and usage


def test_not_found() -> None:
    """A PR that doesn't exist: exit 3."""
    fx = green()
    fx["answers"]["pull"][0]["data"]["repository"]["pullRequest"] = None
    status, out, err, _ = run(fx)
    assert status == 3
    assert not out
    assert err == ["pr-mergeable: uniqueg/lloping-llama#174 not found"]


@pytest.mark.parametrize(
    "spoil",
    [
        lambda fx: fx["answers"]["pull"][0].pop("data"),
        lambda fx: fx["answers"]["commits"].__setitem__(0, {"not": "pages"}),
        lambda fx: fx["answers"]["compare"][0].__setitem__("behind_by", "many"),
    ],
)
def test_unexpected_answer(spoil: Callable[[dict[str, Any]], object]) -> None:
    """Answers of an unexpected shape: exit 3.

    Args:
        spoil: Changes one answer.
    """
    fx = green()
    spoil(fx)
    status, _, err, _ = run(fx)
    assert status == 3
    assert err == ["pr-mergeable: unexpected answer from gh"]


@pytest.mark.parametrize("argv", [["owner", "1"], ["o/r", "0"], ["o/r", "x"], ["o/r"]])
def test_usage(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    """Bad arguments exit with 2.

    Args:
        argv: The arguments.
        capsys: pytest's output capture.
    """
    with pytest.raises(SystemExit) as exc:
        pr_mergeable.main(argv, call=Fake(green()))
    assert exc.value.code == 2
    assert "usage: pr-mergeable" in capsys.readouterr().err


def test_main_defaults(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Without arguments, main reads sys.argv and prints errors to stderr.

    Args:
        monkeypatch: pytest's monkeypatch.
        capsys: pytest's output capture.
    """
    fx = green()
    pull(fx)
    fx["answers"]["pull"][0]["data"]["repository"]["pullRequest"] = None
    monkeypatch.setattr(sys, "argv", ["pr-mergeable", "uniqueg/lloping-llama", "174"])
    assert pr_mergeable.main(call=Fake(fx)) == 3
    assert "not found" in capsys.readouterr().err


# End to end, with a gh stub


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a gh stub first on a restricted PATH.

    Args:
        tmp_path: pytest's temporary folder.
        monkeypatch: pytest's monkeypatch.

    Returns:
        The stub's call log.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(STUB.format(python=sys.executable))
    gh.chmod(0o755)
    log = tmp_path / "calls.jsonl"
    fixture = tmp_path / "fixture.json"
    fixture.write_text(json.dumps(behind()))
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("GH_STUB_LOG", str(log))
    monkeypatch.setenv("GH_STUB_FIXTURE", str(fixture))
    return log


def test_entry_point(stub: Path) -> None:
    """bin/pr-mergeable runs gh and prints the report.

    Args:
        stub: The stub's call log.
    """
    result = subprocess.run(
        [sys.executable, str(ENTRY), "uniqueg/lloping-llama", "174"],
        capture_output=True,
        text=True,
        check=False,
        env=dict(os.environ),
    )
    assert result.returncode == 1, result.stderr
    assert "BLOCKS  behind" in result.stdout
    assert result.stdout.endswith(f"#174 at {SHA}: 2 blocking (behind, github)\n")
    calls = [json.loads(c) for c in stub.read_text().splitlines()]
    assert len(calls) == 7
    assert all("--method" not in c and "-X" not in c for c in calls)


def test_gh_success(stub: Path) -> None:
    """The real caller parses gh's JSON.

    Args:
        stub: The stub's call log.
    """
    out: list[str] = []
    assert pr_mergeable.main(["uniqueg/lloping-llama", "174"], out=out.append) == 1
    assert out[-1] == f"uniqueg/lloping-llama#174 at {SHA}: 2 blocking (behind, github)"


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("fail", "pr-mergeable: gh failed: HTTP 404: Not Found"),
        ("fail-silent", "pr-mergeable: gh failed: exit status 4"),
        ("garbage", "pr-mergeable: unexpected answer from gh"),
    ],
)
def test_gh_failures(stub: Path, monkeypatch: pytest.MonkeyPatch, mode: str, message: str) -> None:
    """Failures of gh and non-JSON answers: exit 3 with the message of gh.

    Args:
        stub: The stub's call log.
        monkeypatch: pytest's monkeypatch.
        mode: The stub's failure mode.
        message: The expected error line.
    """
    monkeypatch.setenv("GH_STUB_MODE", mode)
    err: list[str] = []
    assert pr_mergeable.main(["o/r", "1"], err=err.append) == 3
    assert err == [message]


def test_gh_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No gh on PATH: exit 3.

    Args:
        tmp_path: pytest's temporary folder.
        monkeypatch: pytest's monkeypatch.
    """
    monkeypatch.setenv("PATH", str(tmp_path))
    err: list[str] = []
    assert pr_mergeable.main(["o/r", "1"], err=err.append) == 3
    assert err == ["pr-mergeable: gh not found on PATH"]
