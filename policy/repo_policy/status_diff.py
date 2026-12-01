"""Compare a spec with its version at a git ref: what a spec change requires.

For a spec PR: repositories whose status or kinds changed (an elevation, a
demotion, a new repository) and, for every repository, the items that become
required or are no longer required.
"""

from __future__ import annotations

import datetime
import subprocess
from pathlib import Path
from typing import Any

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
    directory = path.resolve().parent
    result = subprocess.run(
        ["git", "-C", str(directory), "show", f"{ref}:./{path.name}"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if result.returncode != 0:
        exists = subprocess.run(
            ["git", "-C", str(directory), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        if exists.returncode == 0:
            return None
        raise ValueError(f"git show {ref}:{path.name} failed: {result.stderr.strip()}")
    return parse_text(result.stdout, SpecSource(f"{path}@{ref}", path=path), today)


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
            [item.id for item in spec.items if spec.applies(item, entry)],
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


def render(changes: list[dict[str, Any]], base: str) -> str:
    """Render a spec diff as Markdown.

    Args:
        changes: The result of :func:`diff`.
        base: The base ref, for the title.

    Returns:
        The Markdown document.
    """
    lines = [f"# Repository policy changes against `{base}`", ""]
    if not changes:
        return "\n".join([*lines, "No repository's requirements change."]) + "\n"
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
    return "\n".join(lines) + "\n"
