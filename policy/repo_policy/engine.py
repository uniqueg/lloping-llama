"""Run the checks of a spec: one result per (repository, item).

Results are ``ok``, ``gap``, ``excepted``, ``exception-expired``, ``n/a`` or
``not-checked``. ``not-checked`` names the missing tier or the failed call and
never counts as ``ok``. The run's JSON form (:meth:`Run.to_json`) is the
contract for every consumer: the Markdown report, ``plan``, and tables kept
in alignment issues.
"""

from __future__ import annotations

import contextlib
import datetime
import fnmatch
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from repo_policy.checks import CHECKS, FILE_CHECKS, Context, NotChecked
from repo_policy.checks.activity import activity_cutoff, dormant_activity
from repo_policy.decisions import Decisions, Undecided, decide
from repo_policy.files import ApiFiles, Files, LocalFiles
from repo_policy.fixes import undecided_fix
from repo_policy.gh import Fetcher, Gh, GhError, http_get_json
from repo_policy.spec import EXPIRING_DAYS, TIERS, Item, PolicyException, RepoEntry, Spec

OK = "ok"
GAP = "gap"
EXCEPTED = "excepted"
EXPIRED = "exception-expired"
NA = "n/a"
NOT_CHECKED = "not-checked"
#: Statuses that fail a run.
FAILING = (GAP, EXPIRED)

GATES = ("release", "align", "all")
RESULTS_FORMAT = "repo-policy-results"
RESULTS_VERSION = 1

#: Key of ``private_counts`` for all repositories that aren't public.
PRIVATE_REPOS = "(private repositories)"

#: What public-only output says of decision records that the spec doesn't name.
UNNAMED_RECORDS = "(withheld: the spec doesn't name them)"
#: What public-only output says instead of what the decision records say.
WITHHELD = "no recorded decision counts for the exception"

#: Built-in item IDs.
CLASSIFY = "lifecycle.classify"
ARCHIVED = "lifecycle.archived"
DORMANT = "lifecycle.dormant"


@dataclass
class Result:
    """The result of one item for one repository.

    Attributes:
        repo: The repository name.
        item: The item ID.
        title: The item title.
        status: One of the result statuses.
        details: The gaps, or why it wasn't checked.
        tier: The item's tier.
        release_blocking: Whether the release gate checks the item.
        visibility: ``public`` or ``private``.
        fix: How to fix a gap, with templates filled in.
        exception: The exception the spec records, if any; it counts only if
            the status is ``excepted``.
        note: Extra information (e.g. an unused exception).
        public_fix: Set if the last detail and the fix tell what the decision
            records say; public-only output leaves that detail out and has
            this fix instead.
    """

    repo: str
    item: str
    title: str
    status: str
    details: list[str] = field(default_factory=list)
    tier: str = "public"
    release_blocking: bool = False
    visibility: str = "public"
    fix: dict[str, Any] = field(default_factory=dict)
    exception: dict[str, Any] | None = None
    note: str | None = None
    public_fix: dict[str, Any] | None = None

    def public(self) -> Result:
        """Return the result without what the decision records say.

        Returns:
            A copy for public-only output.
        """
        exception = self.exception and self.exception | {"record": None}
        if self.public_fix is None:
            return replace(self, exception=exception)
        details = [*self.details[:-1], WITHHELD]
        return replace(self, details=details, fix=self.public_fix, exception=exception)

    def to_json(self) -> dict[str, Any]:
        """Return the result as JSON data.

        Returns:
            The fields as a mapping.
        """
        return {
            "repo": self.repo,
            "item": self.item,
            "title": self.title,
            "status": self.status,
            "details": self.details,
            "tier": self.tier,
            "release_blocking": self.release_blocking,
            "visibility": self.visibility,
            "fix": self.fix,
            "exception": self.exception,
            "note": self.note,
        }


@dataclass
class Run:
    """The results of one run.

    Attributes:
        org: The organization.
        spec: Where the spec came from.
        date: The date of the run.
        gate: The gate (``release``, ``align`` or ``all``).
        tier: The highest tier the run could read.
        results: The results, by repository, then item order.
        expiring: Exceptions and confirmations that expire within 30 days.
        private_repos: Repositories that aren't public, or whose visibility
            couldn't be read; public-only output hides them entirely.
        decisions: Where the decision records came from, if any were read.
        decisions_named: Whether the spec names that place.
    """

    org: str
    spec: str
    date: datetime.date
    gate: str
    tier: str
    results: list[Result] = field(default_factory=list)
    expiring: list[dict[str, Any]] = field(default_factory=list)
    private_repos: set[str] = field(default_factory=set)
    decisions: str | None = None
    decisions_named: bool = False

    def exit_code(self) -> int:
        """Return the exit status of the run.

        Returns:
            1 if any result failed, else 3 if any wasn't checked, else 0.
        """
        statuses = {result.status for result in self.results}
        if statuses & set(FAILING):
            return 1
        return 3 if NOT_CHECKED in statuses else 0

    def _hidden(self, repo: str, visibility: str) -> bool:
        """Return whether public-only output leaves a result out.

        Args:
            repo: The repository.
            visibility: The item's visibility.

        Returns:
            Whether the item or the repository is private.
        """
        return visibility == "private" or repo in self.private_repos

    def to_json(self, public_only: bool = False) -> dict[str, Any]:
        """Return the run as JSON data.

        Args:
            public_only: Leave out private items and every result of a
                repository that isn't public; count them per repository and
                status instead, with all non-public repositories under one
                key (``PRIVATE_REPOS``) so that their names don't appear.
                Decision records may be private: leave out what they say.

        Returns:
            The run as a mapping (``format``, ``version`` and the fields).
        """
        results = self.results
        expiring = self.expiring
        private: dict[str, dict[str, int]] = {}
        decisions = self.decisions
        if public_only:
            if decisions and not self.decisions_named:
                decisions = UNNAMED_RECORDS
            for result in results:
                if self._hidden(result.repo, result.visibility):
                    key = PRIVATE_REPOS if result.repo in self.private_repos else result.repo
                    counts = private.setdefault(key, {})
                    counts[result.status] = counts.get(result.status, 0) + 1
            results = [r.public() for r in results if not self._hidden(r.repo, r.visibility)]
            expiring = [e for e in expiring if not self._hidden(e["repo"], e["visibility"])]
        return {
            "format": RESULTS_FORMAT,
            "version": RESULTS_VERSION,
            "org": self.org,
            "spec": self.spec,
            "date": self.date.isoformat(),
            "gate": self.gate,
            "tier": self.tier,
            "public_only": public_only,
            "decisions": decisions,
            "results": [result.to_json() for result in results],
            "private_counts": private,
            "expiring": expiring,
        }


def _public(repo: dict[str, Any]) -> bool:
    """Return whether a repository object describes a public repository.

    Args:
        repo: A repository object of the API.

    Returns:
        Whether ``private`` is false and ``visibility`` (if given) is public.
    """
    return repo.get("private") is False and repo.get("visibility", "public") == "public"


def _matches(paths: Sequence[str], patterns: Sequence[str]) -> bool:
    """Return whether any path matches any glob.

    Args:
        paths: File paths.
        patterns: Globs (``fnmatch``; ``**`` matches like ``*``).

    Returns:
        Whether one path matches one glob.
    """
    return any(fnmatch.fnmatchcase(path, pattern) for path in paths for pattern in patterns)


class Engine:
    """Run a spec's checks.

    Attributes:
        spec: The spec.
        gh: The API client.
        today: The date of the run.
        tier: The highest tier the run can read.
        gate: Which items to check: ``release`` (release-blocking items),
            ``align`` (every applicable item) or ``all`` (also lists items
            that don't apply, as ``n/a``).
    """

    def __init__(
        self,
        spec: Spec,
        gh: Gh,
        today: datetime.date,
        tier: str = "public",
        gate: str = "align",
        fetch: Fetcher = http_get_json,
        decisions: Decisions | None = None,
    ) -> None:
        """Initialize the engine.

        Args:
            spec: The spec.
            gh: The API client.
            today: The date of the run.
            tier: The highest tier the run can read.
            gate: ``release``, ``align`` or ``all``.
            fetch: The reader of public HTTPS APIs.
            decisions: The owner's decision records; without them no
                exception counts.
        """
        self.spec = spec
        self.gh = gh
        self.today = today
        self.tier = tier
        self.gate = gate
        self._fetch = fetch
        self._decisions = decisions
        self._cache: dict[str, Any] = {}
        self._listed_public: dict[str, bool] = {}

    def targets(self, names: Sequence[str]) -> list[tuple[RepoEntry, bool]]:
        """Return the repositories to check.

        Args:
            names: The repositories asked for; empty for all repositories of
                the spec plus the organization's unknown ones (which needs
                the API).

        Returns:
            Pairs of spec entry and whether the repository is unknown to the
            spec (then its entry is a stand-in at the lowest level).
        """
        lowest = self.spec.lifecycle[0]
        if names:
            return [
                (self.spec.repos[name.lower()], False)
                if name.lower() in self.spec.repos
                else (RepoEntry(name=name, status=lowest), True)
                for name in names
            ]
        found = [(entry, False) for entry in self.spec.repos.values()]
        if self.tier != "files":
            listed = self.gh.paginate(f"orgs/{self.spec.org}/repos?type=all&per_page=100")
            self._listed_public = {repo["name"].lower(): _public(repo) for repo in listed}
            found += [
                (RepoEntry(name=repo["name"], status=lowest), True)
                for repo in listed
                if not repo.get("archived") and repo["name"].lower() not in self.spec.repos
            ]
        return sorted(found, key=lambda pair: pair[0].name.lower())

    def run(
        self,
        names: Sequence[str] = (),
        clone: Path | None = None,
        changed: Sequence[str] | None = None,
        items: Collection[str] | None = None,
        public_repos_only: bool = False,
    ) -> Run:
        """Check the repositories.

        Args:
            names: The repositories; empty for all (see :meth:`targets`).
            clone: A local clone of the one repository in ``names``; file
                checks read it instead of the API.
            changed: Only check items whose ``paths`` match one of these
                files (the soft gate on PRs); ``None`` for all items.
            items: Only check the items with these IDs; ``None`` for all.
                The built-in lifecycle items (classify, archived, dormant)
                aren't filtered.
            public_repos_only: Check nothing of a repository that isn't
                public (it is only listed in ``private_repos``).

        Returns:
            The run.
        """
        run = Run(
            org=self.spec.org,
            spec=self.spec.source.label,
            date=self.today,
            gate=self.gate,
            tier=self.tier,
            decisions=self._decisions.source if self._decisions else None,
            decisions_named=self.spec.decisions is not None,
        )
        for entry, unknown in self.targets(names):
            ctx = self._context(entry, clone)
            if not self._is_public(ctx):
                run.private_repos.add(entry.name)
                if public_repos_only:
                    continue
            if unknown:
                run.results.append(
                    Result(
                        repo=entry.name,
                        item=CLASSIFY,
                        title="Repository is classified in the spec",
                        status=GAP,
                        details=[
                            "not in the spec: add it to `repos` with its status and kinds "
                            f"(checked as `{entry.status}` until then)"
                        ],
                        release_blocking=True,
                        fix={"class": "maintainer", "note": "classify the repository in the spec"},
                    )
                )
            if entry.status == "archived" and changed is None:
                run.results.append(self._archived(ctx))
            if entry.status == "dormant" and changed is None and self.gate != "release":
                run.results.append(self._dormant(ctx))
            for item in self.spec.checked_items:
                if items is not None and item.id not in items:
                    continue
                result = self._result(ctx, item, clone, changed)
                if result is not None:
                    run.results.append(result)
            run.expiring += self._expiring(entry)
        return run

    def _context(self, entry: RepoEntry, clone: Path | None) -> Context:
        """Build the context of one repository.

        Args:
            entry: The repository's spec entry.
            clone: A local clone, if any.

        Returns:
            The context.
        """
        full_name = f"{self.spec.org}/{entry.name}"
        ctx: Context
        files: Files
        if clone is not None:
            files = LocalFiles(clone)
        else:
            files = ApiFiles(self.gh, full_name, lambda: ctx.default_branch)
        ctx = Context(
            gh=self.gh,
            spec=self.spec,
            entry=entry,
            full_name=full_name,
            files=files,
            fetch=self._fetch,
            today=self.today,
            cache=self._cache,
        )
        return ctx

    def _is_public(self, ctx: Context) -> bool:
        """Return whether a repository is public; unknown counts as not public.

        Args:
            ctx: The repository context.

        Returns:
            Whether the org listing or the repository object says it is public.
        """
        name = ctx.entry.name.lower()
        if name in self._listed_public:
            return self._listed_public[name]
        if self.tier == "files":
            return False  # no API: the visibility is unknown
        try:
            return _public(ctx.repo_data())
        except GhError:
            return False

    def _archived(self, ctx: Context) -> Result:
        """Check that a repository the spec calls archived is archived on GitHub.

        Args:
            ctx: The repository context.

        Returns:
            The result of the built-in item.
        """
        result = Result(
            repo=ctx.entry.name,
            item=ARCHIVED,
            title="Repository is archived on GitHub",
            status=OK,
            fix={"class": "owner-command", "command": f"gh repo archive {ctx.full_name}"},
        )
        if self.tier == "files":
            result.status = NOT_CHECKED
            result.details = ["needs tier public"]
            return result
        try:
            archived = bool(ctx.repo_data().get("archived"))
        except GhError as error:
            result.status = NOT_CHECKED
            result.details = [f"request failed: {error}"]
            return result
        if not archived:
            result.status = GAP
            result.details = ["the spec says archived, GitHub doesn't"]
        return result

    def _dormant(self, ctx: Context) -> Result:
        """Check that a dormant repository has no new activity by people.

        Args:
            ctx: The repository context.

        Returns:
            The result of the built-in item: a gap ("revive?") with the new
            commits and pull requests.
        """
        cutoff = activity_cutoff(ctx.entry, self.today)
        result = Result(
            repo=ctx.entry.name,
            item=DORMANT,
            title="Dormant repository has no new activity",
            status=OK,
            fix={
                "class": "maintainer",
                "note": (
                    "revive? give the repository a lifecycle level in the spec, or keep it "
                    f"dormant and set `since` to {self.today.isoformat()}"
                ),
            },
        )
        if self.tier == "files":
            result.status = NOT_CHECKED
            result.details = ["needs tier public"]
            return result
        try:
            result.details = dormant_activity(ctx, cutoff)
        except NotChecked as error:
            result.status = NOT_CHECKED
            result.details = [str(error)]
            return result
        except GhError as error:
            result.status = NOT_CHECKED
            result.details = [f"request failed: {error}"]
            return result
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            # Odd data of one repository must not abort the whole run
            result.status = NOT_CHECKED
            result.details = [f"unexpected data: {type(error).__name__}: {error}"]
            return result
        if result.details:
            result.status = GAP
        return result

    def _result(
        self, ctx: Context, item: Item, clone: Path | None, changed: Sequence[str] | None
    ) -> Result | None:
        """Check one item for one repository.

        Args:
            ctx: The repository context.
            item: The item.
            clone: A local clone, if any.
            changed: The changed files of the soft gate, if any.

        Returns:
            The result, or ``None`` if the gate or the changed files leave
            the item out.
        """
        entry = ctx.entry
        if self.gate == "release" and not item.release_blocking:
            return None
        if changed is not None and not _matches(changed, item.paths):
            return None
        exception = entry.exceptions.get(item.id)
        result = Result(
            repo=entry.name,
            item=item.id,
            title=item.title,
            status=NA,
            tier=item.tier,
            release_blocking=item.release_blocking,
            visibility=item.visibility,
            fix=self._fix(ctx, item),
            exception=self._exception(exception) if exception else None,
        )
        if not self.spec.applies(item, entry):
            return result if self.gate == "all" else None
        local = clone is not None and item.check["type"] in FILE_CHECKS
        if TIERS.index(item.tier) > TIERS.index(self.tier) and not local:
            result.status = NOT_CHECKED
            result.details = [f"needs tier {item.tier}"]
            return result
        try:
            gaps = CHECKS[item.check["type"]](ctx, item)
        except NotChecked as error:
            result.status = NOT_CHECKED
            result.details = [str(error)]
            return result
        except GhError as error:
            result.status = NOT_CHECKED
            result.details = [f"request failed: {error}"]
            return result
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            # Odd data of one repository must not abort the whole run
            result.status = NOT_CHECKED
            result.details = [f"unexpected data: {type(error).__name__}: {error}"]
            return result
        result.details = gaps
        if not gaps:
            result.status = OK
            if exception is not None:
                result.note = "met: the exception is no longer needed"
            elif item.check["type"] == "confirmed":
                confirmation = entry.confirmations[item.id]
                result.note = (
                    f"confirmed by {confirmation.by} on {confirmation.date} "
                    f"({confirmation.evidence}); expires {confirmation.expires}"
                )
        elif exception is None:
            result.status = GAP
        else:
            self._judge(result, item, exception)
        return result

    def _exception(self, exception: PolicyException) -> dict[str, Any]:
        """Return an exception as JSON data, with its decision's record.

        Args:
            exception: The exception.

        Returns:
            The fields; ``record`` is ``None`` without a recorded decision.
        """
        found = self._decisions
        decision = found.records.get(exception.decision) if found else None
        return {
            "reason": exception.reason,
            "decision": exception.decision,
            "expires": exception.expires.isoformat(),
            "record": decision.to_json() if decision else None,
        }

    def _judge(self, result: Result, item: Item, exception: PolicyException) -> None:
        """Set the status of a gap that has an exception.

        Only a decision of the owner that approves this exception makes the
        gap ``excepted``; everything else stays a gap.

        Args:
            result: The result, with the gaps as details; changed in place.
            item: The item.
            exception: The exception.
        """
        decision = decide(exception, result.repo, self._decisions)
        question = undecided_fix(result.repo, item, exception, result.fix, self.today)
        if isinstance(decision, Undecided):
            result.status = GAP
            result.details = [*result.details, f"undecided: {decision.why}"]
            result.fix = question
            result.public_fix = question if decision.from_records else None
        elif not decision.approved:
            result.status = GAP
            declined = f"decision {exception.decision} declines the exception"
            result.details = [*result.details, declined]
            result.public_fix = question
        else:
            result.status = EXCEPTED if exception.expires >= self.today else EXPIRED

    def _fix(self, ctx: Context, item: Item) -> dict[str, Any]:
        """Return an item's fix with the templates filled for the repository.

        Args:
            ctx: The repository context.
            item: The item.

        Returns:
            The fix; ``command`` and ``path`` filled where they can be
            without a request.
        """
        fix = dict(item.fix)
        for key in ("command", "path"):
            if key in fix and (self.tier != "files" or "{default_branch}" not in fix[key]):
                # An unreadable default branch keeps the template
                with contextlib.suppress(GhError):
                    fix[key] = ctx.fill(fix[key])
        return fix

    def _expiring(self, entry: RepoEntry) -> list[dict[str, Any]]:
        """List a repository's exceptions and confirmations that expire soon.

        Args:
            entry: The repository's spec entry.

        Returns:
            One mapping per entry that expires within 30 days (not yet expired).
        """
        found = []
        for kind, records in (
            ("exception", entry.exceptions),
            ("confirmation", entry.confirmations),
        ):
            for item_id, record in records.items():
                days = (record.expires - self.today).days
                if 0 <= days <= EXPIRING_DAYS:
                    found.append(
                        {
                            "repo": entry.name,
                            "item": item_id,
                            "kind": kind,
                            "expires": record.expires.isoformat(),
                            "days_left": days,
                            "visibility": self.spec.item(item_id).visibility,
                        }
                    )
        return found
