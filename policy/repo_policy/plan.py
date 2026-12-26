"""Turn the results of one repository into an instruction-set skeleton.

The skeleton groups the gaps by fix class, with commands and click paths
filled in, so that the align-repo skill can write the instructions without
judgement on routine items.
"""

from __future__ import annotations

from typing import Any

from repo_policy.engine import EXCEPTED, FAILING, NOT_CHECKED, RESULTS_FORMAT, RESULTS_VERSION
from repo_policy.fixes import fix_text
from repo_policy.report import _details


class ResultsError(Exception):
    """The results file isn't a repo-policy results file of a known version."""


_SECTIONS = (
    ("owner-command", "Commands for the owner"),
    ("ui-only", "Steps in the GitHub UI (no API)"),
    ("agent-pr", "Agent pull requests"),
    ("maintainer", "Product work for the maintainer"),
    ("exception", "Exceptions to decide"),
)


def check_format(data: Any) -> dict[str, Any]:  # noqa: ANN401 (parsed JSON)
    """Check that parsed JSON is a results file this version reads.

    Args:
        data: The parsed JSON.

    Returns:
        The data.

    Raises:
        ResultsError: If it isn't.
    """
    if (
        not isinstance(data, dict)
        or data.get("format") != RESULTS_FORMAT
        or data.get("version") != RESULTS_VERSION
    ):
        raise ResultsError(f"not a {RESULTS_FORMAT} file of version {RESULTS_VERSION}")
    return data


def render_plan(data: dict[str, Any], repo: str) -> str:
    """Render the instruction-set skeleton of one repository.

    Args:
        data: The run's JSON data (``check --format json``).
        repo: The repository name.

    Returns:
        The Markdown skeleton.

    Raises:
        ResultsError: If the results hold nothing for the repository.
    """
    results = [r for r in data["results"] if r["repo"].lower() == repo.lower()]
    if not results and repo.lower() not in {name.lower() for name in data["private_counts"]}:
        raise ResultsError(f"no results for repository {repo}")
    failing = [r for r in results if r["status"] in FAILING]
    lines = [
        f"# Alignment plan: {data['org']}/{repo}",
        "",
        f"From the results of {data['date']} (gate `{data['gate']}`, tier `{data['tier']}`): "
        f"{len(failing)} gaps.",
    ]
    for kind, heading in _SECTIONS:
        group = [r for r in failing if r["fix"].get("class") == kind]
        if not group:
            continue
        lines += ["", f"## {heading}", ""]
        for result in group:
            lines.append(_entry(kind, result))
    unchecked = [r for r in results if r["status"] == NOT_CHECKED]
    if unchecked:
        lines += ["", "## Not checked (run again with the tier named, or fix the cause)", ""]
        lines += [f"- `{r['item']}` {r['title']}: {'; '.join(r['details'])}" for r in unchecked]
    excepted = [r for r in results if r["status"] == EXCEPTED]
    if excepted:
        lines += ["", "## Excepted", ""]
        lines += [f"- `{r['item']}` {r['title']}: {_details(r)}" for r in excepted]
    expiring = [e for e in data["expiring"] if e["repo"].lower() == repo.lower()]
    if expiring:
        lines += ["", "## Expiring within 30 days", ""]
        lines += [f"- {e['kind']} for `{e['item']}`: {e['expires']}" for e in expiring]
    private = data["private_counts"].get(repo) or next(
        (v for k, v in data["private_counts"].items() if k.lower() == repo.lower()), None
    )
    if private:
        lines += [
            "",
            f"{sum(private.values())} private items are left out: plan from the private results.",
        ]
    return "\n".join(lines) + "\n"


def _entry(kind: str, result: dict[str, Any]) -> str:
    """Render one gap of the plan.

    Args:
        kind: The fix class.
        result: The result.

    Returns:
        A Markdown list entry (with a code block for commands).
    """
    fix = result["fix"]
    head = f"- `{result['item']}` {result['title']}: {_details(result)}"
    if fix.get("note"):
        head += f" ({fix['note']})"
    if kind == "owner-command":
        return f"{head}\n\n  ```sh\n  {fix['command']}\n  ```\n"
    if kind == "ui-only":
        return f"{head}. Where: {fix['path']}"
    if kind == "agent-pr":
        return f"{head} ({fix.get('lane', 'full')} lane)"
    if "question" in fix:
        return f"{head}. {fix_text(fix)}"
    return head
