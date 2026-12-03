"""Checks of deployment environments and of secret and variable names."""

from __future__ import annotations

from typing import Any

from repo_policy.checks.base import (
    Context,
    _fmt,
    _join,
)
from repo_policy.gh import GhError
from repo_policy.spec import Item


def check_environments(ctx: Context, item: Item) -> list[str]:
    """Check an environment's reviewers, self-review and deployment policy.

    Args:
        ctx: The repository context.
        item: The item; ``check.name``, optional ``reviewers``,
            ``prevent_self_review`` and ``deployment_policy``.

    Returns:
        The gaps.
    """
    params = item.check
    name = params["name"]
    base = f"repos/{ctx.full_name}/environments/{name}"
    try:
        env = ctx.gh.json(base)
    except GhError as error:
        if error.status == 404:
            return [f"environment `{name}` missing"]
        raise
    gaps: list[str] = []
    rule: dict[str, Any] = next(
        (r for r in env.get("protection_rules") or [] if r.get("type") == "required_reviewers"),
        {},
    )
    if "reviewers" in params:
        want = {(r["type"], r.get("login") or r.get("slug")) for r in params["reviewers"]}
        have = {
            (
                r["type"],
                (r.get("reviewer") or {}).get("login") or (r.get("reviewer") or {}).get("slug"),
            )
            for r in rule.get("reviewers") or []
        }
        if have != want:
            gaps.append(
                f"reviewers: {_join(sorted(f'{t} {n}' for t, n in have)) or 'none'}"
                f" (want {_join(sorted(f'{t} {n}' for t, n in want)) or 'none'})"
            )
    if "prevent_self_review" in params:
        actual = bool(rule.get("prevent_self_review", False))
        if actual != params["prevent_self_review"]:
            gaps.append(
                f"prevent_self_review: {_fmt(actual)} (want {_fmt(params['prevent_self_review'])})"
            )
    if "deployment_policy" in params:
        gaps += _deployment_policy(ctx, base, env, params["deployment_policy"])
    return gaps


def _deployment_policy(
    ctx: Context, base: str, env: dict[str, Any], want: dict[str, Any]
) -> list[str]:
    """Compare an environment's deployment branch and tag policy.

    Args:
        ctx: The repository context.
        base: The environment's API path.
        env: The environment object.
        want: ``type`` (``protected_branches``, ``branch`` or ``tag``) and
            ``names`` (patterns, for ``branch`` and ``tag``).

    Returns:
        The gaps.
    """
    policy = env.get("deployment_branch_policy")
    if want["type"] == "protected_branches":
        if not (policy or {}).get("protected_branches"):
            return [f"deployment policy: {_fmt(policy)} (want protected branches)"]
        return []
    if not (policy or {}).get("custom_branch_policies"):
        return [f"deployment policy: {_fmt(policy)} (want custom {want['type']} policies)"]
    entries = ctx.gh.paginate_key(
        f"{base}/deployment-branch-policies?per_page=100", "branch_policies"
    )
    have = {(entry.get("type", "branch"), entry["name"]) for entry in entries}
    wanted = {(want["type"], name) for name in want.get("names") or []}
    if have != wanted:
        return [
            f"deployment policies: {_join(sorted(f'{t} {n}' for t, n in have)) or 'none'}"
            f" (want {_join(sorted(f'{t} {n}' for t, n in wanted))})"
        ]
    return []


def check_names_present(ctx: Context, item: Item) -> list[str]:
    """Check that secret and variable names are visible to the repository.

    Reads names only; the API never returns values.

    Args:
        ctx: The repository context.
        item: The item; ``check.secrets`` and ``variables`` (names),
            optional ``environment``, ``scopes`` (where a name counts:
            ``repo``, ``environment``, ``org``) and ``forbid_repo_secrets``
            (the listed secrets must not be repository secrets).

    Returns:
        The gaps.
    """
    params = item.check
    full = ctx.full_name
    environment = params.get("environment")
    scopes = params.get("scopes") or ["repo", "environment", "org"]
    paths = {
        "repo": "actions/{kind}",
        "org": "actions/organization-{kind}",
        "environment": f"environments/{environment}/{{kind}}",
    }

    def names(scope: str, kind: str) -> set[str]:
        path = paths[scope].format(kind=kind)
        return {e["name"] for e in ctx.gh.paginate_key(f"repos/{full}/{path}?per_page=100", kind)}

    gaps: list[str] = []
    for kind in ("secrets", "variables"):
        wanted = params.get(kind) or []
        if not wanted:
            continue
        visible: set[str] = set()
        for scope in scopes:
            if scope == "environment" and not environment:
                continue
            visible |= names(scope, kind)
        missing = [name for name in wanted if name not in visible]
        if missing:
            gaps.append(f"{kind} missing: {_join(missing)}")
    if params.get("forbid_repo_secrets") and params.get("secrets"):
        repo_level = names("repo", "secrets")
        found = [name for name in params["secrets"] if name in repo_level]
        if found:
            gaps.append(f"repository secrets that should be org secrets: {_join(found)}")
    return gaps
