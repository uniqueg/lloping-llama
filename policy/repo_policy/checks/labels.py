"""Checks of the repository's labels and of the labels on open issues."""

from __future__ import annotations

from typing import Any

from repo_policy.checks.base import (
    Context,
    NotChecked,
    _join,
    _load_yaml,
)
from repo_policy.gh import GhError
from repo_policy.spec import Item


def _org_labels(ctx: Context, source: dict[str, str], sets: list[str]) -> dict[str, Any]:
    """Read a labels source (cached for the run).

    Args:
        ctx: The repository context.
        source: ``repo``, ``path`` and ``ref`` of the YAML file.
        sets: The keys of the label lists to require.

    Returns:
        ``repositories`` (lower-case names), ``labels`` (name, colour,
        description) and ``where`` (for messages).

    Raises:
        NotChecked: If the source is missing or malformed.
    """
    where = f"{source['repo']}:{source['path']}"
    key = f"labels:{where}@{source['ref']}:{','.join(sets)}"
    if key in ctx.cache:
        cached: dict[str, Any] = ctx.cache[key]
        return cached
    text = ctx.gh.raw_file(source["repo"], source["path"], source["ref"])
    if text is None:
        raise NotChecked(f"{where}: not found")
    data = _load_yaml(text)
    if not isinstance(data, dict):
        raise NotChecked(f"{where}: not a YAML mapping")
    labels = []
    for set_name in sets:
        entries = data.get(set_name)
        if not isinstance(entries, list):
            raise NotChecked(f"{where}: {set_name}: expected a list")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                raise NotChecked(f"{where}: {set_name}: entry without a name")
            labels.append(
                (
                    entry["name"],
                    str(entry.get("color", "")).lower().lstrip("#"),
                    str(entry.get("description") or ""),
                )
            )
    parsed = {
        "repositories": {str(name).lower() for name in data.get("repositories") or []},
        "labels": labels,
        "where": where,
    }
    ctx.cache[key] = parsed
    return parsed


def check_labels(ctx: Context, item: Item) -> list[str]:
    """Check the repository's labels against a labels source.

    Args:
        ctx: The repository context.
        item: The item; ``check.source``, ``sets``, optional
            ``require_listed`` (the source's ``repositories`` lists the
            repository) and ``forbid_strays`` (default true).

    Returns:
        The gaps: not listed, missing, differing and stray labels.
    """
    params = item.check
    org = _org_labels(ctx, params["source"], params["sets"])
    where = org["where"]
    gaps = []
    name = ctx.full_name.split("/", 1)[1]
    if params.get("require_listed") and name.lower() not in org["repositories"]:
        gaps.append(f"not listed in `repositories` of {where}")
    actual = {
        entry["name"].lower(): entry
        for entry in ctx.gh.paginate(f"repos/{ctx.full_name}/labels?per_page=100")
    }
    wanted = {label[0].lower(): label for label in org["labels"]}
    missing = [label[0] for key, label in wanted.items() if key not in actual]
    differ = []
    for key, (label_name, color, description) in wanted.items():
        entry = actual.get(key)
        if entry is not None and (
            entry["name"] != label_name
            or str(entry.get("color", "")).lower() != color
            or (entry.get("description") or "") != description
        ):
            differ.append(label_name)
    strays = sorted(entry["name"] for key, entry in actual.items() if key not in wanted)
    if missing:
        gaps.append(f"labels missing ({len(missing)}): {_join(missing)}")
    if differ:
        gaps.append(
            f"labels differ in case, colour or description ({len(differ)}): {_join(differ)}"
        )
    if strays and params.get("forbid_strays", True):
        gaps.append(f"stray labels ({len(strays)}): {_join(strays)}")
    return gaps


def check_issue_labels(ctx: Context, item: Item) -> list[str]:
    """Check that every open issue has one label of each required prefix.

    Args:
        ctx: The repository context.
        item: The item; ``check.required_prefixes``.

    Returns:
        One gap listing the issues that lack a label, or none.
    """
    prefixes = item.check["required_prefixes"]
    try:
        issues = ctx.gh.paginate(f"repos/{ctx.full_name}/issues?state=open&per_page=100")
    except GhError as error:
        if error.status == 410:  # issues are disabled
            return []
        raise
    lacking = [
        f"#{issue['number']}"
        for issue in issues
        if "pull_request" not in issue
        and not all(
            any(label["name"].startswith(prefix) for label in issue.get("labels", []))
            for prefix in prefixes
        )
    ]
    if not lacking:
        return []
    return [
        f"open issues without a {' / '.join(prefixes)} label ({len(lacking)}): {_join(lacking)}"
    ]
