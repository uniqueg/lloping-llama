"""The owner's decisions on exceptions, read from the decision records.

An exception counts only with a recorded decision: the spec cites an ID, and
the records say what was asked and whether it was approved. The records are
read from the default branch of a GitHub repository only. A local file or
another branch could be written in passing by whoever wants the exception;
the default branch shows who added a decision, and when.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from repo_policy.gh import Gh, GhError
from repo_policy.spec import (
    PolicyException,
    SpecError,
    normalize_dates,
    read_yaml,
    schema_problems,
)

_LOCATION = re.compile(r"gh:(?P<repo>[^/@?#\s]+/[^/@?#\s]+)/(?P<path>[^@?#\s]+)")


@dataclass(frozen=True)
class Decision:
    """A recorded decision on an exception.

    Attributes:
        question: The question as the owner answered it.
        approved: Whether the owner approved the exception.
        by: Who decided.
        date: When (ISO).
        source: The records it was read from.
    """

    question: str
    approved: bool
    by: str
    date: str
    source: str

    def to_json(self) -> dict[str, str]:
        """Return what reports quote of the decision.

        Returns:
            The question, who decided when, and the source.
        """
        return {
            "question": self.question,
            "by": self.by,
            "date": self.date,
            "source": self.source,
        }


#: The decision records: decisions by ID or link.
Decisions = dict[str | None, Decision]


def load_decisions(location: str, gh: Gh) -> Decisions:
    """Load decision records from a repository's default branch.

    Args:
        location: ``gh:<owner>/<repo>/<path>``.
        gh: The API client.

    Returns:
        The records.

    Raises:
        SpecError: If the location has another form, or the records can't be
            read or are invalid.
    """
    match = _LOCATION.fullmatch(location)
    if match is None:
        raise SpecError(
            [
                f"{location}: decision records must be gh:<owner>/<repo>/<path>, read from the "
                "default branch (no local file, no ref)"
            ]
        )
    try:
        branch = gh.json(f"repos/{match['repo']}")["default_branch"]
        text = gh.raw_file(match["repo"], match["path"], branch)
    except GhError as error:
        raise SpecError([f"{location}: {error.message}"]) from error
    if text is None:
        raise SpecError([f"{location}: not found on {branch}"])
    data = normalize_dates(read_yaml(text, location))
    problems = schema_problems(data, "decisions")
    if problems:
        raise SpecError([f"{location}: {problem}" for problem in problems])
    return {key: Decision(**record, source=location) for key, record in data["decisions"].items()}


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


def decide(exception: PolicyException, repo: str, decisions: Decisions | None) -> Decision | str:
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
        return unusable
    cited = exception.decision
    if decisions is None:
        return f"decision {cited} can't be checked without the decision records (--decisions)"
    decision = decisions.get(cited)
    if decision is None:
        return f"{cited} isn't in the decision records"
    missing = [f"`{name}`" for name in (exception.item, repo) if not names(decision.question, name)]
    if missing:
        return f"the question of decision {cited} doesn't name {' and '.join(missing)}"
    return decision
