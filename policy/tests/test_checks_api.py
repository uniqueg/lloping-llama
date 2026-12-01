"""Tests of the check types that read the GitHub API or public APIs."""

from __future__ import annotations

from typing import Any

import pytest
import yaml
from conftest import ORG, FakeRunner, default_branch, make_ctx

from repo_policy.checks import (
    NotChecked,
    check_branches,
    check_community_profile,
    check_confirmed,
    check_endpoint,
    check_environments,
    check_external,
    check_issue_labels,
    check_labels,
    check_names_present,
    check_repo_settings,
    check_rulesets,
    subset_mismatches,
)
from repo_policy.gh import Gh, GhError

FULL = f"{ORG}/alpha"


# Helpers


def test_subset_mismatches() -> None:
    """Mappings and lists compare as subsets; scalars by equality."""
    actual = {"a": 1, "b": {"c": [1, {"d": 2, "e": 3}]}, "f": "x"}
    assert subset_mismatches({"a": 1, "b": {"c": [{"d": 2}]}}, actual) == []
    assert subset_mismatches(
        {"a": 2, "g": 1, "b": {"c": [{"d": 9}]}, "f": {"x": 1}, "a2": []}, actual | {"a2": 1}
    ) == [
        "a: 2 (want 1)".replace("2 (want 1)", "1 (want 2)"),
        "g: missing (want 1)",
        'b.c: no element matches {"d": 9}',
        'f: "x" (want an object)',
        "a2: 1 (want a list)",
    ]
    assert subset_mismatches(1, 2) == ["response: 2 (want 1)"]


def test_fill(gh: Gh, runner: FakeRunner) -> None:
    """Templates get the repository, org, default branch and vars."""
    default_branch(runner, "main")
    ctx, _ = make_ctx(
        gh, {"type": "file", "path": "x"}, repo={"status": "testbed", "vars": {"slug": "s"}}
    )
    text = "{repo} {owner} {repo_name} {org} {default_branch} {slug} {unknown} <sha>"
    assert ctx.fill(text) == f"{FULL} {ORG} alpha {ORG} main s {{unknown}} <sha>"


def test_default_branch_fallback(gh: Gh, runner: FakeRunner) -> None:
    """A repository object without a default branch means main."""
    runner.json(f"repos/{FULL}", {})
    ctx, _ = make_ctx(gh, {"type": "file", "path": "x"})
    assert ctx.default_branch == "main"


# repo_settings and endpoint


def test_repo_settings(gh: Gh, runner: FakeRunner) -> None:
    """Differing fields are gaps; missing fields mean not checked."""
    default_branch(runner, allow_merge_commit=True, delete_branch_on_merge=True)
    ctx, item = make_ctx(
        gh,
        {
            "type": "repo_settings",
            "equals": {"allow_merge_commit": False, "delete_branch_on_merge": True},
        },
    )
    assert check_repo_settings(ctx, item) == ["`allow_merge_commit`: true (want false)"]
    ctx, item = make_ctx(
        gh, {"type": "repo_settings", "equals": {"web_commit_signoff_required": True}}
    )
    with pytest.raises(NotChecked, match="web_commit_signoff_required"):
        check_repo_settings(ctx, item)


def test_endpoint(gh: Gh, runner: FakeRunner) -> None:
    """An endpoint is compared with a subset, or for presence or absence."""
    default_branch(runner)
    runner.json(f"repos/{FULL}/immutable-releases", {"enabled": False})
    runner.routes[f"repos/{FULL}/vulnerability-alerts"] = (0, "", "")
    path = "repos/{repo}/immutable-releases"
    ctx, item = make_ctx(gh, {"type": "endpoint", "path": path, "expect": {"enabled": True}})
    assert check_endpoint(ctx, item) == ["enabled: false (want true)"]
    ctx, item = make_ctx(gh, {"type": "endpoint", "path": "repos/{repo}/vulnerability-alerts"})
    assert check_endpoint(ctx, item) == []
    ctx, item = make_ctx(
        gh,
        {
            "type": "endpoint",
            "path": "repos/{repo}/vulnerability-alerts",
            "expect_status": "absent",
        },
    )
    assert check_endpoint(ctx, item) == [
        f"`repos/{FULL}/vulnerability-alerts`: present (want HTTP 404)"
    ]
    ctx, item = make_ctx(gh, {"type": "endpoint", "path": "repos/{repo}/pages"})
    assert check_endpoint(ctx, item) == [f"`repos/{FULL}/pages`: not found (HTTP 404)"]
    ctx, item = make_ctx(
        gh, {"type": "endpoint", "path": "repos/{repo}/pages", "expect_status": "absent"}
    )
    assert check_endpoint(ctx, item) == []
    runner.error(f"repos/{FULL}", "gh: Not Found (HTTP 404)")
    ctx, item = make_ctx(
        gh, {"type": "endpoint", "path": "repos/{repo}/pages", "expect_status": "absent"}
    )
    with pytest.raises(GhError, match="alpha: gh: Not Found"):
        check_endpoint(ctx, item)
    runner.error(f"repos/{FULL}/hooks", "gh: Forbidden (HTTP 403)")
    ctx, item = make_ctx(gh, {"type": "endpoint", "path": "repos/{repo}/hooks"})
    with pytest.raises(GhError):
        check_endpoint(ctx, item)


# branches


BRANCHES: dict[str, Any] = {
    "type": "branches",
    "models": [
        {"branches": ["main"], "default": "main", "absent": ["dev"]},
        {
            "branches": ["dev", "main"],
            "default": "dev",
            "ancestors": [{"branch": "main", "of": "dev"}],
        },
    ],
    "before_first_release": {"branches": ["dev"], "default": "dev"},
}


def _branches(runner: FakeRunner, default: str, names: list[str], tags: list[str]) -> None:
    """Answer the branch, tag and repository requests.

    Args:
        runner: The fake runner.
        default: The default branch.
        names: The branch names.
        tags: The tag names.
    """
    default_branch(runner, default)
    runner.pages(f"repos/{FULL}/branches?per_page=100", [{"name": n} for n in names])
    runner.pages(f"repos/{FULL}/tags?per_page=100", [{"name": t} for t in tags])


def test_branches_main_only(gh: Gh, runner: FakeRunner) -> None:
    """Main only, default main, matches the first model."""
    _branches(runner, "main", ["main", "feature"], ["v1.0.0"])
    ctx, item = make_ctx(gh, BRANCHES)
    assert check_branches(ctx, item) == []


def test_branches_dev_and_main(gh: Gh, runner: FakeRunner) -> None:
    """Dev + main matches when main is an ancestor of dev."""
    _branches(runner, "dev", ["dev", "main"], ["v1.0.0"])
    runner.json(f"repos/{FULL}/compare/main...dev", {"status": "ahead"})
    ctx, item = make_ctx(gh, BRANCHES)
    assert check_branches(ctx, item) == []
    runner.json(f"repos/{FULL}/compare/main...dev", {"status": "diverged"})
    [gap] = check_branches(ctx, item)
    assert gap == (
        "no branching model matches: model 1 (main): default `dev` (want `main`); `dev` exists"
        " | model 2 (dev, main): `main` is not an ancestor of `dev`"
    )


def test_branches_before_first_release(gh: Gh, runner: FakeRunner) -> None:
    """Before a release tag exists, dev only is allowed."""
    _branches(runner, "dev", ["dev"], ["test-1"])
    ctx, item = make_ctx(gh, BRANCHES)
    assert check_branches(ctx, item) == []
    _branches(runner, "dev", ["dev"], ["v0.1.0"])
    [gap] = check_branches(ctx, item)
    assert "model 2 (dev, main): no `main`" in gap
    assert "model 3" not in gap


def test_branches_without_first_release_model(gh: Gh, runner: FakeRunner) -> None:
    """Without before_first_release no tags are read."""
    _branches(runner, "trunk", ["trunk"], [])
    check = {"type": "branches", "models": [{"branches": ["main"], "default": "main"}]}
    ctx, item = make_ctx(gh, check)
    assert check_branches(ctx, item) == [
        "no branching model matches: model 1 (main): no `main`; default `trunk` (want `main`)"
    ]
    assert not any("tags" in call[-1] for call in runner.calls)


# rulesets


REFERENCE = {
    "id": 1,
    "name": "main",
    "target": "branch",
    "enforcement": "active",
    "rules": [{"type": "deletion"}],
    "bypass_actors": [],
}

RULESETS: dict[str, Any] = {
    "type": "rulesets",
    "by_default_branch": {"main": ["main", "tags"]},
    "reference": {"main": "reference/rulesets/main.json", "other": "reference/none.json"},
    "required_checks": [{"context": "CI passed", "integration_id": 15368}],
}


def _rulesets(runner: FakeRunner, bypass: list[dict[str, Any]]) -> None:
    """Answer the ruleset requests of a repository with default branch main.

    Args:
        runner: The fake runner.
        bypass: The bypass actors of ruleset ``main``.
    """
    default_branch(runner, "main")
    runner.pages(
        f"repos/{FULL}/rulesets?includes_parents=true&per_page=100",
        [{"id": 7, "name": "main"}],
    )
    runner.json(
        f"repos/{FULL}/rulesets/7",
        {
            "id": 7,
            "name": "main",
            "target": "branch",
            "enforcement": "evaluate",
            "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}],
            "bypass_actors": bypass,
        },
    )
    runner.pages(
        f"repos/{FULL}/rules/branches/main?per_page=100",
        [
            {"type": "deletion"},
            {
                "type": "required_status_checks",
                "parameters": {"required_status_checks": [{"context": "Lint"}]},
            },
        ],
    )


def test_rulesets(gh: Gh, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing rulesets, reference mismatches and required checks are gaps."""
    _rulesets(runner, [{"actor_type": "OrganizationAdmin", "bypass_mode": "always"}])
    ctx, item = make_ctx(gh, RULESETS)
    monkeypatch.setattr(ctx.spec.source, "read_relative", lambda path: _json(REFERENCE))
    assert check_rulesets(ctx, item) == [
        "rulesets missing: tags",
        'ruleset `main`: enforcement: "evaluate" (want "active")',
        "required checks on `main`: `Lint` (want `CI passed` (app 15368))",
    ]
    check = dict(RULESETS, compare_bypass=True, by_default_branch={"dev": ["dev"]})
    del check["required_checks"]
    ctx, item = make_ctx(gh, check, tier="admin")
    monkeypatch.setattr(ctx.spec.source, "read_relative", lambda path: _json(REFERENCE))
    gaps = check_rulesets(ctx, item)
    assert gaps[0] == "no expected rulesets for default branch `main` (known: dev)"
    assert gaps[2] == "ruleset `main`: bypass actors OrganizationAdmin None (always) (want none)"


def test_rulesets_none_required(gh: Gh, runner: FakeRunner) -> None:
    """No required checks at all reads as none."""
    default_branch(runner, "main")
    runner.pages(f"repos/{FULL}/rulesets?includes_parents=true&per_page=100", [])
    runner.pages(f"repos/{FULL}/rules/branches/main?per_page=100", [])
    ctx, item = make_ctx(gh, {"type": "rulesets", "required_checks": [{"context": "CI passed"}]})
    assert check_rulesets(ctx, item) == ["required checks on `main`: none (want `CI passed`)"]


@pytest.mark.parametrize("text", [None, "[]", "{"])
def test_rulesets_bad_reference(
    gh: Gh, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch, text: str | None
) -> None:
    """A missing or malformed reference means not checked."""
    _rulesets(runner, [])
    ctx, item = make_ctx(gh, {"type": "rulesets", "reference": {"main": "r.json"}})
    monkeypatch.setattr(ctx.spec.source, "read_relative", lambda path: text)
    with pytest.raises(NotChecked, match="reference of `main`"):
        check_rulesets(ctx, item)


def test_rulesets_reference_cached(
    gh: Gh, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reference file is read once per run."""
    _rulesets(runner, [])
    reads: list[str] = []

    def read(path: str) -> str:
        reads.append(path)
        return _json(dict(REFERENCE, enforcement="evaluate"))

    ctx, item = make_ctx(gh, {"type": "rulesets", "reference": {"main": "r.json"}})
    monkeypatch.setattr(ctx.spec.source, "read_relative", read)
    assert check_rulesets(ctx, item) == []
    assert check_rulesets(ctx, item) == []
    assert reads == ["r.json"]


def _json(data: Any) -> str:  # noqa: ANN401
    """Dump JSON.

    Args:
        data: The data.

    Returns:
        The JSON text.
    """
    import json

    return json.dumps(data)


# environments


ENV: dict[str, Any] = {
    "type": "environments",
    "name": "release",
    "reviewers": [{"type": "User", "login": "alice"}, {"type": "Team", "slug": "maintainers"}],
    "prevent_self_review": False,
    "deployment_policy": {"type": "tag", "names": ["v*"]},
}


def _env(runner: FakeRunner, reviewers: list[dict[str, Any]], prevent: bool, policy: Any) -> None:  # noqa: ANN401
    """Answer the environment request.

    Args:
        runner: The fake runner.
        reviewers: The reviewers of the required-reviewers rule.
        prevent: Its prevent_self_review.
        policy: The deployment_branch_policy.
    """
    runner.json(
        f"repos/{FULL}/environments/release",
        {
            "name": "release",
            "protection_rules": [
                {"type": "wait_timer", "wait_timer": 0},
                {
                    "type": "required_reviewers",
                    "prevent_self_review": prevent,
                    "reviewers": reviewers,
                },
            ],
            "deployment_branch_policy": policy,
        },
    )


def test_environment_ok(gh: Gh, runner: FakeRunner) -> None:
    """Reviewers, self-review and tag policies as wanted are no gap."""
    _env(
        runner,
        [
            {"type": "User", "reviewer": {"login": "alice"}},
            {"type": "Team", "reviewer": {"slug": "maintainers"}},
        ],
        False,
        {"protected_branches": False, "custom_branch_policies": True},
    )
    runner.pages(
        f"repos/{FULL}/environments/release/deployment-branch-policies?per_page=100",
        {"total_count": 1, "branch_policies": [{"name": "v*", "type": "tag"}]},
    )
    ctx, item = make_ctx(gh, ENV)
    assert check_environments(ctx, item) == []


def test_environment_gaps(gh: Gh, runner: FakeRunner) -> None:
    """Each differing property is a gap."""
    _env(runner, [{"type": "User", "reviewer": {"login": "bob"}}], True, None)
    ctx, item = make_ctx(gh, ENV)
    assert check_environments(ctx, item) == [
        "reviewers: User bob (want Team maintainers, User alice)",
        "prevent_self_review: true (want false)",
        "deployment policy: null (want custom tag policies)",
    ]


def test_environment_policies(gh: Gh, runner: FakeRunner) -> None:
    """Protected-branch and custom policies are compared."""
    runner.json(
        f"repos/{FULL}/environments/release",
        {"protection_rules": [], "deployment_branch_policy": {"protected_branches": True}},
    )
    check = {
        "type": "environments",
        "name": "release",
        "deployment_policy": {"type": "protected_branches"},
    }
    ctx, item = make_ctx(gh, check)
    assert check_environments(ctx, item) == []
    check["deployment_policy"] = {"type": "branch", "names": ["main"]}
    runner.json(
        f"repos/{FULL}/environments/release",
        {"deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True}},
    )
    runner.pages(
        f"repos/{FULL}/environments/release/deployment-branch-policies?per_page=100",
        {"branch_policies": [{"name": "dev"}]},
    )
    ctx, item = make_ctx(gh, check)
    assert check_environments(ctx, item) == ["deployment policies: branch dev (want branch main)"]
    check["deployment_policy"] = {"type": "protected_branches"}
    ctx, item = make_ctx(gh, check)
    assert check_environments(ctx, item)[0].startswith("deployment policy: {")
    check = {"type": "environments", "name": "release", "reviewers": []}
    ctx, item = make_ctx(gh, check)
    assert check_environments(ctx, item) == []


def test_environment_missing_or_failing(gh: Gh, runner: FakeRunner) -> None:
    """A missing environment is a gap; other errors propagate."""
    ctx, item = make_ctx(gh, ENV)
    assert check_environments(ctx, item) == ["environment `release` missing"]
    runner.error(f"repos/{FULL}/environments/release", "gh: Forbidden (HTTP 403)")
    with pytest.raises(GhError):
        check_environments(ctx, item)


# names_present


def _names(runner: FakeRunner, path: str, key: str, *names: str) -> None:
    """Answer a secrets or variables listing.

    Args:
        runner: The fake runner.
        path: The path below the repository.
        key: ``secrets`` or ``variables``.
        names: The names.
    """
    runner.pages(f"repos/{FULL}/{path}?per_page=100", {key: [{"name": n} for n in names]})


def test_names_present(gh: Gh, runner: FakeRunner) -> None:
    """Names count in any listed scope; repo secrets can be forbidden."""
    _names(runner, "actions/secrets", "secrets", "TOKEN")
    _names(runner, "actions/organization-secrets", "secrets", "ORG_TOKEN")
    _names(runner, "environments/release/secrets", "secrets")
    _names(runner, "actions/variables", "variables")
    _names(runner, "actions/organization-variables", "variables", "ORG")
    _names(runner, "environments/release/variables", "variables")
    check = {
        "type": "names_present",
        "secrets": ["TOKEN", "ORG_TOKEN", "OTHER"],
        "variables": ["ORG", "NAME"],
        "environment": "release",
        "forbid_repo_secrets": True,
    }
    ctx, item = make_ctx(gh, check)
    assert check_names_present(ctx, item) == [
        "secrets missing: OTHER",
        "variables missing: NAME",
        "repository secrets that should be org secrets: TOKEN",
    ]
    ctx, item = make_ctx(gh, {"type": "names_present", "variables": ["ORG"], "scopes": ["org"]})
    assert check_names_present(ctx, item) == []
    ctx, item = make_ctx(gh, {"type": "names_present", "secrets": ["ORG_TOKEN"]})
    assert check_names_present(ctx, item) == []
    assert not any("environments" in call[-1] for call in runner.calls[-2:])


# labels and issues


LABELS_YML = {
    "repositories": ["alpha", "Beta"],
    "labels": [
        {"name": "type: bug", "color": "#0075CA", "description": "Broken"},
        {"name": "priority: high", "color": "7213b2", "description": "Urgent"},
    ],
    "temporary": [{"name": "wp: 1"}],
}

LABELS: dict[str, Any] = {
    "type": "labels",
    "source": {"repo": f"{ORG}/.github", "path": "labels.yml", "ref": "main"},
    "sets": ["labels", "temporary"],
    "require_listed": True,
}


def test_labels(gh: Gh, runner: FakeRunner) -> None:
    """Missing, differing and stray labels are gaps; the source is read once."""
    runner.raw(f"{ORG}/.github", "labels.yml", "main", yaml.safe_dump(LABELS_YML))
    runner.pages(
        f"repos/{FULL}/labels?per_page=100",
        [
            {"name": "Type: bug", "color": "0075ca", "description": "Broken"},
            {"name": "wp: 1", "color": "", "description": None},
            {"name": "bug", "color": "d73a4a"},
        ],
    )
    ctx, item = make_ctx(gh, LABELS)
    assert check_labels(ctx, item) == [
        "labels missing (1): priority: high",
        "labels differ in case, colour or description (1): type: bug",
        "stray labels (1): bug",
    ]
    ctx, item = make_ctx(gh, dict(LABELS, forbid_strays=False))
    ctx.cache.update({})
    assert check_labels(ctx, item)[-1].startswith("labels differ")


def test_labels_not_listed(gh: Gh, runner: FakeRunner) -> None:
    """An unlisted repository is a gap; without require_listed it isn't."""
    runner.raw(f"{ORG}/.github", "labels.yml", "main", "labels: []\ntemporary: []")
    runner.pages(f"repos/{FULL}/labels?per_page=100", [])
    ctx, item = make_ctx(gh, LABELS)
    assert check_labels(ctx, item) == [f"not listed in `repositories` of {ORG}/.github:labels.yml"]
    ctx, item = make_ctx(gh, dict(LABELS, require_listed=False))
    assert check_labels(ctx, item) == []


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (None, "not found"),
        ("a: [", "not a YAML mapping"),
        ("labels: x\ntemporary: []", "labels: expected a list"),
        ("labels: [{color: x}]\ntemporary: []", "entry without a name"),
    ],
)
def test_labels_bad_source(gh: Gh, runner: FakeRunner, text: str | None, message: str) -> None:
    """A missing or malformed labels source means not checked."""
    if text is not None:
        runner.raw(f"{ORG}/.github", "labels.yml", "main", text)
    ctx, item = make_ctx(gh, LABELS)
    with pytest.raises(NotChecked, match=message):
        check_labels(ctx, item)


def test_labels_source_cache(gh: Gh, runner: FakeRunner) -> None:
    """The labels source is read once per run."""
    runner.raw(f"{ORG}/.github", "labels.yml", "main", "labels: []\ntemporary: []")
    runner.pages(f"repos/{FULL}/labels?per_page=100", [])
    ctx, item = make_ctx(gh, dict(LABELS, require_listed=False))
    check_labels(ctx, item)
    check_labels(ctx, item)
    assert sum("contents/labels.yml" in call[-1] for call in runner.calls) == 1


def test_issue_labels(gh: Gh, runner: FakeRunner) -> None:
    """Open issues (not PRs) without a label of each prefix are listed."""
    runner.pages(
        f"repos/{FULL}/issues?state=open&per_page=100",
        [
            {"number": 1, "labels": [{"name": "type: bug"}, {"name": "priority: low"}]},
            {"number": 2, "labels": [{"name": "type: bug"}]},
            {"number": 3, "pull_request": {}, "labels": []},
            {"number": 4},
        ],
    )
    check = {"type": "issue_labels", "required_prefixes": ["type:", "priority:"]}
    ctx, item = make_ctx(gh, check)
    assert check_issue_labels(ctx, item) == [
        "open issues without a type: / priority: label (2): #2, #4"
    ]
    runner.pages(f"repos/{FULL}/issues?state=open&per_page=100", [])
    assert check_issue_labels(ctx, item) == []


def test_issue_labels_errors(gh: Gh, runner: FakeRunner) -> None:
    """Disabled issues (HTTP 410) are no gap; other errors propagate."""
    path = f"repos/{FULL}/issues?state=open&per_page=100"
    check = {"type": "issue_labels", "required_prefixes": ["type:"]}
    ctx, item = make_ctx(gh, check)
    runner.error(path, "gh: Issues are disabled (HTTP 410)")
    assert check_issue_labels(ctx, item) == []
    runner.error(path, "gh: Server Error (HTTP 500)")
    with pytest.raises(GhError):
        check_issue_labels(ctx, item)


# community profile, external, confirmed


def test_community_profile(gh: Gh, runner: FakeRunner) -> None:
    """Required files and fields, and a minimum health percentage."""
    runner.json(
        f"repos/{FULL}/community/profile",
        {
            "health_percentage": 42,
            "description": "",
            "files": {"license": {"key": "mit"}, "readme": None},
        },
    )
    check = {"type": "community_profile", "require": ["license", "readme", "description"]}
    ctx, item = make_ctx(gh, dict(check, min_health=50))
    assert check_community_profile(ctx, item) == [
        "community profile lacks: readme, description",
        "health percentage 42 (want ≥ 50)",
    ]
    ctx, item = make_ctx(gh, dict(check, require=["license"]))
    assert check_community_profile(ctx, item) == []


def test_external(gh: Gh) -> None:
    """A public API is read with the repository's vars filled in."""
    seen: list[str] = []

    def fetch(url: str) -> dict[str, Any]:
        seen.append(url)
        return {"default_branch": "dev"}

    check = {
        "type": "external",
        "url": "https://x.org/p/{slug}/",
        "expect": {"default_branch": "main"},
    }
    ctx, item = make_ctx(gh, check, repo={"status": "testbed", "vars": {"slug": "s"}})
    ctx.fetch = fetch
    assert check_external(ctx, item) == ['default_branch: "dev" (want "main")']
    assert seen == ["https://x.org/p/s/"]
    ctx, item = make_ctx(gh, {"type": "external", "url": "https://x.org/p/{slug}/"})
    with pytest.raises(NotChecked, match="no value for slug in `vars` of repository `alpha`"):
        check_external(ctx, item)
    ctx, item = make_ctx(gh, {"type": "external", "url": "https://x.org/"})
    assert check_external(ctx, item) == []


def test_confirmed(gh: Gh) -> None:
    """Missing and expired confirmations are gaps."""
    check = {"type": "confirmed", "question": "Is it so?"}
    ctx, item = make_ctx(gh, check)
    assert check_confirmed(ctx, item) == ["not confirmed: Is it so?"]
    confirmation = {"item": "x.item", "by": "alice", "date": "2026-01-01", "evidence": "e"}
    repo = {"status": "testbed", "confirmations": [dict(confirmation, expires="2026-11-30")]}
    ctx, item = make_ctx(gh, check, repo=repo)
    assert check_confirmed(ctx, item) == [
        "confirmation by alice of 2026-01-01 expired on 2026-11-30: Is it so?"
    ]
    repo = {"status": "testbed", "confirmations": [dict(confirmation, expires="2026-12-01")]}
    ctx, item = make_ctx(gh, check, repo=repo)
    assert check_confirmed(ctx, item) == []


def test_repo_settings_without_admin(gh: Gh, runner: FakeRunner) -> None:
    """A response that says the caller isn't admin means not checked."""
    default_branch(runner, permissions={"admin": False}, allow_merge_commit=True)
    ctx, item = make_ctx(gh, {"type": "repo_settings", "equals": {"allow_merge_commit": False}})
    with pytest.raises(NotChecked, match="no admin access"):
        check_repo_settings(ctx, item)


def test_rulesets_bypass_not_in_response(gh: Gh, runner: FakeRunner) -> None:
    """Without bypass actors in the response, the comparison isn't checked."""
    _rulesets(runner, [])
    runner.json(f"repos/{FULL}/rulesets/7", {"id": 7, "name": "main"})
    check = {"type": "rulesets", "reference": {"main": "r.json"}, "compare_bypass": True}
    ctx, item = make_ctx(gh, check, tier="admin")
    ctx.cache["ruleset-reference:r.json"] = {"name": "main", "bypass_actors": []}
    with pytest.raises(NotChecked, match="no bypass actors"):
        check_rulesets(ctx, item)
    # A definite gap wins; the unchecked part is a detail
    check["by_default_branch"] = {"main": ["main", "release"]}
    ctx, item = make_ctx(gh, check, tier="admin")
    ctx.cache["ruleset-reference:r.json"] = {"name": "main", "bypass_actors": []}
    assert check_rulesets(ctx, item) == [
        "rulesets missing: release",
        "not checked: ruleset `main`: no bypass actors in the response (admin?)",
    ]


def test_subset_empty_list() -> None:
    """An expected empty list only matches an empty list."""
    assert subset_mismatches({"exclude": []}, {"exclude": []}) == []
    assert subset_mismatches({"exclude": []}, {"exclude": ["refs/heads/main"]}) == [
        'exclude: ["refs/heads/main"] (want [])'
    ]


def test_endpoint_absent_needs_admin(gh: Gh, runner: FakeRunner) -> None:
    """For admin items, a 404 is trusted only with admin access."""
    runner.error(f"repos/{FULL}/hooks", "gh: Not Found (HTTP 404)")
    check = {"type": "endpoint", "path": "repos/{repo}/hooks", "expect_status": "absent"}
    default_branch(runner, permissions={"admin": False})
    ctx, item = make_ctx(gh, check, tier="admin")
    with pytest.raises(NotChecked, match="without admin access"):
        check_endpoint(ctx, item)
    default_branch(runner, permissions={"admin": True})
    ctx, item = make_ctx(gh, check, tier="admin")
    assert check_endpoint(ctx, item) == []
