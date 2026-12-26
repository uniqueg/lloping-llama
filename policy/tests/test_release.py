"""Tests of the built-in release items: readiness and the first release's dry run."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import ORG, TODAY, FakeRunner, item_data, make_spec, spec_data

from repo_policy.engine import Engine, Result
from repo_policy.gh import Gh
from repo_policy.spec import DRY_RUN, READINESS, SpecError

ALPHA = f"repos/{ORG}/alpha"
FORK = "alice/alpha"
TAG = {"object": {"type": "commit", "sha": "a" * 40}}
RUN = f"https://github.com/{FORK}/actions/runs/42"


def _check(gh: Gh, item: str, spec: dict[str, Any] | None = None, **entry: Any) -> Result:  # noqa: ANN401
    """Check one built-in item of ``alpha`` at the release gate.

    Args:
        gh: The client.
        item: The item ID.
        spec: Further top-level keys of the spec.
        entry: Further fields of the repository entry.

    Returns:
        The result.
    """
    repos = {"alpha": {"status": "testbed", **entry}}
    parsed = make_spec(spec_data(repos=repos, **(spec or {})))
    [result] = Engine(parsed, gh, TODAY, gate="release").run(["alpha"], items={item}).results
    return result


def _repo(runner: FakeRunner, admin: bool = True) -> None:
    """Answer the repository object of ``alpha``.

    Args:
        runner: The fake runner.
        admin: Whether the caller is an admin of it.
    """
    runner.json(
        ALPHA, {"private": False, "default_branch": "main", "permissions": {"admin": admin}}
    )


def test_readiness_needs_workflow_and_environment(gh: Gh, runner: FakeRunner) -> None:
    """With immutable releases on, both must exist, whatever tags there are."""
    _repo(runner)
    runner.json(f"{ALPHA}/immutable-releases", {"enabled": True})
    result = _check(gh, READINESS)
    assert (result.status, result.release_blocking) == ("gap", True)
    assert result.details == [
        "immutable releases are on, but the workflow `.github/workflows/release.yml` is missing",
        "immutable releases are on, but the environment `release` is missing",
    ]
    runner.raw(f"{ORG}/alpha", ".github/workflows/release.yml", "main", "name: Release\n")
    assert _check(gh, READINESS).details == [
        "immutable releases are on, but the environment `release` is missing"
    ]
    runner.json(f"{ALPHA}/environments/release", {"name": "release"})
    assert _check(gh, READINESS).status == "ok"


def test_readiness_without_immutable_releases(gh: Gh, runner: FakeRunner) -> None:
    """Immutable releases off (also as an admin's HTTP 404) need nothing."""
    _repo(runner)
    assert _check(gh, READINESS).status == "ok"
    runner.json(f"{ALPHA}/immutable-releases", {"enabled": False})
    assert _check(gh, READINESS).status == "ok"


@pytest.mark.parametrize("error", ["gh: Not Found (HTTP 404)", "gh: Forbidden (HTTP 403)"])
def test_readiness_unknown(gh: Gh, runner: FakeRunner, error: str) -> None:
    """Without admin access, missing parts are reported as not checked, never ok."""
    _repo(runner, admin=False)
    runner.error(f"{ALPHA}/immutable-releases", error)
    result = _check(gh, READINESS)
    assert result.status == "not-checked"
    assert "can't tell whether immutable releases are on" in result.details[0]
    assert "the environment `release` is missing" in result.details[0]


def test_readiness_environment_error(gh: Gh, runner: FakeRunner) -> None:
    """A failed read of the environment isn't a missing environment."""
    _repo(runner)
    runner.error(f"{ALPHA}/environments/release", "gh: Server Error (HTTP 500)")
    assert _check(gh, READINESS).status == "not-checked"


def test_release_settings(gh: Gh, runner: FakeRunner) -> None:
    """The spec can name another workflow and environment."""
    _repo(runner)
    runner.json(f"{ALPHA}/immutable-releases", {"enabled": True})
    release = {"workflow": ".github/workflows/publish.yml", "environment": "prod"}
    details = _check(gh, READINESS, {"release": release}).details
    assert "`.github/workflows/publish.yml`" in details[0]
    assert "`prod`" in details[1]


def _dry_run(evidence: str = RUN, expires: str = "2027-05-01") -> list[dict[str, Any]]:
    """Return the confirmation that records a dry run.

    Args:
        evidence: The evidence.
        expires: The confirmation's expiry.

    Returns:
        The confirmations of the repository entry.
    """
    return [
        {
            "item": DRY_RUN,
            "by": "alice",
            "date": "2026-11-20",
            "evidence": evidence,
            "expires": expires,
        }
    ]


def _fork_run(runner: FakeRunner, **changes: Any) -> None:  # noqa: ANN401
    """Answer the API for the fork and its workflow run.

    Args:
        runner: The fake runner.
        changes: Fields of the run to replace.
    """
    runner.json(f"{ALPHA}/releases?per_page=100", [])
    runner.json(f"repos/{FORK}", {"fork": True, "source": {"full_name": f"{ORG}/alpha"}})
    runner.json(f"repos/{FORK}/git/ref/tags/v0.0.1-test", TAG)
    run = {
        "event": "push",
        "head_sha": "a" * 40,
        "conclusion": "success",
        "head_branch": "v0.0.1-test",
        "path": ".github/workflows/release.yml",
    }
    runner.json(f"repos/{FORK}/actions/runs/42", run | changes)


@pytest.mark.parametrize("releases", [[], [{"tag_name": "v1.0.0", "draft": True}]])
def test_dry_run_open(gh: Gh, runner: FakeRunner, releases: list[dict[str, Any]]) -> None:
    """Without a published release and a recorded dry run, the item is open."""
    runner.json(f"{ALPHA}/releases?per_page=100", releases)
    result = _check(gh, DRY_RUN)
    assert (result.status, result.release_blocking) == ("gap", True)
    assert "no first-release dry run recorded" in result.details[0]
    assert "docs/releases.md" in result.fix["note"]


def test_dry_run_not_needed(gh: Gh, runner: FakeRunner) -> None:
    """A published release closes the item."""
    runner.json(f"{ALPHA}/releases?per_page=100", [{"tag_name": "v1.0.0", "draft": False}])
    assert _check(gh, DRY_RUN).status == "ok"
    # An old record says nothing about it
    result = _check(gh, DRY_RUN, confirmations=_dry_run(expires="2026-11-30"))
    assert (result.status, result.note) == ("ok", None)


def test_dry_run_unreadable_releases(gh: Gh) -> None:
    """Releases that can't be read leave the item unchecked."""
    assert _check(gh, DRY_RUN).status == "not-checked"


def test_dry_run_recorded(gh: Gh, runner: FakeRunner) -> None:
    """A successful run of the release workflow on a test tag of a fork counts."""
    _fork_run(runner)
    result = _check(gh, DRY_RUN, confirmations=_dry_run())
    assert result.status == "ok"
    _fork_run(runner, path=".github/workflows/release.yml@refs/tags/v0.0.1-test")
    assert _check(gh, DRY_RUN, confirmations=_dry_run()).status == "ok"


@pytest.mark.parametrize(
    ("changes", "detail"),
    [
        ({"conclusion": "failure"}, "its conclusion is failure (want success)"),
        ({"conclusion": None}, "its conclusion is None (want success)"),
        ({"event": "workflow_dispatch"}, "it wasn't started by a pushed tag"),
        ({"head_branch": "dev"}, "it ran on `dev`, which isn't a tag like `*v[0-9]*`"),
        ({"head_branch": None}, "it ran on ``"),
        ({"head_branch": "dev2"}, f"`{FORK}` has no tag `dev2`"),
        ({"head_branch": "dev2", "head_sha": None}, f"`{FORK}` has no tag `dev2`"),
        ({"path": ".github/workflows/ci.yml"}, "it ran `.github/workflows/ci.yml`"),
    ],
)
def test_dry_run_other_run(
    gh: Gh, runner: FakeRunner, changes: dict[str, Any], detail: str
) -> None:
    """Runs that prove nothing about the release workflow don't count."""
    _fork_run(runner, **changes)
    result = _check(gh, DRY_RUN, confirmations=_dry_run())
    assert result.status == "gap"
    assert detail in result.details[0]


def test_dry_run_in_fork_of_a_fork(gh: Gh, runner: FakeRunner) -> None:
    """A repository that is itself a fork is the parent of its forks, not the source."""
    _fork_run(runner)
    origins = {"parent": {"full_name": f"{ORG}/alpha"}, "source": {"full_name": "upstream/alpha"}}
    runner.json(f"repos/{FORK}", origins)
    assert _check(gh, DRY_RUN, confirmations=_dry_run()).status == "ok"


def test_dry_run_tag_commit(gh: Gh, runner: FakeRunner) -> None:
    """The tag must be on the run's commit; annotated tags are resolved."""
    _fork_run(runner)
    tag = f"repos/{FORK}/git/ref/tags/v0.0.1-test"
    runner.json(tag, {"object": {"type": "tag", "sha": "c" * 40}})
    runner.json(f"repos/{FORK}/git/tags/{'c' * 40}", TAG)
    assert _check(gh, DRY_RUN, confirmations=_dry_run()).status == "ok"
    runner.json(tag, {"object": {"type": "commit", "sha": "b" * 40}})
    [detail] = _check(gh, DRY_RUN, confirmations=_dry_run()).details
    assert "has no tag `v0.0.1-test` on the run's commit" in detail


def test_dry_run_tag_unreadable(gh: Gh, runner: FakeRunner) -> None:
    """A failed read of the tag leaves the item unchecked."""
    _fork_run(runner)
    runner.error(f"repos/{FORK}/git/ref/tags/v0.0.1-test", "gh: Server Error (HTTP 500)")
    assert _check(gh, DRY_RUN, confirmations=_dry_run()).status == "not-checked"


def test_dry_run_evidence(gh: Gh, runner: FakeRunner) -> None:
    """Free text, a missing run, another repository and old evidence don't count."""
    _fork_run(runner)
    [detail] = _check(gh, DRY_RUN, confirmations=_dry_run("ran it in my fork")).details
    assert "isn't a link to a workflow run" in detail
    [detail] = _check(gh, DRY_RUN, confirmations=_dry_run(expires="2026-11-30")).details
    assert "expired on 2026-11-30" in detail
    runner.json(f"repos/{FORK}", {"fork": False})
    [detail] = _check(gh, DRY_RUN, confirmations=_dry_run()).details
    assert f"`{FORK}` isn't a fork of `{ORG}/alpha`" in detail
    runner.error(f"repos/{FORK}/actions/runs/42")
    [detail] = _check(gh, DRY_RUN, confirmations=_dry_run()).details
    assert "not found" in detail
    runner.error(f"repos/{FORK}/actions/runs/42", "gh: Server Error (HTTP 500)")
    assert _check(gh, DRY_RUN, confirmations=_dry_run()).status == "not-checked"


def test_exception_to_builtin_items(gh: Gh, runner: FakeRunner) -> None:
    """The built-in items can be excepted, under the same rules (undecided here)."""
    runner.json(f"{ALPHA}/releases?per_page=100", [])
    exception = {"item": DRY_RUN, "reason": "r", "decision": "D-1", "expires": "2027-01-01"}
    result = _check(gh, DRY_RUN, exceptions=[exception])
    assert (result.status, result.fix["class"]) == ("gap", "exception")


def test_reserved_ids() -> None:
    """A spec can't redefine a built-in release item."""
    with pytest.raises(SpecError, match="reserved for a built-in item"):
        make_spec(spec_data(items=[item_data(id=READINESS)]))
