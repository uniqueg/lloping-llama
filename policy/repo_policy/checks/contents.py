"""Checks of files: presence and content, Dependabot, ``.dockerignore``."""

from __future__ import annotations

import fnmatch
import posixpath
import re

from repo_policy.checks.base import (
    Context,
    _fmt,
    _join,
    _load_yaml,
)
from repo_policy.files import Files
from repo_policy.spec import Item

# Names a negated ignore pattern must not match (see _reincludes_env)
_ENV_SAMPLES = (".env", ".env.local", ".env.production", ".env.dev")
# Directories where GitHub looks for community health files
_COMMUNITY_DIRS = ("", "docs", ".github")


def check_file(ctx: Context, item: Item) -> list[str]:
    """Check a file's presence and content, or the absence of community files.

    Args:
        ctx: The repository context.
        item: The item; ``check.path`` with optional ``exists`` (default
            true), ``regex``, ``forbid_regex`` and ``yaml_has``; or
            ``absent_github_match`` (names of community health files that
            must not exist where GitHub looks for them).

    Returns:
        The gaps.
    """
    params = item.check
    gaps: list[str] = []
    if "absent_github_match" in params:
        present = _community_matches(ctx.files.tree(), params["absent_github_match"])
        if present:
            gaps.append(f"files that override the org defaults: {_join(present)}")
    if "path" not in params:
        return gaps
    path = params["path"]
    content = ctx.files.read(path)
    if not params.get("exists", True):
        # A tracked file counts even if it can't be read (e.g. a symlink)
        exists = content is not None or path in ctx.files.tree()
        return [*gaps, f"`{path}` present (want absent)"] if exists else gaps
    if content is None:
        return [*gaps, f"`{path}` missing"]
    if "regex" in params and not re.search(params["regex"], content, re.MULTILINE):
        gaps.append(f"`{path}`: no match for `{params['regex']}`")
    if "forbid_regex" in params and re.search(params["forbid_regex"], content, re.MULTILINE):
        gaps.append(f"`{path}`: matches `{params['forbid_regex']}`")
    if "yaml_has" in params:
        data = _load_yaml(content)
        if not isinstance(data, dict):
            gaps.append(f"`{path}`: not a YAML mapping")
        else:
            missing = [key for key in params["yaml_has"] if data.get(key) in (None, "", [], {})]
            if missing:
                gaps.append(f"`{path}`: missing or empty {_join(missing)}")
    return gaps


def _community_matches(tree: list[str], names: list[str]) -> list[str]:
    """Return the files GitHub would take as community health files.

    GitHub looks in the root, ``docs/`` and ``.github/``, for a file with any
    extension, or a folder of that name (e.g. ``ISSUE_TEMPLATE/``); names
    match case-insensitively.

    Args:
        tree: The file paths.
        names: The file names without extension, e.g. ``CONTRIBUTING``.

    Returns:
        The matching paths.
    """
    wanted = {name.lower() for name in names}
    found = []
    for path in tree:
        directory, base = posixpath.split(path)
        if directory in _COMMUNITY_DIRS and base.split(".", 1)[0].lower() in wanted:
            found.append(path)
            continue
        parts = path.split("/")
        for depth in (0, 1):
            if (
                len(parts) > depth + 1
                and "/".join(parts[:depth]) in _COMMUNITY_DIRS
                and parts[depth].lower() in wanted
            ):
                found.append(path)
                break
    return found


def check_dependabot(ctx: Context, item: Item) -> list[str]:
    """Check the Dependabot configuration.

    Args:
        ctx: The repository context.
        item: The item; ``check.path`` with optional ``labels`` (exact, per
            entry), ``forbid_keys`` and ``ecosystems`` (``accept``: names of
            which one needs an entry when ``marker``, a regex on file paths,
            matches a file).

    Returns:
        The gaps.
    """
    params = item.check
    path = params["path"]
    text = ctx.files.read(path)
    if text is None:
        stem, extension = posixpath.splitext(path)
        other = stem + (".yaml" if extension == ".yml" else ".yml")
        return [f"`{path}` missing" + (f" (only `{other}`)" if other in ctx.files.tree() else "")]
    data = _load_yaml(text)
    if not isinstance(data, dict):
        return [f"`{path}`: invalid YAML"]
    updates = [entry for entry in data.get("updates") or [] if isinstance(entry, dict)]
    wrong_labels: list[str] = []
    forbidden: list[str] = []
    for entry in updates:
        where = f"{entry.get('package-ecosystem')} {entry.get('directory', '/')}"
        if "labels" in params and list(entry.get("labels") or ()) != params["labels"]:
            wrong_labels.append(where)
        forbidden += [f"{where}: {key}" for key in params.get("forbid_keys") or [] if key in entry]
    gaps = []
    if wrong_labels:
        gaps.append(
            f"entries with other labels: {_join(wrong_labels)} (want {_fmt(params['labels'])})"
        )
    if forbidden:
        gaps.append(f"entries with forbidden keys: {_join(forbidden)}")
    have = {
        e.get("package-ecosystem") for e in updates if isinstance(e.get("package-ecosystem"), str)
    }
    rules = params.get("ecosystems") or []
    tree = ctx.files.tree() if rules else []
    missing = [
        "/".join(rule["accept"])
        for rule in rules
        if not have & set(rule["accept"]) and any(re.search(rule["marker"], file) for file in tree)
    ]
    if missing:
        gaps.append(f"ecosystems in use without an entry: {_join(missing)}")
    return gaps


def check_dockerignore(ctx: Context, item: Item) -> list[str]:
    """Check that every Dockerfile's context excludes ``.env*`` files.

    If ``<Dockerfile>.dockerignore`` exists, BuildKit uses only that file.
    Otherwise the build context is usually the Dockerfile's directory or one
    of its parents: a ``.dockerignore`` in any of them counts. A file counts
    if it has every pattern of one of the required sets (a leading ``/``
    aside) and no negation re-includes a ``.env*`` file other than
    ``.env.example``.

    Args:
        ctx: The repository context.
        item: The item; ``check.dockerfile`` (regex on file paths) and
            ``required_any`` (alternative pattern sets).

    Returns:
        One gap that lists the uncovered Dockerfiles, or none.
    """
    params = item.check
    marker = re.compile(params["dockerfile"])
    required = [frozenset(alt) for alt in params["required_any"]]
    tree = ctx.files.tree()
    present = set(tree)
    uncovered = []
    for dockerfile in (path for path in tree if marker.search(path)):
        specific = f"{dockerfile}.dockerignore"
        if specific in present:
            candidates = [specific]
        else:
            candidates = []
            directory = posixpath.dirname(dockerfile)
            while directory:
                candidates.append(f"{directory}/.dockerignore")
                directory = posixpath.dirname(directory)
            candidates.append(".dockerignore")
        if not any(c in present and _excludes_env(ctx.files, c, required) for c in candidates):
            uncovered.append(dockerfile)
    if not uncovered:
        return []
    alternatives = " or ".join(
        " + ".join(f"`{pattern}`" for pattern in sorted(alt)) for alt in required
    )
    return [f"`.dockerignore` doesn't exclude `.env*` for {_join(uncovered)} (want {alternatives})"]


def _excludes_env(files: Files, path: str, required: list[frozenset[str]]) -> bool:
    """Return whether an ignore file has one of the required pattern sets.

    Args:
        files: The repository's files.
        path: The ignore file.
        required: The alternative pattern sets.

    Returns:
        Whether every pattern of at least one set is present and no negation
        re-includes a ``.env`` file.
    """
    lines = [
        line.strip()
        for line in (files.read(path) or "").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    patterns = {line.lstrip("/") for line in lines if not line.startswith("!")}
    if not any(alt <= patterns for alt in required):
        return False
    return not any(_reincludes_env(line[1:]) for line in lines if line.startswith("!"))


def _reincludes_env(pattern: str) -> bool:
    """Return whether a negated ignore pattern re-includes ``.env`` files.

    Args:
        pattern: The pattern after the ``!``.

    Returns:
        Whether its last path element can match a ``.env*`` name other than
        ``.env.example``.
    """
    name = pattern.rstrip("/").rsplit("/", 1)[-1].lower()
    if name == ".env.example":
        return False
    return name.startswith(".env") or any(
        fnmatch.fnmatchcase(sample, name) for sample in _ENV_SAMPLES
    )
