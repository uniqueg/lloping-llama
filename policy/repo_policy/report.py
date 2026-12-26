"""Render the JSON form of a run as Markdown or as GitHub Actions annotations.

Renderers take the JSON data of :meth:`repo_policy.engine.Run.to_json`, so a
report made with ``--public-only`` never sees private items.
"""

from __future__ import annotations

from typing import Any

from repo_policy.engine import EXCEPTED, EXPIRED, FAILING, GAP, NA, NOT_CHECKED, OK
from repo_policy.fixes import fix_text

_ORDER = (GAP, EXPIRED, NOT_CHECKED, EXCEPTED, OK, NA)


def cell(text: str) -> str:
    """Escape text for a Markdown table cell.

    Args:
        text: The text.

    Returns:
        The text on one line, with pipes escaped.
    """
    return " ".join(text.split()).replace("|", "\\|")


def _repos(data: dict[str, Any]) -> list[str]:
    """Return the repositories of a run, in result order.

    Args:
        data: The run's JSON data.

    Returns:
        The names, each once; repositories with only private results last.
    """
    names = list(dict.fromkeys(result["repo"] for result in data["results"]))
    return names + [name for name in data["private_counts"] if name not in names]


def _counts(results: list[dict[str, Any]]) -> dict[str, int]:
    """Count results by status.

    Args:
        results: The results.

    Returns:
        The count per status.
    """
    counts: dict[str, int] = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    return counts


def _details(result: dict[str, Any]) -> str:
    """Return the details of a result for one table cell.

    Args:
        result: The result.

    Returns:
        The details, the exception and the note, joined.
    """
    parts = list(result["details"])
    exception = result.get("exception")
    if exception and (result["status"] in (EXCEPTED, EXPIRED) or exception.get("record")):
        decision = f", {exception['decision']}" if exception.get("decision") else ""
        if record := exception.get("record"):
            # Quoted in full, so that a decision nobody made stands out
            decision += (
                f" ({record['by']}, {record['date']}, valid until {record['expires']}, "
                f'"{record["question"]}", {record["source"]})'
            )
        kind = "exception" if result["status"] in (EXCEPTED, EXPIRED) else "claimed exception"
        parts.append(f"{kind} until {exception['expires']}{decision}: {exception['reason']}")
    if result.get("note"):
        parts.append(result["note"])
    return "; ".join(parts)


def render_markdown(data: dict[str, Any]) -> str:
    """Render a run as a Markdown report.

    Args:
        data: The run's JSON data.

    Returns:
        The Markdown document.
    """
    results = data["results"]
    names = _repos(data)
    failing = {r["repo"] for r in results if r["status"] in FAILING}
    lines = [
        f"# Repository policy: {data['org']} ({data['date']})",
        "",
        f"Read-only run over {len(names)} repositories (gate `{data['gate']}`, tier "
        f"`{data['tier']}`, spec `{data['spec']}`); {len(failing)} have gaps.",
        "",
    ]
    if data.get("decisions"):
        lines += [f"Decisions on exceptions: {data['decisions']}.", ""]
    if data["public_only"]:
        lines += [
            "Private items are only counted here; their details are in the private report.",
            "",
        ]
    lines += [
        "| Repository | " + " | ".join(_ORDER) + " |",
        "|---|" + "---|" * len(_ORDER),
    ]
    by_repo = {name: [r for r in results if r["repo"] == name] for name in names}
    for name in names:
        counts = _counts(by_repo[name])
        lines.append(
            f"| {cell(name)} | " + " | ".join(str(counts.get(s, 0)) for s in _ORDER) + " |"
        )
    if data["expiring"]:
        lines += ["", "## Expiring within 30 days", ""]
        lines += [
            f"- {e['repo']}: {e['kind']} for `{e['item']}` expires on {e['expires']} "
            f"({e['days_left']} days)"
            for e in data["expiring"]
        ]
    for name in names:
        lines += ["", f"## {name}", ""]
        shown = sorted(
            (r for r in by_repo[name] if r["status"] not in (OK, NA)),
            key=lambda r: _ORDER.index(r["status"]),
        )
        if shown:
            lines += ["| Item | Status | Details | Fix |", "|---|---|---|---|"]
            lines += [
                f"| `{r['item']}` {cell(r['title'])} | {r['status']} | {cell(_details(r))} "
                f"| {cell(fix_text(r['fix']))} |"
                for r in shown
            ]
        else:
            lines.append("Every checked item is met.")
        private = data["private_counts"].get(name)
        if private:
            total = sum(private.values())
            summary = ", ".join(f"{count} {status}" for status, count in sorted(private.items()))
            lines += ["", f"{total} private items ({summary}): see the private report."]
    return "\n".join(lines) + "\n"


def _escape(text: str) -> str:
    """Escape text for a workflow command.

    Args:
        text: The text.

    Returns:
        The text with ``%``, CR, LF (and ``:``/``,`` in properties) escaped.
    """
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def render_github(data: dict[str, Any]) -> str:
    """Render a run as GitHub Actions annotations.

    Gaps and expired exceptions become errors; items not checked become
    warnings; hidden failing results (``private_counts``) become one error
    without names; a closing notice gives the counts.

    Args:
        data: The run's JSON data.

    Returns:
        One workflow command per line.
    """
    lines = []
    for result in data["results"]:
        if result["status"] in FAILING:
            level = "error"
        elif result["status"] == NOT_CHECKED:
            level = "warning"
        else:
            continue
        title = (
            _escape(f"{result['repo']}: {result['item']}").replace(":", "%3A").replace(",", "%2C")
        )
        lines.append(f"::{level} title={title}::{_escape(_details(result) or result['title'])}")
    hidden: dict[str, int] = {}
    for per_repo in data.get("private_counts", {}).values():
        for status, number in per_repo.items():
            hidden[status] = hidden.get(status, 0) + number
    failing = sum(hidden.get(status, 0) for status in FAILING)
    if failing:
        lines.append(
            f"::error title=repo-policy::{failing} failing results of private items or "
            "non-public repositories are hidden; see a private report (--format md)"
        )
    counts = _counts(data["results"])
    summary = ", ".join(f"{counts.get(status, 0)} {status}" for status in _ORDER)
    if hidden:
        summary += f"; {sum(hidden.values())} hidden"
    if data.get("decisions"):
        summary += f"; decisions on exceptions: {data['decisions']}"
    lines.append(f"::notice title=repo-policy::{_escape(summary)}")
    return "\n".join(lines) + "\n"
