"""Checks of the branching model and the rulesets."""

from __future__ import annotations

import fnmatch
import json
from typing import Any

from repo_policy.checks.base import (
    Context,
    NotChecked,
    _join,
    subset_mismatches,
)
from repo_policy.spec import Item

# Fields of a ruleset that describe the object, not the policy
_RULESET_META = (
    "id",
    "source",
    "source_type",
    "node_id",
    "_links",
    "created_at",
    "updated_at",
    "current_user_can_bypass",
)


def check_branches(ctx: Context, item: Item) -> list[str]:
    """Check the branching model: which branches exist and which is default.

    Args:
        ctx: The repository context.
        item: The item; ``check.models`` (alternatives), optional
            ``before_first_release`` (an extra model while no release tag
            exists) and ``release_tag_pattern`` (default ``v*``).

    Returns:
        One gap that lists why each model doesn't match, or none.
    """
    params = item.check
    full = ctx.full_name
    names = {entry["name"] for entry in ctx.gh.paginate(f"repos/{full}/branches?per_page=100")}
    default = ctx.default_branch
    models = list(params["models"])
    if "before_first_release" in params:
        pattern = params.get("release_tag_pattern", "v*")
        tags = ctx.gh.paginate(f"repos/{full}/tags?per_page=100")
        if not any(fnmatch.fnmatchcase(tag["name"], pattern) for tag in tags):
            models.append(params["before_first_release"])
    reasons = []
    for index, model in enumerate(models, start=1):
        problems = [f"no `{b}`" for b in model["branches"] if b not in names]
        if default != model["default"]:
            problems.append(f"default `{default}` (want `{model['default']}`)")
        problems += [f"`{b}` exists" for b in model.get("absent") or [] if b in names]
        if not problems:
            for pair in model.get("ancestors") or []:
                compare = ctx.gh.json(f"repos/{full}/compare/{pair['branch']}...{pair['of']}")
                if compare.get("status") not in ("ahead", "identical"):
                    problems.append(f"`{pair['branch']}` is not an ancestor of `{pair['of']}`")
        if not problems:
            return []
        reasons.append(f"model {index} ({', '.join(model['branches'])}): {'; '.join(problems)}")
    return ["no branching model matches: " + " | ".join(reasons)]


def _ruleset_reference(ctx: Context, name: str, path: str) -> dict[str, Any]:
    """Read a reference ruleset next to the spec.

    Args:
        ctx: The repository context.
        name: The ruleset name.
        path: The reference file, relative to the spec file.

    Returns:
        The reference, without the fields that describe the object.

    Raises:
        NotChecked: If the file is missing or not a JSON object.
    """
    key = f"ruleset-reference:{path}"
    if key not in ctx.cache:
        try:
            text = ctx.spec.source.read_relative(path)
            data = json.loads(text) if text is not None else None
        except (ValueError, OSError) as error:
            raise NotChecked(f"reference of `{name}` ({path}): {error}") from error
        if not isinstance(data, dict):
            raise NotChecked(f"reference of `{name}` ({path}): missing or not a JSON object")
        ctx.cache[key] = data
    reference: dict[str, Any] = ctx.cache[key]
    return {key: value for key, value in reference.items() if key not in _RULESET_META}


def check_rulesets(ctx: Context, item: Item) -> list[str]:
    """Check ruleset names, their content against references, and required checks.

    Args:
        ctx: The repository context.
        item: The item; ``check.by_default_branch`` (expected names by
            default branch), ``reference`` (reference file per name),
            ``compare_bypass`` and ``required_checks`` (the exact set on the
            default branch).

    Returns:
        The gaps.
    """
    params = item.check
    full = ctx.full_name
    branch = ctx.default_branch
    gaps: list[str] = []
    unchecked: list[str] = []
    rulesets = {
        entry["name"]: entry
        for entry in ctx.gh.paginate(f"repos/{full}/rulesets?includes_parents=true&per_page=100")
    }
    if "by_default_branch" in params:
        expected = params["by_default_branch"].get(branch)
        if expected is None:
            gaps.append(
                f"no expected rulesets for default branch `{branch}` "
                f"(known: {_join(sorted(params['by_default_branch']))})"
            )
        else:
            missing = [name for name in expected if name not in rulesets]
            if missing:
                gaps.append(f"rulesets missing: {_join(missing)}")
    for name, path in (params.get("reference") or {}).items():
        if name not in rulesets:
            continue
        reference = _ruleset_reference(ctx, name, path)
        want_bypass = reference.pop("bypass_actors", [])
        actual = ctx.gh.json(f"repos/{full}/rulesets/{rulesets[name]['id']}")
        gaps += [f"ruleset `{name}`: {line}" for line in subset_mismatches(reference, actual)]
        if params.get("compare_bypass"):
            if "bypass_actors" not in actual:
                unchecked.append(f"ruleset `{name}`: no bypass actors in the response (admin?)")
                continue
            # Exactly these actors: a subset would let extra bypasses pass
            have, want = _actors(actual.get("bypass_actors")), _actors(want_bypass)
            if have != want:
                gaps.append(
                    f"ruleset `{name}`: bypass actors {_join(have) or 'none'}"
                    f" (want {_join(want) or 'none'})"
                )
    if "required_checks" in params:
        wanted = {(c["context"], c.get("integration_id")) for c in params["required_checks"]}
        found: set[tuple[str, int | None]] = set()
        for rule in ctx.gh.paginate(f"repos/{full}/rules/branches/{branch}?per_page=100"):
            if rule.get("type") != "required_status_checks":
                continue
            for check in rule.get("parameters", {}).get("required_status_checks", []):
                found.add((check["context"], check.get("integration_id")))
        if found != wanted:
            gaps.append(
                f"required checks on `{branch}`: "
                f"{_join(sorted(map(_check_label, found))) or 'none'}"
                f" (want {_join(sorted(map(_check_label, wanted)))})"
            )
    if unchecked and not gaps:
        raise NotChecked("; ".join(unchecked))
    return [*gaps, *(f"not checked: {line}" for line in unchecked)]


def _actors(actors: Any) -> list[str]:  # noqa: ANN401 (JSON from the API or a file)
    """Normalize ruleset bypass actors for comparison.

    Args:
        actors: The ``bypass_actors`` list, or ``None``.

    Returns:
        ``<type> <id> (<mode>)`` per actor, sorted.
    """
    return sorted(
        f"{a.get('actor_type')} {a.get('actor_id')} ({a.get('bypass_mode', 'always')})"
        for a in actors or []
    )


def _check_label(check: tuple[str, int | None]) -> str:
    """Format a required check.

    Args:
        check: The context and the app ID.

    Returns:
        The context, with the app ID if set.
    """
    context, integration = check
    return f"`{context}`" if integration is None else f"`{context}` (app {integration})"
