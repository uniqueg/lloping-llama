"""Compare a spec with its version at a git ref: what a spec change requires.

For a spec PR: repositories whose status or kinds changed (an elevation, a
demotion, a new repository) and, for every repository, the items that become
required or are no longer required. Optionally, how many of the newly required
items are gaps now (public items of public repositories only), so that a spec
PR shows the cost of an elevation.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

from repo_policy.engine import FAILING, NOT_CHECKED, Engine
from repo_policy.files import run_git
from repo_policy.gh import Fetcher, Gh, http_get_json
from repo_policy.spec import Spec, SpecSource, parse_text


def spec_at(path: Path, ref: str, today: datetime.date) -> Spec | None:
    """Load a spec file as it was at a git ref.

    Args:
        path: The spec file in a git working tree.
        ref: The ref, e.g. ``origin/main``.
        today: The date exception terms are measured from.

    Returns:
        The spec, or ``None`` if the file didn't exist at the ref.

    Raises:
        ValueError: If the ref is unknown or git fails otherwise.
        repo_policy.spec.SpecError: If the old spec is invalid.
    """
    if ref.startswith("-"):
        raise ValueError(f"invalid ref {ref}")
    directory = path.resolve().parent
    try:
        run_git(directory, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    except ValueError as error:
        raise ValueError(f"unknown ref {ref}") from error
    try:
        text = run_git(directory, "show", f"{ref}:./{path.name}")
    except ValueError:
        return None  # the ref exists, the file didn't
    return parse_text(text, SpecSource(f"{path}@{ref}", path=path), today)


def _required(spec: Spec | None) -> dict[str, tuple[str, tuple[str, ...], list[str]]]:
    """Return each repository's status, kinds and required items.

    Args:
        spec: The spec, or ``None`` for an empty one.

    Returns:
        Status, kinds and required item IDs, by lower-case repository name.
    """
    if spec is None:
        return {}
    return {
        key: (
            entry.status,
            entry.kinds,
            [item.id for item in spec.checked_items if spec.applies(item, entry)],
        )
        for key, entry in spec.repos.items()
    }


def diff(old: Spec | None, new: Spec) -> list[dict[str, Any]]:
    """Compare two versions of a spec, repository by repository.

    Args:
        old: The base version, or ``None`` if the file is new.
        new: The current version.

    Returns:
        One mapping per repository with a change: ``repo``, ``change``
        (``added``, ``removed``, ``status``, ``kinds`` or ``items``),
        ``status`` and ``kinds`` (before and after), ``required`` (newly
        required item IDs) and ``dropped`` (no longer required).
    """
    before = _required(old)
    after = _required(new)
    names = {key: entry.name for key, entry in new.repos.items()}
    if old is not None:
        names = {key: entry.name for key, entry in old.repos.items()} | names
    changes = []
    for key in sorted(names):
        was = before.get(key)
        now = after.get(key)
        old_items = was[2] if was else []
        new_items = now[2] if now else []
        if was is None:
            change = "added"
        elif now is None:
            change = "removed"
        elif was[0] != now[0]:
            change = "status"
        elif was[1] != now[1]:
            change = "kinds"
        elif old_items != new_items:
            change = "items"
        else:
            continue
        changes.append(
            {
                "repo": names[key],
                "change": change,
                "status": [was[0] if was else None, now[0] if now else None],
                "kinds": [list(was[1]) if was else None, list(now[1]) if now else None],
                "required": [item for item in new_items if item not in old_items],
                "dropped": [item for item in old_items if item not in new_items],
            }
        )
    return changes


def count_gaps(
    changes: list[dict[str, Any]],
    spec: Spec,
    gh: Gh,
    today: datetime.date,
    tier: str = "public",
    fetch: Fetcher = http_get_json,
) -> list[dict[str, Any]]:
    """Count how many of the newly required items are gaps now.

    Checks only the newly required public items of the public repositories
    that have any, with the current spec. Items that public-only output
    leaves out (private items, and every item of a repository that isn't
    public or whose visibility couldn't be read) aren't checked at all and
    are counted as hidden.

    Args:
        changes: The result of :func:`diff`.
        spec: The current version of the spec.
        gh: The API client.
        today: The date of the run.
        tier: The highest tier the run can read (``public`` or ``admin``).
        fetch: The reader of public HTTPS APIs.

    Returns:
        The changes, each with ``gaps`` (gaps and expired exceptions),
        ``not_checked`` and ``hidden`` (counts of newly required items).
    """
    engine = Engine(spec, gh, today, tier=tier, fetch=fetch)
    counted = []
    for change in changes:
        required = set(change["required"])
        results: list[dict[str, Any]] = []
        # Check only what public-only output shows (public new items of public
        # repositories), to save requests; to_json(public_only=True) still decides
        public = {item.id for item in spec.checked_items if item.visibility == "public"} & required
        if public:
            run = engine.run([change["repo"]], items=public, public_repos_only=True)
            results = run.to_json(public_only=True)["results"]
        counted.append(
            change
            | {
                "gaps": sum(result["status"] in FAILING for result in results),
                "not_checked": sum(result["status"] == NOT_CHECKED for result in results),
                "hidden": len(required) - len(results),
            }
        )
    return counted


def _gap_line(change: dict[str, Any]) -> str | None:
    """Render the gap counts of one change.

    Args:
        change: A change with counts (see :func:`count_gaps`).

    Returns:
        The list item, or ``None`` if nothing became required.
    """
    if not change["required"]:
        return None
    extra = []
    if change["not_checked"]:
        extra.append(f"{change['not_checked']} not checked")
    if change["hidden"]:
        extra.append(f"{change['hidden']} not shown")
    suffix = f" ({', '.join(extra)})" if extra else ""
    return f"  - gaps now: {change['gaps']}{suffix}"


def render(changes: list[dict[str, Any]], base: str, counted: bool = False) -> str:
    """Render a spec diff as Markdown.

    Args:
        changes: The result of :func:`diff`, or of :func:`count_gaps`.
        base: The base ref, for the title.
        counted: Whether ``changes`` come from :func:`count_gaps`; then the
            total and each repository's gap counts are rendered too.

    Returns:
        The Markdown document.
    """
    lines = [f"# Repository policy changes against `{base}`", ""]
    if not changes:
        return "\n".join([*lines, "No repository's requirements change."]) + "\n"
    if counted:
        total = sum(change["gaps"] for change in changes)
        lines += [f"Gaps now in newly required items (public items only): {total}", ""]
    for change in changes:
        status = " → ".join(str(value) for value in change["status"])
        kinds = " → ".join(
            ", ".join(value) if value is not None else "None" for value in change["kinds"]
        )
        lines.append(f"- **{change['repo']}** ({change['change']}): status {status}; kinds {kinds}")
        if change["required"]:
            lines.append(f"  - now required: {', '.join(f'`{i}`' for i in change['required'])}")
        if change["dropped"]:
            lines.append(
                f"  - no longer required: {', '.join(f'`{i}`' for i in change['dropped'])}"
            )
        gap_line = _gap_line(change) if counted else None
        if gap_line is not None:
            lines.append(gap_line)
    return "\n".join(lines) + "\n"
