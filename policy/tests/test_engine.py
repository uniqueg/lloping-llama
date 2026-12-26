"""Tests of the engine: the sample spec against recorded API responses."""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any

import pytest
from conftest import (
    DECISIONS,
    ORG,
    SAMPLE_SPEC,
    TODAY,
    FakeRunner,
    decision_data,
    docs_fetch,
    item_data,
    make_spec,
    serve_decisions,
    spec_data,
)
from test_status_diff import git

from repo_policy.decisions import load_decisions
from repo_policy.engine import CLASSIFY, PRIVATE_REPOS, Engine, Result, Run
from repo_policy.gh import Gh
from repo_policy.spec import Spec, load


@pytest.fixture
def sample(gh: Gh) -> Spec:
    """Return the sample spec.

    Args:
        gh: The client.

    Returns:
        The spec.
    """
    return load(str(SAMPLE_SPEC), gh, TODAY)


def _statuses(run: Run) -> dict[str, dict[str, str]]:
    """Return the statuses of a run by repository and item.

    Args:
        run: The run.

    Returns:
        Status by item ID, by repository.
    """
    found: dict[str, dict[str, str]] = {}
    for result in run.results:
        found.setdefault(result.repo, {})[result.item] = result.status
    return found


def test_sample_org(recorded: FakeRunner, gh: Gh, sample: Spec) -> None:
    """Every repository of the sample org gets the expected results."""
    decisions = load_decisions(DECISIONS, gh, TODAY)
    run = Engine(sample, gh, TODAY, tier="admin", fetch=docs_fetch, decisions=decisions).run()
    statuses = _statuses(run)
    assert statuses["app"] == {
        "branching.model": "ok",
        "settings.merge": "gap",
        "rulesets.set": "ok",
        "rulesets.bypass": "ok",
        "environments.release": "ok",
        "secrets.release": "ok",
        "security.immutable-releases": "ok",
        "labels.set": "ok",
        "issues.labelled": "gap",
        "ci.gate": "ok",
        "dependabot.config": "ok",
        "security.dockerignore": "ok",
        "community.no-overrides": "ok",
        "citation.file": "ok",
        "community.profile": "ok",
        "docs.published": "ok",
        "publish.pypi": "ok",
        "release.readiness": "ok",
        "release.dry-run": "ok",
    }
    assert statuses["tool"] == {
        "settings.merge": "not-checked",
        "labels.set": "gap",
        "issues.labelled": "ok",
        "ci.gate": "gap",
        "dependabot.config": "gap",
        "community.no-overrides": "gap",
        "community.profile": "ok",
        "release.readiness": "not-checked",
        "release.dry-run": "gap",
    }
    assert statuses["ui"]["branching.model"] == "excepted"
    assert statuses["ui"]["secrets.release"] == "not-checked"
    assert [s for s in statuses["ui"].values()].count("gap") == 6
    assert statuses["old-lib"] == {"lifecycle.dormant": "ok", "security.dockerignore": "ok"}
    assert statuses["legacy"] == {"lifecycle.archived": "ok"}
    assert statuses["newthing"] == {
        "lifecycle.classify": "gap",
        "labels.set": "gap",
        "community.no-overrides": "ok",
        "community.profile": "ok",
        "release.readiness": "ok",
        "release.dry-run": "gap",
    }
    assert "gone" not in statuses
    assert run.private_repos == set()
    assert run.exit_code() == 1
    by_key = {(r.repo, r.item): r for r in run.results}
    assert by_key["app", "publish.pypi"].note == (
        "confirmed by alice on 2026-10-01 (PyPI project settings, publisher release.yml / "
        "environment release); expires 2027-04-01"
    )
    assert (
        by_key["app", "settings.merge"]
        .fix["command"]
        .startswith(f"gh api -X PATCH repos/{ORG}/app ")
    )
    assert by_key["ui", "branching.model"].exception == {
        "reason": "Extra deployment branches until the maintainers agree on a migration",
        "decision": "D-1",
        "expires": "2027-03-31",
        "record": {
            "question": "Is `ui` excepted from `branching.model` (extra deployment branches) until "
            "the maintainers agree on a migration?",
            "by": "alice",
            "date": "2026-10-05",
            "expires": "2027-03-31",
            "source": DECISIONS,
        },
    }
    # Only GET requests were made
    assert all(call[2:4] == ["--method", "GET"] for call in recorded.calls)


def test_release_gate_and_public_tier(recorded: FakeRunner, gh: Gh, sample: Spec) -> None:
    """The release gate checks only release-blocking items; admin items aren't checked."""
    run = Engine(sample, gh, TODAY, tier="public", gate="release", fetch=docs_fetch).run(["app"])
    statuses = _statuses(run)["app"]
    assert statuses == {
        "branching.model": "ok",
        "rulesets.set": "ok",
        "environments.release": "ok",
        "secrets.release": "not-checked",
        "security.immutable-releases": "not-checked",
        "ci.gate": "ok",
        "security.dockerignore": "ok",
        "citation.file": "ok",
        "publish.pypi": "ok",
        "release.readiness": "ok",
        "release.dry-run": "ok",
    }
    assert run.results[3].details == ["needs tier admin"]
    assert run.exit_code() == 3


def test_all_gate_lists_na(recorded: FakeRunner, gh: Gh, sample: Spec) -> None:
    """The gate all lists items that don't apply as n/a."""
    run = Engine(sample, gh, TODAY, tier="admin", gate="all", fetch=docs_fetch).run(
        ["tool", "legacy"]
    )
    statuses = _statuses(run)
    assert statuses["tool"]["branching.model"] == "n/a"
    assert len(statuses["tool"]) == len(sample.checked_items)
    assert statuses["legacy"]["lifecycle.archived"] == "ok"
    assert set(list(statuses["legacy"].values())[1:]) == {"n/a"}


def test_clean_run(runner: FakeRunner, gh: Gh) -> None:
    """A run without gaps or unchecked items exits 0."""
    runner.load("others.json")
    spec = make_spec(spec_data(repos={"newthing": {"status": "prototype"}}, items=[]))
    run = Engine(spec, gh, TODAY).run(["newthing"], items=[])
    assert run.results == []
    assert run.exit_code() == 0


def test_unknown_named_repo(runner: FakeRunner, gh: Gh) -> None:
    """A named repository that the spec lacks is a classify gap."""
    spec = make_spec(spec_data(items=[]))
    run = Engine(spec, gh, TODAY).run(["Other"])
    result = run.results[0]
    assert (result.repo, result.item, result.status) == ("Other", "lifecycle.classify", "gap")


def test_files_tier_skips_org_listing(gh: Gh, runner: FakeRunner, tmp_path: Path) -> None:
    """At tier files, nothing is listed and API items aren't checked."""
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", "README.md")
    items = [
        item_data(id="readme", tier="files", check={"type": "file", "path": "README.md"}),
        item_data(
            id="api", tier="public", check={"type": "community_profile", "require": ["readme"]}
        ),
        item_data(id="cmd", fix={"class": "owner-command", "command": "x {default_branch} {repo}"}),
    ]
    repos = {"alpha": {"status": "production"}, "old": {"status": "archived"}}
    spec = make_spec(spec_data(items=items, repos=repos))
    run = Engine(spec, gh, TODAY, tier="files").run(["alpha", "old"], clone=tmp_path)
    statuses = _statuses(run)
    assert statuses["alpha"] == {"readme": "ok", "api": "not-checked", "cmd": "ok"} | {
        "release.readiness": "not-checked",
        "release.dry-run": "not-checked",
    }
    assert statuses["old"] == {"lifecycle.archived": "not-checked"}
    assert run.results[2].fix["command"] == "x {default_branch} {repo}"
    assert runner.calls == []


def test_clone_with_api_tier(gh: Gh, runner: FakeRunner, tmp_path: Path) -> None:
    """With a clone, file checks of a higher tier run locally."""
    items = [item_data(id="readme", tier="public", check={"type": "file", "path": "README.md"})]
    spec = make_spec(spec_data(items=items))
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "README.md").write_text("untracked", encoding="utf-8")
    run = Engine(spec, gh, TODAY, tier="files").run(["alpha"], clone=tmp_path)
    assert run.results[0].status == "gap"
    run = Engine(spec, gh, TODAY, tier="files").run(["alpha"], clone=tmp_path / "none")
    assert run.results[0].status == "not-checked"


def test_changed_paths(gh: Gh, runner: FakeRunner, tmp_path: Path) -> None:
    """With changed files, only items covering them run; archived repos are skipped."""
    items = [
        item_data(id="ci", tier="files", paths=[".github/workflows/*.yml"]),
        item_data(id="other", tier="files", paths=["docs/**"]),
        item_data(id="none", tier="files"),
    ]
    repos = {"alpha": {"status": "production"}, "old": {"status": "archived"}}
    spec = make_spec(spec_data(items=items, repos=repos))
    engine = Engine(spec, gh, TODAY, tier="files")
    run = engine.run(["alpha", "old"], clone=tmp_path, changed=[".github/workflows/ci.yml"])
    assert [(r.repo, r.item) for r in run.results] == [("alpha", "ci")]


def test_archived_gap_and_error(gh: Gh, runner: FakeRunner) -> None:
    """An archived entry that GitHub doesn't archive is a gap; errors aren't checked."""
    spec = make_spec(spec_data(repos={"alpha": {"status": "archived"}}, items=[]))
    runner.json(f"repos/{ORG}/alpha", {"archived": False})
    [result] = Engine(spec, gh, TODAY).run(["alpha"]).results
    assert (result.status, result.details) == ("gap", ["the spec says archived, GitHub doesn't"])
    runner.error(f"repos/{ORG}/alpha", "gh: Server Error (HTTP 500)")
    [result] = Engine(spec, gh, TODAY).run(["alpha"]).results
    assert result.status == "not-checked"


def test_check_errors_become_not_checked(gh: Gh, runner: FakeRunner) -> None:
    """Failed requests and odd data don't abort the run."""
    items = [
        item_data(id="err", check={"type": "endpoint", "path": "repos/{repo}/hooks"}),
        item_data(id="odd", check={"type": "community_profile", "require": ["readme"]}),
        item_data(
            id="nc",
            check={"type": "external", "url": "https://x.org/{slug}"},
            fix={"class": "ui-only", "path": "Settings of {default_branch}"},
        ),
        item_data(id="repo", check={"type": "repo_settings", "equals": {"x": 1}}),
    ]
    spec = make_spec(spec_data(items=items))
    runner.error(f"repos/{ORG}/alpha/hooks", "gh: Forbidden (HTTP 403)")
    runner.json(f"repos/{ORG}/alpha/community/profile", [])
    runner.json(f"repos/{ORG}/alpha", [])
    run = Engine(spec, gh, TODAY).run(["alpha"], items=[item["id"] for item in items])
    assert [r.status for r in run.results] == ["not-checked"] * 4
    assert run.results[0].details[0].startswith("request failed:")
    assert run.results[1].details[0].startswith("unexpected data: AttributeError")
    assert run.results[2].details[0].startswith("no value for slug")
    assert run.results[2].fix["path"] == "Settings of {default_branch}"
    assert run.results[3].details[0].endswith("not a repository object")


def test_exceptions(gh: Gh, runner: FakeRunner) -> None:
    """Exceptions turn gaps into excepted or exception-expired; unused ones are noted."""
    items = [
        item_data(id="a", check={"type": "file", "path": "A"}),
        item_data(id="b", check={"type": "file", "path": "B"}),
        item_data(id="c", check={"type": "file", "path": "C"}),
    ]
    exceptions = [
        {"item": "a", "reason": "later", "decision": "D-1", "expires": "2026-12-01"},
        {"item": "b", "reason": "later", "decision": "D-1", "expires": "2026-11-30"},
        {"item": "c", "reason": "later", "decision": "D-1", "expires": "2027-01-15"},
    ]
    serve_decisions(
        runner,
        {"D-1": decision_data(question="Is alpha excepted from (a) and (b)?", items=["a", "b"])},
    )
    spec = make_spec(
        spec_data(items=items, repos={"alpha": {"status": "testbed", "exceptions": exceptions}})
    )
    runner.json(f"repos/{ORG}/alpha", {"default_branch": "main"})
    runner.raw(f"{ORG}/alpha", "C", "main", "x")
    run = Engine(spec, gh, TODAY, decisions=load_decisions(DECISIONS, gh, TODAY)).run(
        ["alpha"], items=["a", "b", "c"]
    )
    assert [r.status for r in run.results] == ["excepted", "exception-expired", "ok"]
    assert run.results[2].note == "met: the exception is no longer needed"
    assert run.expiring == [
        {
            "repo": "alpha",
            "item": "a",
            "kind": "exception",
            "expires": "2026-12-01",
            "days_left": 0,
            "visibility": "public",
        }
    ]
    assert run.exit_code() == 1


def test_expiring_in_sample(recorded: FakeRunner, gh: Gh) -> None:
    """Exceptions and confirmations within 30 days of expiry are listed."""
    day = datetime.date(2027, 3, 15)
    spec = load(str(SAMPLE_SPEC), gh, day)
    run = Engine(spec, gh, day, tier="admin", fetch=docs_fetch).run(["app", "ui"])
    assert [(e["repo"], e["kind"], e["days_left"]) for e in run.expiring] == [
        ("app", "confirmation", 17),
        ("ui", "exception", 16),
    ]


def test_to_json_public_only() -> None:
    """Public-only output drops private results and expiring entries, counting them."""
    run = Run(org=ORG, spec="s", date=TODAY, gate="align", tier="admin")
    run.results = [
        Result(repo="a", item="pub", title="t", status="gap"),
        Result(repo="a", item="priv", title="t", status="gap", visibility="private"),
        Result(repo="b", item="priv", title="t", status="ok", visibility="private"),
        Result(repo="b", item="priv2", title="t", status="ok", visibility="private"),
    ]
    run.expiring = [
        {"repo": "a", "item": "priv", "visibility": "private"},
        {"repo": "a", "item": "pub", "visibility": "public"},
    ]
    data = run.to_json(public_only=True)
    assert [r["item"] for r in data["results"]] == ["pub"]
    assert data["private_counts"] == {"a": {"gap": 1}, "b": {"ok": 2}}
    assert data["expiring"] == [{"repo": "a", "item": "pub", "visibility": "public"}]
    full = run.to_json()
    assert (len(full["results"]), full["private_counts"], full["format"]) == (
        4,
        {},
        "repo-policy-results",
    )


def test_files_tier_lists_spec_repos_only(gh: Gh, runner: FakeRunner) -> None:
    """Without names at tier files, the spec's repositories are the targets."""
    spec = make_spec(
        spec_data(items=[], repos={"b": {"status": "testbed"}, "A": {"status": "testbed"}})
    )
    targets = Engine(spec, gh, TODAY, tier="files").targets([])
    assert [(entry.name, unknown) for entry, unknown in targets] == [("A", False), ("b", False)]
    assert runner.calls == []


def test_private_repositories_are_hidden(gh: Gh, runner: FakeRunner) -> None:
    """Public-only output names no non-public repository, listed or unreadable."""
    runner.pages(
        f"orgs/{ORG}/repos?type=all&per_page=100",
        [
            {"name": "secret-x", "private": True},
            {"name": "internal-y", "private": False, "visibility": "internal"},
            {"name": "open", "private": False, "visibility": "public"},
        ],
    )
    runner.json(f"repos/{ORG}/alpha", {"private": False, "visibility": "public"})
    spec = make_spec(
        spec_data(items=[], repos={"alpha": {"status": "testbed"}, "beta": {"status": "testbed"}})
    )
    run = Engine(spec, gh, TODAY).run()
    run.expiring = [{"repo": "secret-x", "item": "x", "visibility": "public"}]
    data = run.to_json(public_only=True)
    assert {r["repo"] for r in data["results"]} == {"alpha", "open"}
    assert [r["repo"] for r in data["results"] if r["item"] == CLASSIFY] == ["open"]
    # Two unclassified repositories; the release items of three can't be read
    assert data["private_counts"][PRIVATE_REPOS] == {"gap": 2, "not-checked": 6}
    assert set(data["private_counts"]) == {PRIVATE_REPOS, "alpha", "open"}
    assert data["expiring"] == []
    assert run.private_repos == {"beta", "internal-y", "secret-x"}
    assert "secret-x" not in json.dumps(data)


def test_run_items_and_public_repos_only(gh: Gh, runner: FakeRunner) -> None:
    """Item filters and public_repos_only limit what a run checks."""
    items = [
        item_data(id="a", check={"type": "file", "path": "A"}),
        item_data(id="b", check={"type": "file", "path": "B"}),
    ]
    spec = make_spec(
        spec_data(
            items=items, repos={"alpha": {"status": "testbed"}, "secret": {"status": "testbed"}}
        )
    )
    runner.json(f"repos/{ORG}/alpha", {"private": False, "default_branch": "main"})
    runner.json(f"repos/{ORG}/secret", {"private": True, "default_branch": "main"})
    run = Engine(spec, gh, TODAY).run(["alpha", "secret"], items={"b"}, public_repos_only=True)
    assert [(r.repo, r.item) for r in run.results] == [("alpha", "b")]
    assert run.private_repos == {"secret"}
    assert not [call for call in runner.calls if "secret/contents" in call[-1]]


def _dormant_routes(runner: FakeRunner, commits: list[dict[str, Any]]) -> None:
    """Answer the activity requests of a dormant ``alpha`` (cutoff 2026-06-02).

    Args:
        runner: The fake runner.
        commits: The commits after the cutoff.
    """
    runner.json(f"repos/{ORG}/alpha/commits?since=2026-06-02T00:00:00Z&per_page=100", commits)
    runner.json(f"repos/{ORG}/alpha/pulls?state=all&sort=updated&direction=desc&per_page=100", [])


def test_dormant_activity(gh: Gh, runner: FakeRunner) -> None:
    """New activity on a dormant repository is a revive? gap; none is ok."""
    repos = {"alpha": {"status": "dormant", "since": "2026-06-01"}}
    spec = make_spec(spec_data(repos=repos, items=[]))
    commit = {
        "sha": "a" * 40,
        "commit": {"author": {"name": "Alice"}, "committer": {"date": "2026-11-19T10:00:00Z"}},
        "author": {"login": "alice", "type": "User"},
    }
    _dormant_routes(runner, [commit])
    [result] = Engine(spec, gh, TODAY).run(["alpha"]).results
    assert (result.item, result.status, result.release_blocking) == (
        "lifecycle.dormant",
        "gap",
        False,
    )
    assert result.details == [
        "1 commit on the default branch since 2026-06-02 (latest aaaaaaa on 2026-11-19)"
    ]
    assert result.fix["class"] == "maintainer"
    _dormant_routes(runner, [])
    [result] = Engine(spec, gh, TODAY).run(["alpha"]).results
    assert (result.status, result.details) == ("ok", [])


DORMANT_COMMITS = f"repos/{ORG}/alpha/commits?since=2026-09-02T00:00:00Z&per_page=100"


@pytest.mark.parametrize(
    ("commits", "detail"),
    [
        (None, f"request failed: {DORMANT_COMMITS}: gh: Server Error (HTTP 500)"),
        ([{}], "unexpected data: KeyError: 'commit'"),
    ],
)
def test_dormant_not_checked(
    gh: Gh, runner: FakeRunner, commits: list[dict[str, Any]] | None, detail: str
) -> None:
    """Failed reads and odd data make the dormant item not checked, not a crash."""
    spec = make_spec(spec_data(repos={"alpha": {"status": "dormant"}}, items=[]))
    if commits is None:
        runner.error(DORMANT_COMMITS, "gh: Server Error (HTTP 500)")
    else:
        runner.json(DORMANT_COMMITS, commits)
    [result] = Engine(spec, gh, TODAY).run(["alpha"]).results
    assert (result.status, result.details) == ("not-checked", [detail])


def test_dormant_bots_only_not_checked(gh: Gh, runner: FakeRunner) -> None:
    """Bot activity up to the read cap is reported as not checked."""
    spec = make_spec(spec_data(repos={"alpha": {"status": "dormant"}}, items=[]))
    bot = {
        "sha": "b" * 40,
        "commit": {"author": {"name": "x"}, "committer": {"date": "2026-11-19T10:00:00Z"}},
        "author": {"login": "dependabot[bot]", "type": "Bot"},
    }
    runner.json(DORMANT_COMMITS, [bot] * 100)
    for number in range(2, 6):
        runner.json(f"{DORMANT_COMMITS}&page={number}", [bot] * 100)
    runner.json(f"repos/{ORG}/alpha/pulls?state=all&sort=updated&direction=desc&per_page=100", [])
    [result] = Engine(spec, gh, TODAY).run(["alpha"]).results
    assert result.status == "not-checked"
    assert result.details[0].startswith("the 500 newest commits since 2026-09-02 are all by bots")


def test_dormant_tier_files(gh: Gh, runner: FakeRunner) -> None:
    """At tier files the dormant item isn't checked."""
    spec = make_spec(spec_data(repos={"alpha": {"status": "dormant"}}, items=[]))
    [result] = Engine(spec, gh, TODAY, tier="files").run(["alpha"]).results
    assert (result.status, result.details) == ("not-checked", ["needs tier public"])
    assert runner.calls == []


def test_dormant_left_out(gh: Gh, runner: FakeRunner, tmp_path: Path) -> None:
    """The release gate and changed files (the soft gate) leave the dormant item out."""
    spec = make_spec(spec_data(repos={"alpha": {"status": "dormant"}}, items=[]))
    assert Engine(spec, gh, TODAY, gate="release").run(["alpha"]).results == []
    run = Engine(spec, gh, TODAY, tier="files").run(["alpha"], clone=tmp_path, changed=["x"])
    assert run.results == []
