"""Checks of the built-in release items: readiness and the first release's dry run."""

from __future__ import annotations

import fnmatch
import re
import urllib.parse

from repo_policy.checks.base import Context, NotChecked
from repo_policy.gh import GhError
from repo_policy.spec import Item

_RUN_LINK = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/actions/runs/(\d+)\b", re.ASCII)


def _immutable(ctx: Context) -> bool | None:
    """Return whether a repository's releases are immutable.

    Args:
        ctx: The repository context.

    Returns:
        The setting, or ``None`` if the caller can't read it.
    """
    try:
        return bool(ctx.gh.json(f"repos/{ctx.full_name}/immutable-releases")["enabled"])
    except GhError as error:
        # 404 means off, or hidden from a caller who isn't an admin
        admin = ctx.repo_data().get("permissions", {}).get("admin")
        return False if error.status == 404 and admin else None


def check_release_readiness(ctx: Context, item: Item) -> list[str]:
    """Check that immutable releases come with a release workflow and environment.

    Args:
        ctx: The repository context.
        item: The item (without parameters; the spec's ``release`` names the
            workflow and the environment).

    Returns:
        One gap per missing part, if immutable releases are on.

    Raises:
        NotChecked: If a part is missing and the setting can't be read.
    """
    release = ctx.spec.release
    missing = []
    if ctx.files.read(release.workflow) is None:
        missing.append(f"the workflow `{release.workflow}` is missing")
    try:
        ctx.gh.json(f"repos/{ctx.full_name}/environments/{release.environment}")
    except GhError as error:
        if error.status != 404:
            raise
        missing.append(f"the environment `{release.environment}` is missing")
    if not missing:
        return []
    immutable = _immutable(ctx)
    if immutable is None:
        raise NotChecked(
            "can't tell whether immutable releases are on (needs admin access), and "
            + " and ".join(missing)
        )
    return [f"immutable releases are on, but {part}" for part in missing] if immutable else []


def check_first_release(ctx: Context, item: Item) -> list[str]:
    """Check that a repository's first release was dry-run in a fork.

    Args:
        ctx: The repository context.
        item: The item; its confirmation links the workflow run of the fork.

    Returns:
        A gap while nothing is published and no such run is recorded.
    """
    releases = ctx.gh.json(f"repos/{ctx.full_name}/releases?per_page=100")
    if any(not release["draft"] for release in releases):
        return []
    confirmation = ctx.entry.confirmations.get(item.id)
    if confirmation is None:
        return ["nothing is released yet, and no first-release dry run recorded"]
    if confirmation.expires < ctx.today:
        return [f"the record of the first-release dry run expired on {confirmation.expires}"]
    link = _RUN_LINK.search(confirmation.evidence)
    if link is None:
        return ["the evidence of the first-release dry run isn't a link to a workflow run"]
    problems = _run_problems(ctx, link[1], link[2])
    if not problems:
        return []
    return [f"the recorded dry run {link[0]} doesn't count: {'; '.join(problems)}"]


def _tag_commit(ctx: Context, repo: str, tag: str) -> str | None:
    """Return the commit of a tag (a run names tags and branches alike).

    Args:
        ctx: The repository context, for its API client.
        repo: The repository as ``<owner>/<repo>``.
        tag: The tag name.

    Returns:
        The SHA, or ``None`` if there is no such tag.
    """
    try:
        target = ctx.gh.json(f"repos/{repo}/git/ref/tags/{urllib.parse.quote(tag)}")["object"]
    except GhError as error:
        if error.status != 404:
            raise
        return None
    if target["type"] == "tag":  # annotated
        target = ctx.gh.json(f"repos/{repo}/git/tags/{target['sha']}")["object"]
    return str(target["sha"])


def _run_problems(ctx: Context, fork: str, run_id: str) -> list[str]:
    """Check that a workflow run is a successful dry run of the release.

    Args:
        ctx: The repository context.
        fork: The repository of the run.
        run_id: The run's ID.

    Returns:
        What is wrong with it.
    """
    release = ctx.spec.release
    try:
        run = ctx.gh.json(f"repos/{fork}/actions/runs/{run_id}")
        origin = ctx.gh.json(f"repos/{fork}")
    except GhError as error:
        if error.status == 404:
            return ["not found"]
        raise
    problems = []
    # A repository can itself be a fork: `source` is the root of the network
    origins = {(origin.get(key) or {}).get("full_name", "").lower() for key in ("parent", "source")}
    if ctx.full_name.lower() not in origins:
        problems.append(f"`{fork}` isn't a fork of `{ctx.full_name}`")
    path = run["path"].split("@")[0]
    if path != release.workflow:
        problems.append(f"it ran `{path}` (want `{release.workflow}`)")
    if run["event"] != "push":
        problems.append("it wasn't started by a pushed tag")
    tag = run["head_branch"] or ""
    if not fnmatch.fnmatchcase(tag, release.tag_pattern):
        problems.append(f"it ran on `{tag}`, which isn't a tag like `{release.tag_pattern}`")
    elif (commit := _tag_commit(ctx, fork, tag)) is None or commit != run["head_sha"]:
        problems.append(
            f"`{fork}` has no tag `{tag}` on the run's commit (keep the test tag until the first "
            "release)"
        )
    if run["conclusion"] != "success":
        problems.append(f"its conclusion is {run['conclusion']} (want success)")
    return problems
