"""The check types: one function per type, registered in :data:`CHECKS`.

A check gets the context of one repository and the item, and returns its gaps
as one line each; an empty list means the item is met. A check raises
:class:`NotChecked` when it can't decide (missing data, a spec reference that
can't be read); a :class:`~repo_policy.gh.GhError` from a request also counts
as not checked. Every check only reads.
"""

from __future__ import annotations

import datetime
import fnmatch
import json
import posixpath
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import yaml

from repo_policy.files import Files
from repo_policy.gh import Fetcher, Gh, GhError
from repo_policy.spec import Item, RepoEntry, Spec

_LIST_LIMIT = 8
# Names a negated ignore pattern must not match (see _reincludes_env)
_ENV_SAMPLES = (".env", ".env.local", ".env.production", ".env.dev")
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
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
# Directories where GitHub looks for community health files
_COMMUNITY_DIRS = ("", "docs", ".github")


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


# Checks against the API


def check_repo_settings(ctx: Context, item: Item) -> list[str]:
    """Compare fields of ``GET repos/<r>`` with the expected values.

    Args:
        ctx: The repository context.
        item: The item; ``check.equals`` maps fields to values.

    Returns:
        One gap per differing field.

    Raises:
        NotChecked: Without admin access, or if fields are missing (GitHub
            leaves admin-only fields out without admin access).
    """
    data = ctx.repo_data()
    if "permissions" in data and not data["permissions"].get("admin"):
        raise NotChecked("no admin access: GitHub leaves admin-only settings out")
    want: dict[str, Any] = item.check["equals"]
    missing = [key for key in want if key not in data]
    if missing:
        raise NotChecked(f"fields not in the API response (admin access?): {_join(missing)}")
    return [
        f"`{key}`: {_fmt(data[key])} (want {_fmt(value)})"
        for key, value in want.items()
        if data[key] != value
    ]


def check_endpoint(ctx: Context, item: Item) -> list[str]:
    """Read any API path and compare the response.

    Args:
        ctx: The repository context.
        item: The item; ``check.path``, optional ``expect`` (subset) and
            ``expect_status`` (``present`` or ``absent``).

    Returns:
        The gaps.
    """
    params = item.check
    path = ctx.fill(params["path"])
    status = params.get("expect_status", "present")
    try:
        data = ctx.gh.json(path)
    except GhError as error:
        if error.status != 404:
            raise
        # GitHub also answers 404 for what the caller can't see: trust it
        # only if the repository is readable and, for admin items, the
        # caller is an admin of it
        repo = ctx.repo_data()
        if item.tier == "admin" and not repo.get("permissions", {}).get("admin"):
            raise NotChecked(f"`{path}`: HTTP 404 without admin access may mean hidden") from error
        return [] if status == "absent" else [f"`{path}`: not found (HTTP 404)"]
    if status == "absent":
        return [f"`{path}`: present (want HTTP 404)"]
    if "expect" in params:
        return subset_mismatches(params["expect"], data)
    return []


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


def check_community_profile(ctx: Context, item: Item) -> list[str]:
    """Check GitHub's community profile.

    Args:
        ctx: The repository context.
        item: The item; ``check.require`` (keys of ``files``, or top-level
            keys such as ``description``) and optional ``min_health``.

    Returns:
        The gaps.
    """
    params = item.check
    data = ctx.gh.json(f"repos/{ctx.full_name}/community/profile")
    files = data.get("files") or {}
    missing = [key for key in params["require"] if not (files.get(key) or data.get(key))]
    gaps = [f"community profile lacks: {_join(missing)}"] if missing else []
    if "min_health" in params and (data.get("health_percentage") or 0) < params["min_health"]:
        gaps.append(
            f"health percentage {data.get('health_percentage')} (want ≥ {params['min_health']})"
        )
    return gaps


def check_external(ctx: Context, item: Item) -> list[str]:
    """Read a public HTTPS API (Read the Docs, Zenodo, Codecov) and compare.

    Args:
        ctx: The repository context.
        item: The item; ``check.url`` (a template) and optional ``expect``.

    Returns:
        The gaps.

    Raises:
        NotChecked: If the URL has a placeholder without a value.
    """
    url = ctx.fill(item.check["url"])
    unfilled = _PLACEHOLDER.findall(url)
    if unfilled:
        raise NotChecked(
            f"no value for {_join(unfilled)} in `vars` of repository `{ctx.entry.name}`"
        )
    data = ctx.fetch(url)
    return subset_mismatches(item.check.get("expect", {}), data)


def check_confirmed(ctx: Context, item: Item) -> list[str]:
    """Check a recorded confirmation of a fact no API shows.

    Args:
        ctx: The repository context.
        item: The item; ``check.question``.

    Returns:
        A gap if no confirmation is recorded or it expired.
    """
    question = item.check["question"]
    confirmation = ctx.entry.confirmations.get(item.id)
    if confirmation is None:
        return [f"not confirmed: {question}"]
    if confirmation.expires < ctx.today:
        return [
            f"confirmation by {confirmation.by} of {confirmation.date} expired on "
            f"{confirmation.expires}: {question}"
        ]
    return []


# Labels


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


# Checks of files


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


def check_workflow(ctx: Context, item: Item) -> list[str]:
    """Check a workflow file: name, ``paths`` filters, job IDs and the gate job.

    Args:
        ctx: The repository context.
        item: The item; ``check.path`` with optional ``name``,
            ``forbid_paths_filters``, ``job_id_pattern`` (full match) and
            ``gate`` (``job_id``, ``name``, ``if``, ``action`` without
            ``@ref``; the gate must need every other job).

    Returns:
        The gaps.
    """
    params = item.check
    path = params["path"]
    text = ctx.files.read(path)
    if text is None:
        return [f"`{path}` missing"]
    data = _load_yaml(text)
    if not isinstance(data, dict):
        return [f"`{path}`: invalid YAML"]
    gaps = []
    if "name" in params and data.get("name") != params["name"]:
        gaps.append(f"workflow name {_fmt(data.get('name'))} (want {_fmt(params['name'])})")
    # YAML 1.1 reads the key `on` as the boolean true
    triggers = data.get("on", data.get(True))
    if params.get("forbid_paths_filters") and isinstance(triggers, dict):
        filtered = sorted(
            event
            for event, options in triggers.items()
            if isinstance(options, dict) and {"paths", "paths-ignore"} & set(options)
        )
        if filtered:
            gaps.append(f"`paths` filters on {_join(filtered)} (want none)")
    jobs = data.get("jobs")
    jobs = jobs if isinstance(jobs, dict) else {}
    if "job_id_pattern" in params:
        pattern = re.compile(params["job_id_pattern"])
        bad = [str(job) for job in jobs if not pattern.fullmatch(str(job))]
        if bad:
            gaps.append(f"job IDs not matching `{pattern.pattern}`: {_join(bad)}")
    if "gate" in params:
        gate_params = params["gate"]
        gate = jobs.get(gate_params["job_id"])
        if not isinstance(gate, dict):
            gaps.append(f"gate job `{gate_params['job_id']}` missing")
        else:
            gaps += _gate_gaps(gate, gate_params, [str(job) for job in jobs])
    return gaps


def _gate_gaps(gate: dict[str, Any], want: dict[str, str], job_ids: list[str]) -> list[str]:
    """Check the gate job of a workflow.

    Args:
        gate: The gate job.
        want: ``job_id`` and optional ``name``, ``if`` and ``action``.
        job_ids: The IDs of all jobs of the workflow.

    Returns:
        The gaps.
    """
    gaps = []
    if "name" in want and gate.get("name") != want["name"]:
        gaps.append(f"gate name {_fmt(gate.get('name'))} (want {_fmt(want['name'])})")
    if "if" in want:
        condition = str(gate.get("if", "")).strip()
        if condition.startswith("${{") and condition.endswith("}}"):
            condition = condition[3:-2].strip()
        if condition != want["if"]:
            gaps.append(f"gate `if` {_fmt(gate.get('if'))} (want {_fmt(want['if'])})")
    needs = gate.get("needs") or []
    needs = [needs] if isinstance(needs, str) else list(needs)
    not_needed = [job for job in job_ids if job != want["job_id"] and job not in needs]
    if not_needed:
        gaps.append(f"gate doesn't need {_join(not_needed)}")
    if "action" in want:
        uses = [
            str(step.get("uses", "")).split("@")[0]
            for step in gate.get("steps") or []
            if isinstance(step, dict)
        ]
        if want["action"] not in uses:
            gaps.append(
                f"gate uses {_join(u for u in uses if u) or 'no action'} (want `{want['action']}`)"
            )
    return gaps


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


#: The check types, by name. Checks that read only files run at tier ``files``
#: from a clone; the others need the API.
CHECKS: dict[str, Check] = {
    "repo_settings": check_repo_settings,
    "endpoint": check_endpoint,
    "branches": check_branches,
    "rulesets": check_rulesets,
    "environments": check_environments,
    "names_present": check_names_present,
    "labels": check_labels,
    "issue_labels": check_issue_labels,
    "file": check_file,
    "workflow": check_workflow,
    "dependabot": check_dependabot,
    "dockerignore": check_dockerignore,
    "community_profile": check_community_profile,
    "external": check_external,
    "confirmed": check_confirmed,
}

#: Check types that read only the repository's files (and the spec).
FILE_CHECKS = frozenset({"file", "workflow", "dependabot", "dockerignore", "confirmed"})
