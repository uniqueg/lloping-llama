"""Load and validate a policy spec.

A spec is YAML. Loading checks it against the JSON Schema in ``schema/``,
then against the rules a schema can't express (unique IDs, known statuses and
kinds, exception terms, valid regular expressions, no credentials). Loading
fails with :class:`SpecError` that lists every problem, so a check never runs
against half a spec.
"""

from __future__ import annotations

import calendar
import datetime
import json
import re
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path, PurePosixPath
from typing import Any

import jsonschema
import yaml

from repo_policy.gh import Gh, GhError

#: Statuses every spec has besides its lifecycle levels.
BUILTIN_STATUSES = ("dormant", "archived")
#: Tiers, from the least to the most credential.
TIERS = ("files", "public", "admin")
#: Longest term of an exception, in months.
MAX_EXCEPTION_MONTHS = 6
#: Built-in release items, in every run without being in the spec.
READINESS = "release.readiness"
DRY_RUN = "release.dry-run"
#: Days before expiry from which an exception is listed as expiring.
EXPIRING_DAYS = 30

# Credentials must never appear in a (public) spec: GitHub tokens, private
# keys, AWS keys, Slack tokens
_CREDENTIAL = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,})"
)
# A decision ID (letters, then a number: D-1, d129) or a link; anything else
# is free text and never identifies a decision
_DECISION = re.compile(r"[A-Za-z]+-?[0-9]+|https://\S+", re.ASCII)
_GH_SOURCE = re.compile(r"^gh:(?P<repo>[^/@]+/[^/@]+)/(?P<path>[^@]+)@(?P<ref>.+)$")


class SpecError(Exception):
    """The spec is invalid.

    Attributes:
        problems: One line per problem.
    """

    def __init__(self, problems: list[str]) -> None:
        """Initialize the error.

        Args:
            problems: One line per problem.
        """
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class PolicyException:
    """A recorded exception of one repository from one item.

    Attributes:
        item: The item ID.
        reason: Why the repository doesn't meet the item.
        decision: The decision ID or link, if any.
        expires: The last day the exception holds.
    """

    item: str
    reason: str
    decision: str | None
    expires: datetime.date

    def unusable(self) -> str | None:
        """Return why the exception can't refer to a decision.

        Returns:
            The reason, or ``None`` if it cites a decision ID or link.
        """
        if self.decision is None:
            return "the exception cites no decision"
        if not _DECISION.fullmatch(self.decision):
            return f"`{self.decision}` isn't a decision ID or link"
        return None


@dataclass(frozen=True)
class ReleaseProcess:
    """How repositories release, for the built-in release items.

    Attributes:
        workflow: The path of the release workflow.
        environment: The deployment environment that approves a release.
        tag_pattern: The ``fnmatch`` pattern of release and test tags.
    """

    workflow: str = ".github/workflows/release.yml"
    environment: str = "release"
    tag_pattern: str = "*v[0-9]*"


@dataclass(frozen=True)
class Confirmation:
    """A recorded confirmation of a fact no API shows.

    Attributes:
        item: The item ID.
        by: Who confirmed it.
        date: When.
        evidence: What was seen.
        expires: The last day the confirmation holds.
    """

    item: str
    by: str
    date: datetime.date
    evidence: str
    expires: datetime.date


@dataclass(frozen=True)
class RepoEntry:
    """A repository of the spec.

    Attributes:
        name: The repository name, as written in the spec.
        status: Its lifecycle status.
        kinds: What it builds.
        vars: Values for URL templates.
        exceptions: Its exceptions, by item ID.
        confirmations: Its confirmations, by item ID.
        since: When it got its status, if recorded; for a dormant
            repository, activity after this day is a "revive?" finding.
    """

    name: str
    status: str
    kinds: tuple[str, ...] = ()
    vars: dict[str, str] = field(default_factory=dict)
    exceptions: dict[str, PolicyException] = field(default_factory=dict)
    confirmations: dict[str, Confirmation] = field(default_factory=dict)
    since: datetime.date | None = None


@dataclass(frozen=True)
class Item:
    """A requirement of the policy.

    Attributes:
        id: The stable dotted ID.
        title: A one-line title.
        why: The reason or a convention ID.
        status: The minimum lifecycle status it applies from.
        kinds: The kinds it applies to (any of them); empty for all.
        dormant: Whether it also applies to dormant repositories.
        tier: The least credential that can check it.
        check: The check, with its ``type`` and parameters.
        fix: How a gap is fixed (``class`` and its fields).
        release_blocking: Whether the release gate checks it.
        visibility: ``public`` or ``private``.
        paths: Globs of the files it covers (for the soft gate).
    """

    id: str
    title: str
    why: str | None
    status: str
    kinds: tuple[str, ...]
    dormant: bool
    tier: str
    check: dict[str, Any]
    fix: dict[str, Any]
    release_blocking: bool
    visibility: str
    paths: tuple[str, ...]


def _builtin_items(lowest: str) -> tuple[Item, ...]:
    """Return the built-in release items.

    Args:
        lowest: The lowest lifecycle level; the items apply from it on.

    Returns:
        The items: release readiness and the first release's dry run.
    """
    return (
        Item(
            id=READINESS,
            title="Immutable releases need the release workflow and environment",
            why="A published release can't be fixed afterwards",
            status=lowest,
            kinds=(),
            dormant=False,
            tier="public",
            check={"type": "release_readiness"},
            fix={
                "class": "maintainer",
                "note": "add the release workflow and its environment before the next tag; never "
                "publish a release by hand",
            },
            release_blocking=True,
            visibility="private",
            paths=(),
        ),
        Item(
            id=DRY_RUN,
            title="First-release dry run",
            why="docs/releases.md of the kit",
            status=lowest,
            kinds=(),
            dormant=False,
            tier="public",
            check={"type": "first_release"},
            fix={
                "class": "maintainer",
                "note": "run the release workflow in a fork on a test tag (docs/releases.md of "
                f"the kit) and record the run's link as a confirmation of `{DRY_RUN}`",
            },
            release_blocking=True,
            visibility="public",
            paths=(),
        ),
    )


class SpecSource:
    """Where a spec was read from; resolves files next to it.

    Attributes:
        label: The source, for messages.
    """

    def __init__(
        self,
        label: str,
        path: Path | None = None,
        gh: Gh | None = None,
        repo: str = "",
        remote_path: str = "",
        ref: str = "",
    ) -> None:
        """Initialize the source.

        Args:
            label: The source, for messages.
            path: The local spec file, if local.
            gh: The API client, if the spec is in a GitHub repository.
            repo: The repository of a remote spec, ``<owner>/<repo>``.
            remote_path: The file path of a remote spec in its repository.
            ref: The ref of a remote spec.
        """
        self.label = label
        self._path = path
        self._gh = gh
        self._repo = repo
        self._remote_path = remote_path
        self._ref = ref

    def read_relative(self, relative: str) -> str | None:
        """Read a file relative to the spec file's directory.

        Args:
            relative: The relative path; absolute paths and ``..`` are refused.

        Returns:
            The content, or ``None`` if the file doesn't exist.

        Raises:
            ValueError: If the path is absolute, contains ``..`` or resolves
                (through a symlink) outside the spec file's directory.
        """
        parts = PurePosixPath(relative)
        if parts.is_absolute() or ".." in parts.parts:
            raise ValueError(f"{relative}: must be relative, without '..'")
        if self._path is not None:
            folder = self._path.parent.resolve()
            target = (folder / relative).resolve()
            if not target.is_relative_to(folder):
                raise ValueError(f"{relative}: resolves outside the spec's directory")
            return target.read_text(encoding="utf-8") if target.is_file() else None
        assert self._gh is not None  # noqa: S101 (set for every remote source)
        base = PurePosixPath(self._remote_path).parent
        return self._gh.raw_file(self._repo, str(base / relative), self._ref)


@dataclass(frozen=True)
class Spec:
    """A validated policy spec.

    Attributes:
        org: The organization login.
        lifecycle: The cumulative lifecycle statuses, lowest first.
        kinds: The known kinds.
        repos: The repositories, by lower-case name.
        items: The items, in spec order.
        source: Where the spec was read from.
        warnings: Non-fatal findings of the validation (exceptions without a
            usable decision; expired and expiring exceptions and
            confirmations).
        release: How repositories release.
        decisions: The only place decision records may come from, if named.
    """

    org: str
    lifecycle: tuple[str, ...]
    kinds: tuple[str, ...]
    repos: dict[str, RepoEntry]
    items: tuple[Item, ...]
    source: SpecSource
    warnings: tuple[str, ...] = ()
    release: ReleaseProcess = field(default_factory=ReleaseProcess)
    decisions: str | None = None

    @property
    def checked_items(self) -> tuple[Item, ...]:
        """The spec's items, then the built-in release items."""
        return (*self.items, *_builtin_items(self.lifecycle[0]))

    def item(self, item_id: str) -> Item:
        """Return an item by ID, built-in release items included.

        Args:
            item_id: The item ID.

        Returns:
            The item.

        Raises:
            KeyError: If there is no such item.
        """
        for item in self.checked_items:
            if item.id == item_id:
                return item
        raise KeyError(item_id)

    def level(self, status: str) -> int:
        """Return the rank of a status; dormant and archived rank below all levels.

        Args:
            status: A lifecycle status.

        Returns:
            Its index in ``lifecycle``, or -1 for a built-in status.
        """
        return self.lifecycle.index(status) if status in self.lifecycle else -1

    def applies(self, item: Item, entry: RepoEntry) -> bool:
        """Return whether an item applies to a repository.

        Args:
            item: The item.
            entry: The repository.

        Returns:
            Whether the repository's status and kinds call for the item.
        """
        if entry.status == "archived":
            return False
        if entry.status == "dormant":
            status_ok = item.dormant
        else:
            status_ok = self.level(entry.status) >= self.level(item.status)
        kinds_ok = not item.kinds or bool(set(item.kinds) & set(entry.kinds))
        return status_ok and kinds_ok


def add_months(day: datetime.date, months: int) -> datetime.date:
    """Add calendar months, clamping the day to the month's length.

    Args:
        day: The start date.
        months: The number of months.

    Returns:
        The date ``months`` later.
    """
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    return day.replace(
        year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1])
    )


def schema_problems(
    data: Any,  # noqa: ANN401 (parsed YAML)
    name: str,
    quote: bool = True,
) -> list[str]:
    """Validate data against a JSON Schema of this package.

    Args:
        data: The data, with dates as ISO strings.
        name: The schema's name, e.g. ``repo-policy``.
        quote: Whether messages may quote the data; otherwise they name an
            entry of a top-level mapping by its position, the field and the
            rule that is violated.

    Returns:
        One line per violation, with its location.
    """
    text = (resources.files("repo_policy") / "schema" / f"{name}.schema.json").read_text(
        encoding="utf-8"
    )
    validator = jsonschema.Draft202012Validator(
        json.loads(text), format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
    )
    problems = []
    for error in sorted(validator.iter_errors(data), key=lambda e: [str(p) for p in e.path]):
        parts = [str(part) for part in error.absolute_path]
        message = error.message
        if not quote:
            message = f"violates `{error.validator}` of the schema"
            if len(parts) > 1:
                parts[1] = f"#{[str(key) for key in data[parts[0]]].index(parts[1]) + 1}"
        problems.append(f"{'.'.join(parts) or 'top level'}: {message}")
    return problems


def read_yaml(text: str, label: str) -> Any:  # noqa: ANN401 (parsed YAML)
    """Parse YAML text.

    Args:
        text: The text.
        label: Where it was read from, for messages.

    Returns:
        The parsed value.

    Raises:
        SpecError: If the text isn't valid YAML.
    """
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise SpecError([f"{label}: invalid YAML: {error}"]) from error
    except ValueError as error:  # e.g. an impossible unquoted date (2026-02-30)
        raise SpecError([f"{label}: invalid value: {error}"]) from error


def _strings_in(value: Any) -> list[str]:  # noqa: ANN401 (parsed YAML)
    """Return every string in a parsed YAML value, keys included.

    Args:
        value: The value.

    Returns:
        The strings.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for key, inner in value.items() for s in _strings_in(key) + _strings_in(inner)]
    if isinstance(value, list):
        return [s for inner in value for s in _strings_in(inner)]
    return []


def parse_date(value: str) -> datetime.date:
    """Return a date from the normalized spec, where dates are ISO strings.

    Args:
        value: An ISO date string.

    Returns:
        The date.
    """
    return datetime.date.fromisoformat(value)


def normalize_dates(value: Any) -> Any:  # noqa: ANN401 (parsed YAML)
    """Turn YAML dates into ISO strings so that the JSON Schema sees strings.

    Args:
        value: The parsed YAML.

    Returns:
        The same structure with dates as strings.
    """
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: normalize_dates(inner) for key, inner in value.items()}
    if isinstance(value, list):
        return [normalize_dates(inner) for inner in value]
    return value


def _regexes(item: dict[str, Any]) -> list[tuple[str, str]]:
    """Return the regular expressions of an item's check, with their keys.

    Args:
        item: The raw item.

    Returns:
        Pairs of parameter name and pattern.
    """
    check = item["check"]
    found = [
        (key, check[key]) for key in ("regex", "forbid_regex", "job_id_pattern") if key in check
    ]
    if check["type"] == "dockerignore":
        found.append(("dockerfile", check["dockerfile"]))
    for index, rule in enumerate(check.get("ecosystems") or []):
        found.append((f"ecosystems[{index}].marker", rule["marker"]))
    return found


def _exception(entry: dict[str, Any]) -> PolicyException:
    """Build an exception from its schema-valid entry.

    Args:
        entry: The raw entry.

    Returns:
        The exception.
    """
    return PolicyException(
        item=entry["item"],
        reason=entry["reason"],
        decision=entry.get("decision"),
        expires=parse_date(entry["expires"]),
    )


def _semantic(data: dict[str, Any], today: datetime.date) -> tuple[list[str], list[str]]:
    """Check what the schema can't: references, terms, regexes, credentials.

    Args:
        data: The schema-valid spec.
        today: The date the terms are measured from.

    Returns:
        The errors and the warnings.
    """
    errors: list[str] = []
    warnings: list[str] = []
    lifecycle = data["lifecycle"]
    statuses = [*lifecycle, *BUILTIN_STATUSES]
    kinds = set(data["kinds"])
    # Whether each item is release-blocking
    items = {item["id"]: item["release_blocking"] for item in data["items"]}
    builtin = {item.id: item.release_blocking for item in _builtin_items(lifecycle[0])}
    seen: set[str] = set()
    for item in data["items"]:
        where = f"items.{item['id']}"
        if item["id"] in seen:
            errors.append(f"{where}: duplicate ID")
        seen.add(item["id"])
        if item["id"] in builtin:
            errors.append(f"{where}: reserved for a built-in item")
        if item["applies"]["status"] not in lifecycle:
            errors.append(f"{where}.applies.status: not a lifecycle level of {lifecycle}")
        unknown = sorted(set(item["applies"].get("kinds") or []) - kinds)
        if unknown:
            errors.append(f"{where}.applies.kinds: unknown kinds {unknown}")
        if item["check"].get("compare_bypass") and item["tier"] != "admin":
            errors.append(f"{where}: compare_bypass needs tier admin")
        for key, pattern in _regexes(item):
            try:
                re.compile(pattern)
            except re.error as error:
                errors.append(f"{where}.check.{key}: invalid regex: {error}")
    items |= builtin
    names: set[str] = set()
    limit = add_months(today, MAX_EXCEPTION_MONTHS)
    for name, repo in data["repos"].items():
        where = f"repos.{name}"
        if name.lower() in names:
            errors.append(f"{where}: duplicate name (names are case-insensitive)")
        names.add(name.lower())
        if repo["status"] not in statuses:
            errors.append(f"{where}.status: not one of {statuses}")
        if "since" in repo and parse_date(repo["since"]) > today:
            errors.append(f"{where}.since: {repo['since']} is in the future")
        unknown = sorted(set(repo.get("kinds") or []) - kinds)
        if unknown:
            errors.append(f"{where}.kinds: unknown kinds {unknown}")
        for key in ("exceptions", "confirmations"):
            listed: set[str] = set()
            for entry in repo.get(key) or []:
                here = f"{where}.{key}.{entry['item']}"
                if entry["item"] not in items:
                    errors.append(f"{here}: unknown item")
                    continue
                if entry["item"] in listed:
                    errors.append(f"{here}: duplicate entry")
                listed.add(entry["item"])
                expires = parse_date(entry["expires"])
                if key == "exceptions":
                    if expires > limit:
                        errors.append(
                            f"{here}: expires {expires} is more than {MAX_EXCEPTION_MONTHS} "
                            f"months ahead (latest {limit})"
                        )
                    unusable = _exception(entry).unusable()
                    if items[entry["item"]] and not entry.get("decision"):
                        errors.append(f"{here}: a release-blocking item needs a decision ID")
                    elif unusable:
                        warnings.append(f"{here}: undecided, doesn't count: {unusable}")
                if expires < today:
                    warnings.append(f"{here}: expired on {expires}")
                elif (expires - today).days <= EXPIRING_DAYS:
                    warnings.append(f"{here}: expires on {expires}")
    for text in _strings_in(data):
        if _CREDENTIAL.search(text):
            errors.append("spec contains a credential-like string; specs hold names only")
            break
    return errors, warnings


def parse(raw: Any, source: SpecSource, today: datetime.date) -> Spec:  # noqa: ANN401
    """Validate parsed YAML and build the spec.

    Args:
        raw: The parsed YAML.
        source: Where it was read from.
        today: The date exception terms are measured from.

    Returns:
        The spec.

    Raises:
        SpecError: If the spec is invalid.
    """
    data = normalize_dates(raw)
    problems = schema_problems(data, "repo-policy")
    if problems:
        raise SpecError(problems)
    errors, warnings = _semantic(data, today)
    if errors:
        raise SpecError(errors)
    repos = {
        name.lower(): RepoEntry(
            name=name,
            status=repo["status"],
            kinds=tuple(repo.get("kinds") or ()),
            vars=dict(repo.get("vars") or {}),
            exceptions={entry["item"]: _exception(entry) for entry in repo.get("exceptions") or []},
            confirmations={
                entry["item"]: Confirmation(
                    item=entry["item"],
                    by=entry["by"],
                    date=parse_date(entry["date"]),
                    evidence=entry["evidence"],
                    expires=parse_date(entry["expires"]),
                )
                for entry in repo.get("confirmations") or []
            },
            since=parse_date(repo["since"]) if "since" in repo else None,
        )
        for name, repo in data["repos"].items()
    }
    items = tuple(
        Item(
            id=item["id"],
            title=item["title"],
            why=item.get("why"),
            status=item["applies"]["status"],
            kinds=tuple(item["applies"].get("kinds") or ()),
            dormant=bool(item["applies"].get("dormant", False)),
            tier=item["tier"],
            check=dict(item["check"]),
            fix=dict(item["fix"]),
            release_blocking=item["release_blocking"],
            visibility=item["visibility"],
            paths=tuple(item.get("paths") or ()),
        )
        for item in data["items"]
    )
    return Spec(
        org=data["org"],
        lifecycle=tuple(data["lifecycle"]),
        kinds=tuple(data["kinds"]),
        repos=repos,
        items=items,
        source=source,
        warnings=tuple(warnings),
        release=ReleaseProcess(**data.get("release", {})),
        decisions=data.get("decisions"),
    )


def parse_text(text: str, source: SpecSource, today: datetime.date) -> Spec:
    """Parse and validate spec text.

    Args:
        text: The YAML text.
        source: Where it was read from.
        today: The date exception terms are measured from.

    Returns:
        The spec.

    Raises:
        SpecError: If the text isn't YAML or the spec is invalid.
    """
    return parse(read_yaml(text, source.label), source, today)


def load(location: str, gh: Gh, today: datetime.date) -> Spec:
    """Load a spec from a local file or from ``gh:<owner>/<repo>/<path>@<ref>``.

    Args:
        location: The file path or the GitHub location.
        gh: The API client (for a GitHub location).
        today: The date exception terms are measured from.

    Returns:
        The spec.

    Raises:
        SpecError: If the spec can't be read or is invalid.
    """
    match = _GH_SOURCE.match(location)
    if match:
        source = SpecSource(
            location, gh=gh, repo=match["repo"], remote_path=match["path"], ref=match["ref"]
        )
        try:
            text = gh.raw_file(match["repo"], match["path"], match["ref"])
        except GhError as error:
            raise SpecError([f"{location}: {error.message}"]) from error
        if text is None:
            raise SpecError([f"{location}: not found"])
        return parse_text(text, source, today)
    path = Path(location)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SpecError([f"{location}: {error}"]) from error
    return parse_text(text, SpecSource(location, path=path), today)
