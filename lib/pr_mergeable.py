"""Name every requirement that keeps a pull request from merging.

Run as ``pr-mergeable <owner>/<repo> <n> [--method squash|merge|rebase]``
(``bin/pr-mergeable``). GitHub's refusal of a merge never names the rule that failed ("base
branch policy prohibits the merge"); this command reads the PR, the rules of its base branch,
the repository's merge settings and the state of its checks with read-only ``gh api`` calls
(``GET`` and GraphQL queries, never a mutation) and prints one line per requirement:

- ``state``: the PR is open;
- ``draft``: it is not a draft;
- ``conflicts``: it merges without conflicts (GraphQL ``mergeable``);
- ``threads``: no unresolved review threads, with their authors (GraphQL ``reviewThreads``);
- ``reviews``: the review decision, with the approvals and code-owner reviews the rules require;
- ``checks``: each required check of the base branch's rules (``rules/branches/<base>``) and
  classic branch protection, with its state; checks that aren't required block too while they
  fail or run, because the coding workflow merges only on green CI;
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

Exit status: 0 if nothing blocks, 1 if something blocks or is unknown, 2 on usage errors, 3 if
``gh`` fails or answers something unexpected.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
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
# Most status contexts read; a required check beyond them is reported as missing (a false
# block, never a false ok)
MAX_CONTEXTS = 100

PULL_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      state isDraft mergeable mergeStateStatus reviewDecision baseRefName headRefOid
      commits(last: 1) {
        totalCount
        nodes {
          commit {
            statusCheckRollup {
              contexts(first: MAX_CONTEXTS) {
                pageInfo { hasNextPage }
                nodes {
                  __typename
                  ... on CheckRun {
                    name status conclusion startedAt
                    isRequired(pullRequestNumber: $number)
                    checkSuite { app { databaseId } }
                  }
                  ... on StatusContext { context state isRequired(pullRequestNumber: $number) }
                }
              }
            }
          }
        }
      }
    }
  }
}
""".replace("MAX_CONTEXTS", str(MAX_CONTEXTS))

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

# A function that runs one gh call: a label naming the call (pull, threads, commits, rules,
# branch, repo, compare), then gh's arguments; it returns the parsed JSON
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


def gh(args: Sequence[str]) -> Any:  # noqa: ANN401 (parsed JSON)
    """Run gh and parse its JSON output.

    Args:
        args: The arguments after ``gh``.

    Returns:
        The parsed output.

    Raises:
        Failed: If gh is missing, fails or prints something that isn't JSON.
    """
    try:
        result = subprocess.run(
            ["gh", *args], input="", capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        raise Failed("gh not found on PATH") from None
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


def graphql(query: str, repo: str, number: int, cursor: str | None = None) -> list[str]:
    """Build the gh arguments of a GraphQL query about a PR.

    Args:
        query: The query.
        repo: The repository (``owner/name``).
        number: The PR number.
        cursor: The page cursor, if any.

    Returns:
        The arguments after ``gh``.
    """
    owner, name = repo.split("/")
    args = ["api", "graphql", "-f", f"query={query}", "-f", f"owner={owner}"]
    args += ["-f", f"name={name}", "-F", f"number={number}"]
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
    in the rollup; GitHub judges a check by its newest run. Status contexts come one per name.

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
        rank = (node.get("startedAt") or "", index)
        if key not in newest or rank > newest[key]:
            newest[key] = rank
    return [
        node
        for index, node in enumerate(contexts)
        if node["__typename"] != "CheckRun"
        or newest[(context_name(node), context_app(node))][1] == index
    ]


def check_lines(rules: Rules, contexts: list[Any], truncated: bool) -> list[Line]:
    """Report the required checks, then the checks that aren't required but fail or run.

    A check pinned to an app counts only as a check run of that app; a status context of the
    same name doesn't stand in for it.

    Args:
        rules: What the base branch requires.
        contexts: The head commit's check runs and status contexts.
        truncated: Whether GitHub had more contexts than were read.

    Returns:
        One line per required check, then one per other check that isn't green.
    """
    contexts = latest(contexts)
    required = list(rules.checks)
    for node in contexts:
        name = context_name(node)
        if node.get("isRequired") and not any(n == name for n, _ in required):
            required.append((name, None))
    names = {name for name, _ in required}
    lines: list[Line] = []
    for name, app in required:
        matches = [n for n in contexts if context_name(n) == name]
        if app is not None:
            matches = [n for n in matches if context_app(n) == app]
        if not matches:
            lines.append(Line(BLOCKS, "checks", f"{name}: not reported yet (required)"))
            continue
        states = [check_state(n) for n in matches]
        status = BLOCKS if any(s == BLOCKS for s, _ in states) else OK
        text = ", ".join(sorted({t for _, t in states}))
        lines.append(Line(status, "checks", f"{name}: {text} (required)"))
    if not required:
        lines.append(Line(OK, "checks", "no required checks"))
    for node in contexts:
        name = context_name(node)
        status, text = check_state(node)
        if name not in names and status == BLOCKS:
            reason = f"{name}: {text} (not required; merge only on green CI)"
            lines.append(Line(BLOCKS, "checks", reason))
    if truncated:
        reason = f"only the first {MAX_CONTEXTS} checks were read; check the rest on GitHub"
        lines.append(Line(UNKNOWN, "checks", reason))
    return lines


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


def collect(
    repo: str, number: int, call: Caller = run_gh, method: str = "squash"
) -> tuple[list[Line], str | None]:
    """Read the PR and its base branch's rules, and report every requirement.

    Args:
        repo: The repository (``owner/name``).
        number: The PR number.
        call: The function that runs one gh call.
        method: The merge method to check.

    Returns:
        The report's lines, and the head commit they are about (None for a closed PR).

    Raises:
        Failed: If gh fails or answers something unexpected.
    """
    try:
        pr = call("pull", graphql(PULL_QUERY, repo, number))["data"]["repository"]["pullRequest"]
        if pr is None:
            raise Failed(f"{repo}#{number} not found")
        if pr["state"] != "OPEN":
            return [Line(BLOCKS, "state", f"{pr['state'].lower()}: nothing to merge")], None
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
        heads = pr["commits"]["nodes"]
        rollup = heads[0]["commit"]["statusCheckRollup"] if heads else None
        contexts = rollup["contexts"]["nodes"] if rollup else []
        truncated = bool(rollup and rollup["contexts"]["pageInfo"]["hasNextPage"])

        lines = [Line(OK, "state", "open")]
        lines.append(
            Line(BLOCKS, "draft", "draft: mark it ready")
            if pr["isDraft"]
            else Line(OK, "draft", "not a draft")
        )
        lines.append(conflict_line(pr["mergeable"]))
        lines.append(thread_line(threads, rules.threads))
        lines.append(review_line(pr["reviewDecision"], rules))
        lines += check_lines(rules, contexts, truncated)
        total = int(pr["commits"]["totalCount"])
        lines.append(signature_line(commits, total, rules.signatures))
        lines.append(behind_line(compare, rules.strict, pr["mergeStateStatus"]))
        lines.append(method_line(method, rules, settings))
        lines += [Line(NOTE, "rules", note) for note in rules.notes]
        blocked = any(line.status in (BLOCKS, UNKNOWN) for line in lines)
        lines.append(github_line(pr["mergeStateStatus"], blocked))
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        raise Failed("unexpected answer from gh") from None
    return lines, pr["headRefOid"]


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
    call: Caller = run_gh,
) -> int:
    """Run the command.

    Args:
        argv: Command-line arguments (default: ``sys.argv[1:]``).
        out: Function that prints one output line.
        err: Function that prints one error line (default: to stderr).
        call: The function that runs one gh call.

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
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        lines, head = collect(args.repo, args.number, call, args.method)
    except Failed as exc:
        error(f"{PROG}: {exc}")
        return 3
    for line in lines:
        out(str(line))
    blockers = [line for line in lines if line.status in (BLOCKS, UNKNOWN)]
    where = f"{args.repo}#{args.number}" + (f" at {head}" if head else "")
    if blockers:
        names = ", ".join(dict.fromkeys(line.name for line in blockers))
        out(f"{where}: {len(blockers)} blocking ({names})")
        return 1
    out(f"{where}: nothing blocks the merge (merge only this commit: --match-head-commit)")
    return 0
