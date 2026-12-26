"""The owner's decisions on exceptions, read from the decision records.

An exception counts only with a recorded decision: the spec cites an ID, and
the records say what was asked and whether it was approved. The records are
read from the default branch of a GitHub repository only. A local file or
another branch could be written in passing by whoever wants the exception;
the default branch shows who added a decision, and when. The records may be
private: error messages never quote them or say where they are.
"""

from __future__ import annotations

import datetime
import re
from collections import Counter
from collections.abc import Hashable
from dataclasses import dataclass
from typing import Any

import yaml

from repo_policy.gh import Gh, GhError
from repo_policy.spec import (
    MAX_EXCEPTION_MONTHS,
    PolicyException,
    SpecError,
    add_months,
    normalize_dates,
    parse_date,
    schema_problems,
)

_LOCATION = re.compile(r"gh:(?P<repo>[^/@?#\s]+/[^/@?#\s]+)/(?P<path>[^@?#\s]+)")


class _UniqueKeyLoader(yaml.SafeLoader):
    """A safe loader that refuses duplicate keys, so that no decision is overridden."""

    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Hashable, Any]:  # noqa: ANN401
        """Construct a mapping whose keys are unique.

        Args:
            node: The mapping node.
            deep: Whether to construct nested objects at once.

        Returns:
            The mapping.

        Raises:
            yaml.constructor.ConstructorError: On a duplicate key.
        """
        counts = Counter(key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode))
        for key, count in counts.items():
            if count > 1:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key}", node.start_mark
                )
        return super().construct_mapping(node, deep)


@dataclass(frozen=True)
class Decision:
    """A recorded decision on an exception.

    Attributes:
        question: The question as the owner answered it.
        repos: The repositories it is about.
        items: The policy items it is about.
        approved: Whether the owner approved the exception.
        by: Who decided.
        date: When (ISO).
        source: The records it was read from.
        expires: The last day an exception may cite it (ISO), if limited to
            less than the longest term of an exception.
    """

    question: str
    repos: list[str]
    items: list[str]
    approved: bool
    by: str
    date: str
    source: str
    expires: str | None = None

    def until(self) -> datetime.date:
        """Return the last day an exception may cite the decision.

        Returns:
            The longest term of an exception after the decision's date, or
            ``expires`` if that is earlier.
        """
        longest = add_months(parse_date(self.date), MAX_EXCEPTION_MONTHS)
        return min(longest, parse_date(self.expires)) if self.expires else longest

    def to_json(self) -> dict[str, str]:
        """Return what reports quote of the decision.

        Returns:
            The question, who decided when and until when, and the source.
        """
        return {
            "question": self.question,
            "by": self.by,
            "date": self.date,
            "expires": self.until().isoformat(),
            "source": self.source,
        }


@dataclass(frozen=True)
class Decisions:
    """The decision records.

    Attributes:
        source: Where they were read from.
        records: The decisions, by ID or link.
    """

    source: str
    records: dict[str | None, Decision]


@dataclass(frozen=True)
class Undecided:
    """Why no decision of the owner covers an exception.

    Attributes:
        why: The reason.
        from_records: Whether the reason tells what the (possibly private)
            records say.
    """

    why: str
    from_records: bool = False


def load_decisions(location: str, gh: Gh, today: datetime.date) -> Decisions:
    """Load decision records from a repository's default branch.

    Args:
        location: ``gh:<owner>/<repo>/<path>``.
        gh: The API client.
        today: The date of the run.

    Returns:
        The records.

    Raises:
        SpecError: If the location has another form, or the records can't be
            read or are invalid, e.g. dated in the future.
    """
    match = _LOCATION.fullmatch(location)
    if match is None:
        raise SpecError(
            [
                "decision records must be gh:<owner>/<repo>/<path>, read from the default "
                "branch (no local file, no ref)"
            ]
        )
    try:
        branch = gh.json(f"repos/{match['repo']}")["default_branch"]
        text = gh.raw_file(match["repo"], match["path"], branch)
    except GhError as error:
        # Not chained: the original message may name the place
        status = f"HTTP {error.status}" if error.status else "request failed"
        raise SpecError([f"decision records: can't be read ({status})"]) from None
    if text is None:
        raise SpecError(["decision records: file not found"])
    try:
        data = normalize_dates(yaml.load(text, Loader=_UniqueKeyLoader))  # noqa: S506 (a SafeLoader)
    except Exception as error:  # noqa: BLE001 (PyYAML raises many types on odd tags and nesting)
        mark = getattr(error, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark else ""
        # Not chained: the original message quotes the records
        raise SpecError([f"decision records: invalid YAML or duplicate key{where}"]) from None
    problems = schema_problems(data, "decisions", quote=False)
    if problems:
        raise SpecError([f"decision records: {problem}" for problem in problems])
    records = data["decisions"].items()
    # A mistyped year would let a decision count for too long. One day of
    # slack: where the owner is, it may be tomorrow already.
    latest = today + datetime.timedelta(days=1)
    for number, (_, value) in enumerate(records, start=1):
        if parse_date(value["date"]) > latest:
            raise SpecError([f"decision records: decision #{number} has a date in the future"])
    return Decisions(location, {key: Decision(**value, source=location) for key, value in records})


def names(question: str, name: str) -> bool:
    """Return whether a question names something as a whole token.

    Args:
        question: The question.
        name: A policy item ID or a repository name.

    Returns:
        Whether it occurs (in any case) and isn't part of a longer ID, name
        or path.
    """
    pattern = rf"(?<![\w.-]){re.escape(name)}(?![\w/-]|\.\w)"
    return re.search(pattern, question, re.IGNORECASE) is not None


def decide(
    exception: PolicyException, repo: str, decisions: Decisions | None
) -> Decision | Undecided:
    """Find the owner's decision on an exception.

    Args:
        exception: The exception.
        repo: The repository name.
        decisions: The decision records, or ``None`` if the run has none.

    Returns:
        The decision (approved or not) that answers whether this repository
        is excepted from this item, or why there is none.
    """
    unusable = exception.unusable()
    if unusable:
        return Undecided(unusable)
    cited = exception.decision
    if decisions is None:
        return Undecided(
            f"decision {cited} can't be checked without the decision records (--decisions)"
        )
    decision = decisions.records.get(cited)
    if decision is None:
        return Undecided(f"{cited} isn't in the decision records", from_records=True)
    missing = [f"`{name}`" for name in (exception.item, repo) if not names(decision.question, name)]
    if missing:
        return Undecided(
            f"the question of decision {cited} doesn't name {' and '.join(missing)}",
            from_records=True,
        )
    if exception.item not in decision.items or repo.lower() not in map(str.lower, decision.repos):
        return Undecided(
            f"decision {cited} isn't about `{exception.item}` of `{repo}` (its `items`, `repos`)",
            from_records=True,
        )
    if decision.approved and exception.expires > decision.until():
        return Undecided(
            f"decision {cited} holds until {decision.until()}, the exception until "
            f"{exception.expires}",
            from_records=True,
        )
    return decision
