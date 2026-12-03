"""What every check shares: the context, ``NotChecked`` and the helpers."""

from __future__ import annotations

import datetime
import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import yaml

from repo_policy.files import Files
from repo_policy.gh import Fetcher, Gh, GhError
from repo_policy.spec import Item, RepoEntry, Spec

_LIST_LIMIT = 8
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


class NotChecked(Exception):
    """A check couldn't decide; the result is ``not-checked``, never ``ok``."""


@dataclass
class Context:
    """What the checks of one repository read.

    Attributes:
        gh: The API client.
        spec: The spec.
        entry: The repository's spec entry.
        full_name: The repository as ``<owner>/<repo>``.
        files: Its files (API at the default branch, or a local clone).
        fetch: The reader of public HTTPS APIs.
        today: The date of the run (for confirmations).
        cache: Data shared by all repositories of a run (e.g. label sources).
    """

    gh: Gh
    spec: Spec
    entry: RepoEntry
    full_name: str
    files: Files
    fetch: Fetcher
    today: datetime.date
    cache: dict[str, Any] = field(default_factory=dict)
    _repo_data: dict[str, Any] | None = None

    def repo_data(self) -> dict[str, Any]:
        """Return ``GET repos/<owner>/<repo>`` (cached).

        Returns:
            The repository object.

        Raises:
            GhError: If the request fails or the response isn't an object.
        """
        if self._repo_data is None:
            path = f"repos/{self.full_name}"
            data = self.gh.json(path)
            if not isinstance(data, dict):
                raise GhError(path, None, "not a repository object")
            self._repo_data = data
        return self._repo_data

    @property
    def default_branch(self) -> str:
        """The repository's default branch."""
        return str(self.repo_data().get("default_branch") or "main")

    def fill(self, template: str) -> str:
        """Fill the placeholders of a template; unknown ones stay as they are.

        Known: ``{repo}`` (``<owner>/<repo>``), ``{owner}``, ``{repo_name}``,
        ``{org}``, ``{default_branch}`` and the repository's ``vars``.

        Args:
            template: The template.

        Returns:
            The filled text.
        """
        owner, name = self.full_name.split("/", 1)
        values: dict[str, str] = {
            "repo": self.full_name,
            "owner": owner,
            "repo_name": name,
            "org": self.spec.org,
            **self.entry.vars,
        }

        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key == "default_branch":
                return self.default_branch
            return values.get(key, match.group(0))

        return _PLACEHOLDER.sub(replace, template)


Check = Callable[[Context, Item], list[str]]


def _join(values: Iterable[str]) -> str:
    """Join values for one line, shortened to a few.

    Args:
        values: The values.

    Returns:
        The joined values, with a count of the omitted ones.
    """
    items = list(values)
    shown = ", ".join(items[:_LIST_LIMIT])
    if len(items) > _LIST_LIMIT:
        shown += f" (+{len(items) - _LIST_LIMIT} more)"
    return shown


def _fmt(value: Any) -> str:  # noqa: ANN401 (any JSON value)
    """Format a value as JSON, e.g. ``true`` or ``"PR_TITLE"``.

    Args:
        value: The value.

    Returns:
        The JSON text.
    """
    return json.dumps(value, sort_keys=True)


def subset_mismatches(expected: Any, actual: Any, where: str = "") -> list[str]:  # noqa: ANN401
    """Compare a value with an expected subset.

    Mappings match if every expected key matches; lists match if every
    expected element matches some actual element, and an expected empty list
    only matches an empty list; other values must be equal.

    Args:
        expected: The expected subset.
        actual: The actual value.
        where: The location, for messages.

    Returns:
        One line per mismatch; empty if ``actual`` contains ``expected``.
    """
    here = where or "response"
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [f"{here}: {_fmt(actual)} (want an object)"]
        found = []
        for key, value in expected.items():
            path = f"{where}.{key}" if where else str(key)
            if key not in actual:
                found.append(f"{path}: missing (want {_fmt(value)})")
            else:
                found += subset_mismatches(value, actual[key], path)
        return found
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return [f"{here}: {_fmt(actual)} (want a list)"]
        if not expected and actual:
            return [f"{here}: {_fmt(actual)} (want [])"]
        return [
            f"{here}: no element matches {_fmt(value)}"
            for value in expected
            if not any(not subset_mismatches(value, candidate) for candidate in actual)
        ]
    if expected != actual:
        return [f"{here}: {_fmt(actual)} (want {_fmt(expected)})"]
    return []


def _load_yaml(text: str) -> Any:  # noqa: ANN401 (parsed YAML)
    """Parse YAML, returning ``None`` if it is invalid.

    Args:
        text: The YAML text.

    Returns:
        The parsed value, or ``None``.
    """
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        return None
