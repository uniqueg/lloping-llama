"""Name every requirement that keeps a pull request from merging.

Run as ``pr-mergeable <owner>/<repo> <n> [--method squash|merge|rebase] [--wait <minutes>
[--reviewers <login>,...|none]]`` (``bin/pr-mergeable``). GitHub's refusal of a merge never names
the rule that failed ("base branch policy prohibits the merge"); this command reads the PR, the
rules of its base branch, the repository's merge settings and the state of its checks with
read-only ``gh api`` calls (``GET`` and GraphQL queries, never a mutation) and prints one line per
requirement:

- ``state``: the PR is open;
- ``draft``: it is not a draft;
- ``conflicts``: it merges without conflicts (GraphQL ``mergeable``);
- ``threads``: no unresolved review threads, with their authors (GraphQL ``reviewThreads``);
- ``reviews``: the review decision, with the approvals and code-owner reviews the rules require;
- ``checks``: each required check of the base branch's rules (``rules/branches/<base>``) and
  classic branch protection, with its state; checks that aren't required block too while they
  fail or run, because the coding workflow merges only on green CI. All pages of checks are read;
  if a later page can't be, what it may hold is ``UNKNOWN``;
- ``runs``: the head commit's unfinished workflow runs (e.g. a queued duplicate run, or one that
  needs an approval), read only if a required check is missing or GitHub says ``BLOCKED``, while
  no listed check runs; a ``note`` if the login may not read them;
- ``signatures``: the PR's commits are signed (``verification.verified``) where the rules require
  signed commits (where they are required, ``UNKNOWN`` beyond the 250 commits the REST API
  lists: check the rest on GitHub, a rerun won't help);
- ``behind``: how far the head is behind the base (``compare``), and whether the rules require an
  up-to-date branch;
- ``methods``: the merge method (``--method``, default ``squash``) is allowed by the rules (merge
  methods, linear history) and the repository's settings;
- ``github``: GitHub's own verdict (``mergeStateStatus``), which also catches what the lines above
  don't check (e.g. rules only bypass actors may pass).

Each line starts with ``ok``, ``BLOCKS`` or ``UNKNOWN`` (GitHub hasn't computed it yet: run again
in a few seconds); ``note`` lines add facts that don't block (a merge queue, rules this command
doesn't check). The last line sums up, with the head commit checked: merge that commit only
(``gh pr merge --match-head-commit <sha>``).

With ``--wait``, the report comes once CI and the automated reviews are done, waiting can't help
or the time is up; see ``pr_mergeable_wait.py``.

Exit status: 0 if nothing blocks, 1 if something blocks or is unknown, 2 on usage errors, 3 if
``gh`` fails or answers something unexpected; with ``--wait`` also 4 if the time is up while
something is still awaited, and 130 on Ctrl+C.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

PROG = "pr-mergeable"

OK = "ok"
BLOCKS = "BLOCKS"
UNKNOWN = "UNKNOWN"
NOTE = "note"

# Merge methods GitHub offers, with the repository setting that allows each
METHOD_SETTINGS = {
    "merge": "allow_merge_commit",
    "squash": "allow_squash_merge",
    "rebase": "allow_rebase_merge",
}

REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*$")

# Check runs that count as passed (GitHub treats neutral and skipped as success)
PASSED_CONCLUSIONS = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})
# Rule types that a merge into the base doesn't have to pass, or that the lines check
HANDLED_RULES = frozenset(
    {
        "creation",
        "deletion",
        "non_fast_forward",
        "pull_request",
        "required_signatures",
        "required_status_checks",
        "required_linear_history",
        "merge_queue",
    }
)
# A page of the head commit's checks (100 is the most GitHub gives at once)
CONTEXTS = """
                totalCount
                pageInfo { hasNextPage endCursor }
                nodes {
                  __typename
                  ... on CheckRun {
                    id name status conclusion startedAt completedAt
                    isRequired(pullRequestNumber: $number)
                    checkSuite { app { databaseId slug } }
                  }
                  ... on StatusContext {
                    id context state createdAt isRequired(pullRequestNumber: $number)
                  }
                }
"""

PULL_TEMPLATE = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      state isDraft mergeable mergeStateStatus reviewDecision baseRefName headRefOid EXTRA_FIELDS
      commits(last: 1) {
        totalCount
        nodes {
          commit {
            oid
            statusCheckRollup {
              contexts(first: 100) {CONTEXTS}
            }
          }
        }
      }
    }
  }
}
""".replace("CONTEXTS", CONTEXTS)
PULL_QUERY = PULL_TEMPLATE.replace(" EXTRA_FIELDS", "")

# The later pages, of the commit the first page is about (the PR may get a new head meanwhile)
CONTEXTS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $oid: GitObjectID!, $cursor: String!) {
  repository(owner: $owner, name: $name) {
    object(oid: $oid) {
      ... on Commit {
        statusCheckRollup {
          contexts(first: 100, after: $cursor) {CONTEXTS}
        }
      }
    }
  }
}
""".replace("CONTEXTS", CONTEXTS)

THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes { isResolved comments(first: 1) { nodes { author { login } } } }
      }
    }
  }
}
"""

# Most commits the REST API lists for a PR, even with --paginate
MAX_COMMITS = 250

# Most seconds one gh call may take while waiting, so that a hanging one doesn't break the limit
CALL_TIMEOUT = 60.0

# The state of a workflow run that starts only once a maintainer approves it
APPROVAL = "needs approval to run"

# gh's messages when the login may not read something (a rate limit is an HTTP 403 too)
REFUSED_RE = re.compile(r"^(?!.*rate limit).*(HTTP 40[34]|not accessible)", re.I | re.S)

# Why the pages of checks don't add up
CHANGED = "the checks changed meanwhile"

# A function that runs one gh call: a label naming the call (pull, contexts, threads, commits,
# rules, branch, repo, compare, runs, history), then gh's arguments; it returns the parsed JSON
Caller = Callable[[str, list[str]], Any]


class Failed(Exception):
    """gh failed or answered something unexpected; the message says what."""


@dataclass(frozen=True)
class Line:
    """One line of the report.

    Attributes:
        status: ``ok``, ``BLOCKS``, ``UNKNOWN`` or ``note``.
        name: The requirement.
        reason: Why it passes or blocks.
    """

    status: str
    name: str
    reason: str

    def __str__(self) -> str:
        """Format the line for the terminal.

        Returns:
            The status, the requirement and the reason, aligned.
        """
        return f"{self.status:<7} {self.name:<10} {self.reason}"


@dataclass(frozen=True)
class Check:
    """A check of the head commit, or a required one that hasn't reported.

    Attributes:
        name: The check run's name or the status context.
        required: Whether the base branch requires it.
        states: ``ok`` or ``BLOCKS`` and the state text of each run that counts (see
            `check_state`); empty if a required check hasn't reported yet.
    """

    name: str
    required: bool
    states: list[tuple[str, str]]


@dataclass
class Rules:
    """What the base branch's rules and classic protection require.

    Attributes:
        checks: Required checks: name and app ID (None for any app), without duplicates.
        strict: Whether the head must be up to date with the base.
        signatures: Whether commits must be signed.
        threads: Whether review threads must be resolved.
        approvals: Required number of approving reviews.
        code_owners: Whether code owners must approve.
        last_push: Whether someone other than the last pusher must approve.
        merge_methods: The merge methods all rules allow, or None if no rule limits them.
        linear: Whether the rules require linear history (no merge commits).
        classic: Whether classic branch protection is on (its linear-history setting needs
            admin rights to read).
        notes: Facts about the rules that don't block by themselves.
    """

    checks: list[tuple[str, int | None]] = field(default_factory=list)
    strict: bool = False
    signatures: bool = False
    threads: bool = False
    approvals: int = 0
    code_owners: bool = False
    last_push: bool = False
    merge_methods: list[str] | None = None
    linear: bool = False
    classic: bool = False
    notes: list[str] = field(default_factory=list)

    def require(self, name: str, app: int | None) -> None:
        """Add a required check unless it is listed already.

        Args:
            name: The check's name (check run name or status context).
            app: The app that must report it, or None for any app.
        """
        if (name, app) not in self.checks:
            self.checks.append((name, app))


@dataclass(frozen=True)
class Run:
    """A workflow run of the head commit.

    Attributes:
        name: Its workflow.
        number: Its ID (for ``gh run view``).
        state: Its status, or `APPROVAL`.
    """

    name: str
    number: int
    state: str

    @classmethod
    def parse(cls, run: Any) -> Run:  # noqa: ANN401 (parsed JSON)
        """Read a workflow run.

        Args:
            run: The run (REST).

        Returns:
            The run.
        """
        # A run that needs "Approve and run" (e.g. of a fork) is "completed" for GitHub
        state = APPROVAL if run["conclusion"] == "action_required" else run["status"]
        return cls(run["name"] or "unnamed", run["id"], state.replace("_", " "))

    @property
    def needs_person(self) -> bool:
        """Whether it goes on only when a person approves it."""
        return self.state in (APPROVAL, "waiting")

    def __str__(self) -> str:
        """Name the run.

        Returns:
            Its workflow, ID and state.
        """
        return f"{self.name} (run {self.number}): {self.state}"


@dataclass(frozen=True)
class Runs:
    """The head commit's unfinished workflow runs.

    Attributes:
        found: The runs; empty if they weren't needed.
        refused: Whether the login may not read them.
        unread: Why they couldn't be read for now, or an empty string.
    """

    found: list[Run] = field(default_factory=list)
    refused: bool = False
    unread: str = ""


@dataclass(frozen=True)
class Reading:
    """What GitHub answered about a PR.

    Attributes:
        pr: The pullRequest object; the other parts are read only for an open PR.
        threads: The review thread nodes.
        commits: The PR's commits (REST).
        rules: What the base branch requires.
        settings: The repository's settings (REST).
        compare: The comparison of base and head (REST).
        runs: The head commit's unfinished workflow runs if they were needed (see `read_runs`).
    """

    pr: Any
    threads: list[Any] = field(default_factory=list)
    commits: list[Any] = field(default_factory=list)
    rules: Rules = field(default_factory=Rules)
    settings: Any = None
    compare: Any = None
    runs: Runs = field(default_factory=Runs)


@contextmanager
def parsing() -> Iterator[None]:
    """Turn errors from an answer of an unexpected shape into `Failed`.

    Yields:
        Nothing.

    Raises:
        Failed: If the block meets an answer of an unexpected shape.
    """
    try:
        yield
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        raise Failed("unexpected answer from gh") from None


def gh(args: Sequence[str], timeout: float | None = None) -> Any:  # noqa: ANN401 (parsed JSON)
    """Run gh and parse its JSON output.

    Args:
        args: The arguments after ``gh``.
        timeout: Most seconds the call may take (None: no limit).

    Returns:
        The parsed output.

    Raises:
        Failed: If gh is missing, fails or prints something that isn't JSON.
    """
    try:
        result = subprocess.run(
            ["gh", *args], input="", capture_output=True, text=True, check=False, timeout=timeout
        )
    except FileNotFoundError:
        raise Failed("gh not found on PATH") from None
    except subprocess.TimeoutExpired:
        raise Failed(f"gh failed: timed out after {timeout:g} s") from None
    if result.returncode != 0:
        message = result.stderr.strip() or f"exit status {result.returncode}"
        raise Failed(f"gh failed: {message}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        raise Failed("unexpected answer from gh") from None


def run_gh(label: str, args: list[str]) -> Any:  # noqa: ANN401 (parsed JSON)
    """Run one gh call (the default caller).

    Args:
        label: The call's name (unused; tests and recordings key their answers by it).
        args: The arguments after ``gh``.

    Returns:
        The parsed output.
    """
    del label
    return gh(args)


def run_gh_limited(label: str, args: list[str]) -> Any:  # noqa: ANN401 (parsed JSON)
    """Run one gh call that ends after `CALL_TIMEOUT` seconds (the default caller of ``--wait``).

    Args:
        label: The call's name (unused).
        args: The arguments after ``gh``.

    Returns:
        The parsed output.
    """
    del label
    return gh(args, CALL_TIMEOUT)


def graphql(query: str, repo: str, number: int | None, cursor: str | None = None) -> list[str]:
    """Build the gh arguments of a GraphQL query about a repository or a PR.

    Args:
        query: The query.
        repo: The repository (``owner/name``).
        number: The PR number, or None if the query takes none.
        cursor: The page cursor, if any.

    Returns:
        The arguments after ``gh``.
    """
    owner, name = repo.split("/")
    args = ["api", "graphql", "-f", f"query={query}", "-f", f"owner={owner}"]
    args += ["-f", f"name={name}"]
    if number is not None:
        args += ["-F", f"number={number}"]
    if cursor:
        args += ["-f", f"cursor={cursor}"]
    return args


def flatten(pages: Any) -> list[Any]:  # noqa: ANN401 (parsed JSON)
    """Join the pages of a ``gh api --paginate --slurp`` answer.

    Args:
        pages: The answer, a list of pages, each a list of items.

    Returns:
        The items.

    Raises:
        Failed: If the answer isn't a list of lists.
    """
    if not isinstance(pages, list) or not all(isinstance(p, list) for p in pages):
        raise Failed("unexpected answer from gh")
    return [item for page in pages for item in page]


def read_rules(rules: Iterable[Any], branch: Any) -> Rules:  # noqa: ANN401 (parsed JSON)
    """Sum up the base branch's rules and classic protection.

    Args:
        rules: The answer of ``rules/branches/<base>`` (all pages joined).
        branch: The answer of ``branches/<base>``.

    Returns:
        What they require.
    """
    out = Rules()
    for rule in rules:
        kind = rule["type"]
        params = rule.get("parameters") or {}
        if kind == "required_status_checks":
            out.strict = out.strict or bool(params.get("strict_required_status_checks_policy"))
            for check in params.get("required_status_checks") or []:
                out.require(check["context"], check.get("integration_id"))
        elif kind == "required_signatures":
            out.signatures = True
        elif kind == "pull_request":
            out.threads = out.threads or bool(params.get("required_review_thread_resolution"))
            out.approvals = max(
                out.approvals, int(params.get("required_approving_review_count", 0))
            )
            out.code_owners = out.code_owners or bool(params.get("require_code_owner_review"))
            out.last_push = out.last_push or bool(params.get("require_last_push_approval"))
            methods = params.get("allowed_merge_methods")
            if methods:
                known = methods if out.merge_methods is None else out.merge_methods
                out.merge_methods = [m for m in known if m in methods]
        elif kind == "required_linear_history":
            out.linear = True
        elif kind == "merge_queue":
            out.notes.append("merges go through the merge queue")
        if kind not in HANDLED_RULES:
            source = rule.get("ruleset_source", "?")
            out.notes.append(f"rule {kind} (ruleset of {source}) not checked: see the github line")
    protection = (branch or {}).get("protection") or {}
    out.classic = bool(protection.get("enabled"))
    classic = protection.get("required_status_checks") or {}
    if protection.get("enabled") and classic.get("enforcement_level", "off") != "off":
        for check in classic.get("checks") or []:
            out.require(check["context"], check.get("app_id"))
        for context in classic.get("contexts") or []:
            if not any(name == context for name, _ in out.checks):
                out.require(context, None)
    return out


def check_state(node: Any) -> tuple[str, str]:  # noqa: ANN401 (parsed JSON)
    """Give a check's status line and state text.

    Args:
        node: A CheckRun or StatusContext node of the status check rollup.

    Returns:
        ``ok``, ``BLOCKS`` and a lower-case state (``success``, ``failure``, ``pending``, ...).
    """
    if node["__typename"] == "CheckRun":
        if node["status"] != "COMPLETED":
            return BLOCKS, "pending"
        conclusion = (node["conclusion"] or "none").upper()
        return (OK if conclusion in PASSED_CONCLUSIONS else BLOCKS), conclusion.lower()
    state = node["state"].upper()
    if state == "SUCCESS":
        return OK, "success"
    if state in ("PENDING", "EXPECTED"):
        return BLOCKS, "pending"
    return BLOCKS, state.lower()


def context_name(node: Any) -> str:  # noqa: ANN401 (parsed JSON)
    """Give a check's name.

    Args:
        node: A CheckRun or StatusContext node.

    Returns:
        The check run's name or the status context.
    """
    return str(node["name"] if node["__typename"] == "CheckRun" else node["context"])


def context_app(node: Any) -> int | None:  # noqa: ANN401 (parsed JSON)
    """Give the app that reported a check run.

    Args:
        node: A CheckRun or StatusContext node.

    Returns:
        The app's database ID, or None for status contexts and runs without an app.
    """
    if node["__typename"] != "CheckRun":
        return None
    app = (node.get("checkSuite") or {}).get("app") or {}
    value = app.get("databaseId")
    return int(value) if value is not None else None


def latest(contexts: list[Any]) -> list[Any]:
    """Keep only the newest run of each check run (name and app) on the head commit.

    A rerun, or a run that ``cancel-in-progress`` cancelled, leaves older runs of the same check
    in the rollup; GitHub judges a check by its newest run. A queued run without a start time is
    newer than any that started. Status contexts come one per name.

    Args:
        contexts: The head commit's check runs and status contexts.

    Returns:
        The contexts without superseded check runs, in their original order.
    """
    newest: dict[tuple[str, int | None], tuple[str, int]] = {}
    for index, node in enumerate(contexts):
        if node["__typename"] != "CheckRun":
            continue
        key = (context_name(node), context_app(node))
        unstarted = "" if node["status"] == "COMPLETED" else "queued"  # Sorts after any time
        rank = (node.get("startedAt") or unstarted, index)
        if key not in newest or rank > newest[key]:
            newest[key] = rank
    return [
        node
        for index, node in enumerate(contexts)
        if node["__typename"] != "CheckRun"
        or newest[(context_name(node), context_app(node))][1] == index
    ]


def check_results(rules: Rules, contexts: list[Any]) -> list[Check]:
    """Match the head commit's checks with the required ones.

    A check pinned to an app counts only as a check run of that app; a status context of the
    same name doesn't stand in for it.

    Args:
        rules: What the base branch requires.
        contexts: The head commit's check runs and status contexts.

    Returns:
        The required checks, then the others.
    """
    contexts = latest(contexts)
    required = list(rules.checks)
    for node in contexts:
        name = context_name(node)
        if node.get("isRequired") and not any(n == name for n, _ in required):
            required.append((name, None))
    names = {name for name, _ in required}
    checks: list[Check] = []
    for name, app in required:
        matches = [n for n in contexts if context_name(n) == name]
        if app is not None:
            matches = [n for n in matches if context_app(n) == app]
        checks.append(Check(name, True, [check_state(n) for n in matches]))
    checks += [
        Check(context_name(n), False, [check_state(n)])
        for n in contexts
        if context_name(n) not in names
    ]
    return checks


def check_lines(rules: Rules, contexts: list[Any], unread: str) -> list[Line]:
    """Report the required checks, then the checks that aren't required but fail or run.

    Args:
        rules: What the base branch requires.
        contexts: The head commit's check runs and status contexts.
        unread: Why not all contexts were read, or an empty string.

    Returns:
        One line per required check, then one per other check that isn't green.
    """
    checks = check_results(rules, contexts)
    lines: list[Line] = []
    for check in (c for c in checks if c.required):
        if not check.states:
            status, text = BLOCKS, "not reported yet"
            if unread:
                status, text = UNKNOWN, "not among the checks that were read"
            lines.append(Line(status, "checks", f"{check.name}: {text} (required)"))
            continue
        status = BLOCKS if any(s == BLOCKS for s, _ in check.states) else OK
        text = ", ".join(sorted({t for _, t in check.states}))
        lines.append(Line(status, "checks", f"{check.name}: {text} (required)"))
    if not lines:
        lines.append(Line(OK, "checks", "no required checks"))
    for check in (c for c in checks if not c.required):
        status, text = check.states[0]
        if status == BLOCKS:
            reason = f"{check.name}: {text} (not required; merge only on green CI)"
            lines.append(Line(BLOCKS, "checks", reason))
    if unread:
        reason = f"not all were read ({unread}); run again shortly"
        lines.append(Line(UNKNOWN, "checks", reason))
    return lines


def run_lines(runs: Runs) -> list[Line]:
    """Report the unfinished workflow runs, read only while no listed check runs.

    Args:
        runs: The runs, or why they weren't read.

    Returns:
        One line per run, or one that says why they weren't read.
    """
    if runs.refused:
        reason = "this login may not read workflow runs: look for a pending one on GitHub"
        return [Line(NOTE, "runs", reason)]
    if runs.unread:
        return [Line(UNKNOWN, "runs", f"not read ({runs.unread}); run again shortly")]
    return [Line(BLOCKS, "runs", f"{run}, no running check listed") for run in runs.found]


def thread_line(threads: list[Any], required: bool) -> Line:
    """Report the unresolved review threads.

    Open threads block whether or not the rules require resolved threads: the kit's rules
    merge only when no threads are open.

    Args:
        threads: The PR's review thread nodes.
        required: Whether the base branch's rules require resolved threads.

    Returns:
        The line.
    """
    authors: dict[str, int] = {}
    for node in threads:
        if node["isResolved"]:
            continue
        comments = node["comments"]["nodes"]
        who = (comments[0]["author"] or {}).get("login", "ghost") if comments else "ghost"
        authors[who] = authors.get(who, 0) + 1
    rule = "required by the rules" if required else "not required by the rules"
    if not authors:
        return Line(OK, "threads", f"no unresolved review threads ({rule})")
    total = sum(authors.values())
    who = ", ".join(f"{name} ({count})" for name, count in sorted(authors.items()))
    return Line(BLOCKS, "threads", f"{total} unresolved, by {who} ({rule}); see pr-reply --list")


def review_line(decision: str | None, rules: Rules) -> Line:
    """Report the review decision.

    Args:
        decision: GraphQL ``reviewDecision`` (None when no review is required).
        rules: What the base branch requires.

    Returns:
        The line.
    """
    wants = []
    if rules.approvals:
        wants.append(plural(rules.approvals, "approval"))
    if rules.code_owners:
        wants.append("code owners")
    if rules.last_push:
        wants.append("approval after the last push")
    want = f" (rules: {', '.join(wants)})" if wants else ""
    if decision == "APPROVED":
        return Line(OK, "reviews", f"approved{want}")
    if decision == "CHANGES_REQUESTED":
        return Line(BLOCKS, "reviews", f"changes requested{want}")
    if decision == "REVIEW_REQUIRED":
        return Line(BLOCKS, "reviews", f"review required{want}")
    return Line(OK, "reviews", f"no review required{want}")


def plural(count: int, word: str) -> str:
    """Give a count with a noun in singular or plural.

    Args:
        count: The count.
        word: The noun in singular.

    Returns:
        E.g. ``1 commit`` or ``2 commits``.
    """
    return f"{count} {word}{'' if count == 1 else 's'}"


def signature_line(commits: list[Any], total: int, required: bool) -> Line:
    """Report the PR's unsigned commits.

    Args:
        commits: The answer of ``pulls/<n>/commits`` (all pages joined).
        total: The PR's number of commits (GraphQL ``totalCount``).
        required: Whether the base branch's rules require signed commits.

    Returns:
        The line.
    """
    unsigned = [
        c["sha"][:7]
        for c in commits
        if not ((c.get("commit") or {}).get("verification") or {}).get("verified")
    ]
    if required and total > len(commits):
        return Line(
            UNKNOWN,
            "signatures",
            f"only {len(commits)} of {plural(total, 'commit')} readable (the REST API lists at "
            f"most {MAX_COMMITS}); check the rest on GitHub (required by the rules)",
        )
    if not unsigned:
        rule = "required" if required else "not required"
        return Line(OK, "signatures", f"{plural(len(commits), 'commit')}, all verified ({rule})")
    which = f"{len(unsigned)} of {plural(len(commits), 'commit')} not verified: "
    which += ", ".join(unsigned)
    if required:
        return Line(BLOCKS, "signatures", f"{which} (required by the rules)")
    return Line(OK, "signatures", f"{which} (not required)")


def behind_line(compare: Any, strict: bool, merge_state: str) -> Line:  # noqa: ANN401
    """Report how far the head is behind the base.

    Args:
        compare: The answer of ``compare/<base>...<head>``.
        strict: Whether the rules require an up-to-date branch.
        merge_state: GraphQL ``mergeStateStatus``.

    Returns:
        The line.
    """
    behind = int(compare["behind_by"])
    rule = "up to date required" if strict else "up to date not required"
    if behind == 0 and merge_state != "BEHIND":
        return Line(OK, "behind", f"up to date with the base ({rule})")
    if strict or merge_state == "BEHIND":
        return Line(
            BLOCKS,
            "behind",
            f"{plural(behind, 'commit')} behind the base ({rule}); gh pr update-branch, then run "
            "again (it re-triggers automated reviews)",
        )
    return Line(OK, "behind", f"{plural(behind, 'commit')} behind the base ({rule})")


def method_line(method: str, rules: Rules, settings: Any) -> Line:  # noqa: ANN401
    """Report whether the merge method is allowed.

    Args:
        method: The merge method (``merge``, ``squash`` or ``rebase``).
        rules: What the base branch requires.
        settings: The answer of ``repos/<owner>/<repo>`` (``allow_*`` fields may be missing).

    Returns:
        The line.
    """
    allowed = [m for m in METHOD_SETTINGS if settings.get(METHOD_SETTINGS[m]) is not False]
    why = []
    if rules.merge_methods is not None:
        allowed = [m for m in allowed if m in rules.merge_methods]
        why.append("rules allow " + (", ".join(rules.merge_methods) or "none"))
    if rules.linear:
        allowed = [m for m in allowed if m != "merge"]
        why.append("linear history required")
    names = ", ".join(allowed) or "none"
    reason = f"allowed: {names}" + (f" ({'; '.join(why)})" if why else "")
    if rules.classic and method == "merge" and not rules.linear:
        reason += "; classic protection may require linear history, unreadable without admin rights"
    if method in allowed:
        return Line(OK, "methods", f"{method} {reason}")
    return Line(BLOCKS, "methods", f"{method} not allowed; {reason}")


def github_line(merge_state: str, blocked: bool) -> Line:
    """Report GitHub's own verdict.

    Args:
        merge_state: GraphQL ``mergeStateStatus``.
        blocked: Whether an earlier line blocks.

    Returns:
        The line.
    """
    if merge_state in ("CLEAN", "HAS_HOOKS", "UNSTABLE"):
        return Line(OK, "github", merge_state)
    if merge_state == "UNKNOWN":
        return Line(UNKNOWN, "github", "UNKNOWN: GitHub is still computing; run again shortly")
    if merge_state == "BLOCKED" and not blocked:
        return Line(
            BLOCKS,
            "github",
            "BLOCKED for a reason not checked above (e.g. a rule only bypass actors pass, "
            "required deployments, a merge queue)",
        )
    return Line(BLOCKS, "github", merge_state)


def read_threads(repo: str, number: int, call: Caller) -> list[Any]:
    """Read all review threads of a PR, page by page.

    Args:
        repo: The repository (``owner/name``).
        number: The PR number.
        call: The function that runs one gh call.

    Returns:
        The thread nodes.
    """
    threads: list[Any] = []
    cursor: str | None = None
    while True:
        page = call("threads", graphql(THREADS_QUERY, repo, number, cursor))
        connection = page["data"]["repository"]["pullRequest"]["reviewThreads"]
        threads += connection["nodes"]
        if not connection["pageInfo"]["hasNextPage"]:
            return threads
        cursor = connection["pageInfo"]["endCursor"]


def read_contexts(repo: str, number: int, pr: Any, call: Caller) -> None:  # noqa: ANN401
    """Read the later pages of the head commit's checks into the PR.

    If one can't be read, or the pages don't add up to GitHub's total (its cursors are positions,
    so a check may be skipped or come twice when the list changes between two calls), the
    connection's ``unread`` says so: the report is then ``UNKNOWN``, and ``--wait`` tries again.

    Args:
        repo: The repository (``owner/name``).
        number: The PR number.
        pr: The pullRequest object with the first page; it gets the other nodes.
        call: The function that runs one gh call.
    """
    heads = pr["commits"]["nodes"]
    rollup = heads[0]["commit"]["statusCheckRollup"] if heads else None
    if not rollup:
        return
    first = page = rollup["contexts"]
    try:
        with parsing():
            while page["pageInfo"]["hasNextPage"]:
                args = graphql(CONTEXTS_QUERY, repo, number, page["pageInfo"]["endCursor"])
                answer = call("contexts", [*args, "-f", f"oid={heads[0]['commit']['oid']}"])
                page = answer["data"]["repository"]["object"]["statusCheckRollup"]["contexts"]
                first["nodes"] += page["nodes"]
                # An empty page would never end the loop
                if page["totalCount"] != first["totalCount"] or not page["nodes"]:
                    raise Failed(CHANGED)
            if page is not first and len({n["id"] for n in first["nodes"]}) != page["totalCount"]:
                raise Failed(CHANGED)
    except Failed as exc:
        first["unread"] = " ".join(str(exc).split())


def read_runs(repo: str, pr: Any, rules: Rules, call: Caller) -> Runs:  # noqa: ANN401
    """Read the head commit's unfinished workflow runs, if they may explain what blocks.

    That is when a required check is missing or GitHub says ``BLOCKED``, all checks were read and
    none of them runs; otherwise the call is saved. Something else blocks in each of these cases,
    so a failed call can't hide a block.

    Args:
        repo: The repository (``owner/name``).
        pr: The pullRequest object.
        rules: What the base branch requires.
        call: The function that runs one gh call.

    Returns:
        The runs, or why they weren't read.
    """
    contexts, unread = head_contexts(pr)
    checks = check_results(rules, contexts)
    if unread or any(text == "pending" for check in checks for _, text in check.states):
        return Runs()
    if pr["mergeStateStatus"] != "BLOCKED" and all(check.states for check in checks):
        return Runs()
    path = f"repos/{repo}/actions/runs?head_sha={pr['headRefOid']}&per_page=100"
    try:
        with parsing():
            pages = call("runs", ["api", "--paginate", "--slurp", path])
            every = [Run.parse(run) for page in pages for run in page["workflow_runs"]]
    except Failed as exc:
        text = " ".join(str(exc).split())
        return Runs(refused=True) if REFUSED_RE.search(text) else Runs(unread=text)
    return Runs([run for run in every if run.state != "completed"])


def conflict_line(mergeable: str) -> Line:
    """Report merge conflicts.

    Args:
        mergeable: GraphQL ``mergeable`` (``MERGEABLE``, ``CONFLICTING`` or ``UNKNOWN``).

    Returns:
        The line.
    """
    if mergeable == "MERGEABLE":
        return Line(OK, "conflicts", "no merge conflicts")
    if mergeable == "CONFLICTING":
        return Line(BLOCKS, "conflicts", "merge conflicts with the base")
    return Line(UNKNOWN, "conflicts", "not computed yet; run again shortly")


def head_contexts(pr: Any) -> tuple[list[Any], str]:  # noqa: ANN401 (parsed JSON)
    """Give the check runs and status contexts of a PR's head commit.

    Args:
        pr: The pullRequest object.

    Returns:
        The context nodes, and why not all were read (empty: all were, see `read_contexts`).
    """
    heads = pr["commits"]["nodes"]
    rollup = heads[0]["commit"]["statusCheckRollup"] if heads else None
    if not rollup:
        return [], ""
    return rollup["contexts"]["nodes"], rollup["contexts"].get("unread", "")


def read_pull(repo: str, number: int, call: Caller, query: str = PULL_QUERY) -> Any:  # noqa: ANN401
    """Read the PR itself, with one call per 100 checks (one in all if it isn't open).

    Args:
        repo: The repository (``owner/name``).
        number: The PR number.
        call: The function that runs one gh call.
        query: The GraphQL query.

    Returns:
        The pullRequest object.

    Raises:
        Failed: If gh fails, or the PR doesn't exist.
    """
    with parsing():
        pr = call("pull", graphql(query, repo, number))["data"]["repository"]["pullRequest"]
    if pr is None:
        raise Failed(f"{repo}#{number} not found")
    with parsing():
        if pr["state"] == "OPEN":
            read_contexts(repo, number, pr, call)
    return pr


def read(repo: str, number: int, call: Caller, query: str = PULL_QUERY) -> Reading:
    """Read the PR, its base branch's rules and the repository's settings.

    Args:
        repo: The repository (``owner/name``).
        number: The PR number.
        call: The function that runs one gh call.
        query: The GraphQL query for the PR.

    Returns:
        The answers (only the PR itself if it isn't open).

    Raises:
        Failed: If gh fails or answers something unexpected.
    """
    pr = read_pull(repo, number, call, query)
    with parsing():
        if pr["state"] != "OPEN":
            return Reading(pr)
        threads = read_threads(repo, number, call)
        base = quote(pr["baseRefName"], safe="/")
        paged = ["api", "--paginate", "--slurp"]
        commits = flatten(call("commits", [*paged, f"repos/{repo}/pulls/{number}/commits"]))
        rules = read_rules(
            flatten(call("rules", [*paged, f"repos/{repo}/rules/branches/{base}"])),
            call("branch", ["api", f"repos/{repo}/branches/{base}"]),
        )
        settings = call("repo", ["api", f"repos/{repo}"])
        compare = call(
            "compare", ["api", f"repos/{repo}/compare/{base}...{pr['headRefOid']}?per_page=1"]
        )
        runs = read_runs(repo, pr, rules, call)
        return Reading(pr, threads, commits, rules, settings, compare, runs)


def report(reading: Reading, method: str) -> list[Line]:
    """Report every requirement.

    Args:
        reading: What GitHub answered.
        method: The merge method to check.

    Returns:
        The report's lines.

    Raises:
        Failed: If an answer has an unexpected shape.
    """
    pr, rules = reading.pr, reading.rules
    with parsing():
        if pr["state"] != "OPEN":
            return [Line(BLOCKS, "state", f"{pr['state'].lower()}: nothing to merge")]
        lines = [Line(OK, "state", "open")]
        lines.append(
            Line(BLOCKS, "draft", "draft: mark it ready")
            if pr["isDraft"]
            else Line(OK, "draft", "not a draft")
        )
        lines.append(conflict_line(pr["mergeable"]))
        lines.append(thread_line(reading.threads, rules.threads))
        lines.append(review_line(pr["reviewDecision"], rules))
        lines += check_lines(rules, *head_contexts(pr))
        lines += run_lines(reading.runs)
        total = int(pr["commits"]["totalCount"])
        lines.append(signature_line(reading.commits, total, rules.signatures))
        lines.append(behind_line(reading.compare, rules.strict, pr["mergeStateStatus"]))
        lines.append(method_line(method, rules, reading.settings))
        lines += [Line(NOTE, "rules", note) for note in rules.notes]
        lines.append(github_line(pr["mergeStateStatus"], bool(blocking(lines))))
        return lines


def blocking(lines: Iterable[Line]) -> list[Line]:
    """Give the lines that keep the PR from merging.

    Args:
        lines: The report's lines.

    Returns:
        The ``BLOCKS`` and ``UNKNOWN`` lines.
    """
    return [line for line in lines if line.status in (BLOCKS, UNKNOWN)]


def summary(where: str, lines: Iterable[Line]) -> str:
    """Give the report's last line.

    Args:
        where: The PR and its head commit.
        lines: The report's lines.

    Returns:
        The line.
    """
    blockers = blocking(lines)
    if blockers:
        names = ", ".join(dict.fromkeys(line.name for line in blockers))
        return f"{where}: {len(blockers)} blocking ({names})"
    return f"{where}: nothing blocks the merge (merge only this commit: --match-head-commit)"


def place(repo: str, number: int, pr: Any) -> str:  # noqa: ANN401 (parsed JSON)
    """Name the PR and the head commit a report is about.

    Args:
        repo: The repository (``owner/name``).
        number: The PR number.
        pr: The pullRequest object.

    Returns:
        E.g. ``owner/name#1 at <sha>``, without the commit unless the PR is open.
    """
    return f"{repo}#{number}" + (f" at {pr['headRefOid']}" if pr["state"] == "OPEN" else "")


def positive(value: str) -> int:
    """Parse a positive integer argument.

    Args:
        value: The argument.

    Returns:
        The number.

    Raises:
        ArgumentTypeError: If the value isn't a positive integer.
    """
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"not a positive integer: {value}")
    return int(value)


def repository(value: str) -> str:
    """Parse an ``owner/repo`` argument.

    Args:
        value: The argument.

    Returns:
        The repository.

    Raises:
        ArgumentTypeError: If the value isn't ``owner/repo``.
    """
    if not REPO_RE.match(value):
        raise argparse.ArgumentTypeError(f"not <owner>/<repo>: {value}")
    return value


def reviewer_list(value: str) -> list[str]:
    """Parse the ``--reviewers`` argument.

    Args:
        value: Logins separated by commas (a ``[bot]`` suffix is dropped), or ``none``.

    Returns:
        The logins; empty for ``none``.

    Raises:
        ArgumentTypeError: If a login isn't one.
    """
    if value == "none":
        return []
    logins = [login.strip().removesuffix("[bot]") for login in value.split(",")]
    if not all(LOGIN_RE.match(login) for login in logins):
        raise argparse.ArgumentTypeError(f"not a list of logins: {value}")
    return logins


def print_error(line: str) -> None:
    """Print one line to stderr.

    Args:
        line: The line.
    """
    print(line, file=sys.stderr)


def main(
    argv: Sequence[str] | None = None,
    out: Callable[[str], None] = print,
    err: Callable[[str], None] | None = None,
    call: Caller | None = None,
) -> int:
    """Run the command.

    Args:
        argv: Command-line arguments (default: ``sys.argv[1:]``).
        out: Function that prints one output line.
        err: Function that prints one error line (default: to stderr).
        call: The function that runs one gh call (default: `run_gh`, or `run_gh_limited` with
            ``--wait``).

    Returns:
        The exit status (usage errors exit with 2 through argparse).
    """
    error = err or print_error
    parser = argparse.ArgumentParser(prog=PROG, description=__doc__.splitlines()[0])
    parser.add_argument("repo", type=repository, help="<owner>/<repo>")
    parser.add_argument("number", type=positive, help="the PR number")
    parser.add_argument(
        "--method",
        choices=sorted(METHOD_SETTINGS),
        default="squash",
        help="the merge method to check (default: squash)",
    )
    parser.add_argument(
        "--wait",
        type=positive,
        metavar="MINUTES",
        help="report once CI and automated reviews are done or waiting can't help, at the latest "
        "after this time (then exit 4 if something is still awaited)",
    )
    parser.add_argument(
        "--reviewers",
        type=reviewer_list,
        metavar="LOGINS",
        help="with --wait: the automated reviewers to wait for, separated by commas, or none "
        "(default: requested bots and those that reviewed most of the last merged PRs)",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.reviewers is not None and args.wait is None:
        parser.error("--reviewers needs --wait")
    try:
        if args.wait is not None:
            # Imported here: the module builds on this one
            from pr_mergeable_wait import Job, wait

            caller = call or run_gh_limited
            job = Job(args.repo, args.number, args.method, args.wait, args.reviewers, caller)
            return wait(job, out, error)
        reading = read(args.repo, args.number, call or run_gh)
        lines = report(reading, args.method)
    except Failed as exc:
        error(f"{PROG}: {exc}")
        return 3
    for line in lines:
        out(str(line))
    out(summary(place(args.repo, args.number, reading.pr), lines))
    return 1 if blocking(lines) else 0
