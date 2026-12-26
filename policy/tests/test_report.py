"""Tests of the Markdown and GitHub renderers and of the plan."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import DECISIONS, SAMPLE_SPEC, TODAY, FakeRunner, docs_fetch

from repo_policy.decisions import load_decisions
from repo_policy.engine import Engine
from repo_policy.fixes import fix_text
from repo_policy.gh import Gh
from repo_policy.plan import ResultsError, check_format, render_plan
from repo_policy.report import cell, render_github, render_markdown
from repo_policy.spec import load


@pytest.fixture
def data(recorded: FakeRunner, gh: Gh) -> dict[str, Any]:
    """Return the JSON data of an admin run over the sample org.

    Args:
        recorded: The runner with the recorded responses.
        gh: The client.

    Returns:
        The run's JSON data.
    """
    spec = load(str(SAMPLE_SPEC), gh, TODAY)
    decisions = load_decisions(DECISIONS, gh, TODAY)
    engine = Engine(spec, gh, TODAY, tier="admin", fetch=docs_fetch, decisions=decisions)
    return engine.run().to_json()


def test_markdown(data: dict[str, Any]) -> None:
    """The report has a summary table and one section per repository."""
    text = render_markdown(data)
    assert text.startswith("# Repository policy: example-org (2026-12-01)\n")
    assert "6 repositories (gate `align`, tier `admin`" in text
    assert "4 have gaps" in text
    assert "| tool | 5 | 0 | 2 | 0 | 2 | 0 |" in text
    assert "## legacy\n\nEvery checked item is met." in text
    assert (
        "| `branching.model` main only, or dev (default) + main | excepted | no branching model "
        "matches: model 1 (main): default `dev` (want `main`); `dev` exists \\| "
        "model 2 (dev, main): `main` is not an ancestor of `dev`; exception until 2027-03-31, "
        'D-1 (alice, 2026-10-05, valid until 2027-03-31, "Is `ui` excepted from '
        "`branching.model` (extra deployment branches) until the maintainers agree on a "
        f'migration?", {DECISIONS}): Extra deployment '
        "branches until the maintainers agree on a migration | owner: `git push "
        "git@github.com:example-org/ui.git <sha>:main` |"
    ) in text
    assert "private" not in text.split("## app")[0]


def test_markdown_public_only(data: dict[str, Any], recorded: FakeRunner, gh: Gh) -> None:
    """Private items are only counted; expiring entries are listed."""
    spec = load(str(SAMPLE_SPEC), gh, TODAY)
    run = Engine(spec, gh, TODAY, tier="admin", fetch=docs_fetch).run(["ui"])
    run.expiring = [
        {
            "repo": "ui",
            "item": "branching.model",
            "kind": "exception",
            "expires": "2026-12-20",
            "days_left": 19,
            "visibility": "public",
        },
    ]
    text = render_markdown(run.to_json(public_only=True))
    assert "Private items are only counted here" in text
    assert "environments.release" not in text
    assert "4 private items (1 gap, 1 not-checked, 2 ok): see the private report." in text
    assert "- ui: exception for `branching.model` expires on 2026-12-20 (19 days)" in text


def test_markdown_only_private() -> None:
    """A repository with only private results still gets a section."""
    data = {
        "org": "o",
        "date": "2026-12-01",
        "gate": "align",
        "tier": "admin",
        "spec": "s",
        "public_only": True,
        "results": [],
        "private_counts": {"r": {"ok": 1}},
        "expiring": [],
    }
    text = render_markdown(data)
    assert "| r | 0 | 0 | 0 | 0 | 0 | 0 |" in text
    assert "1 private items (1 ok)" in text


def test_cell_and_fix_text() -> None:
    """Cells are one line with escaped pipes; every fix class has a text."""
    assert cell("a |\n b") == "a \\| b"
    assert fix_text({"class": "agent-pr", "lane": "light"}) == "agent PR (light lane)"
    assert fix_text({"class": "agent-pr"}) == "agent PR (full lane)"
    assert fix_text({"class": "ui-only", "path": "Settings"}) == "owner, in the UI: Settings"
    assert fix_text({"class": "maintainer", "note": "n"}) == "maintainer (n)"
    assert fix_text({"class": "exception"}) == "exception"
    assert fix_text({"class": "other"}) == "other"
    assert fix_text({}) == ""


def test_github(data: dict[str, Any]) -> None:
    """Gaps are errors, unchecked items warnings, then a summary notice."""
    lines = render_github(data).splitlines()
    assert (
        lines[0] == "::error title=app%3A settings.merge::`allow_rebase_merge`: true (want false)"
    )
    assert (
        "::warning title=tool%3A settings.merge::no admin access: GitHub leaves admin-only "
        "settings out"
    ) in lines
    assert lines[-1].startswith("::notice title=repo-policy::")
    data["results"] = [dict(data["results"][1], status="gap", details=["50%\nmore"], item="a,b")]
    assert render_github(data).splitlines()[0] == "::error title=app%3A a%2Cb::50%25%0Amore"


def test_plan(data: dict[str, Any]) -> None:
    """The plan groups gaps by fix class with commands filled in."""
    text = render_plan(data, "UI")
    assert text.startswith("# Alignment plan: example-org/UI\n")
    assert "6 gaps." in text
    assert "## Commands for the owner" in text
    assert (
        "  gh api -X POST repos/example-org/ui/rulesets --input reference/rulesets/main.json\n"
        in text
    )
    assert (
        "- `environments.release` Environment release: a maintainer approves, v* tags only: "
        "environment `release` missing. Where: Settings > Environments > release"
    ) in text
    assert (
        "- `citation.file` CITATION.cff with version and release date: "
        "`CITATION.cff` missing (feather lane)" in text
    )
    assert "## Not checked" in text
    assert "## Excepted" in text
    text = render_plan(data, "tool")
    assert "- `release.dry-run` First-release dry run: nothing is released yet" in text
    assert "- `labels.set` The org's label set, no stray labels" in text


def test_plan_maintainer_and_private(data: dict[str, Any]) -> None:
    """Maintainer and exception gaps, expiring entries and private counts appear."""
    data["results"].append(
        {
            "repo": "x",
            "item": "m",
            "title": "T",
            "status": "gap",
            "details": ["d"],
            "fix": {"class": "maintainer", "note": "n"},
            "exception": None,
            "note": None,
        }
    )
    data["results"].append(
        {
            "repo": "x",
            "item": "e",
            "title": "T",
            "status": "exception-expired",
            "details": [],
            "fix": {"class": "exception"},
            "exception": None,
            "note": None,
        }
    )
    data["expiring"].append(
        {"repo": "x", "item": "m", "kind": "exception", "expires": "2026-12-02"}
    )
    data["private_counts"]["X"] = {"gap": 2}
    text = render_plan(data, "x")
    assert "## Product work for the maintainer\n\n- `m` T: d (n)" in text
    assert "## Exceptions to decide\n\n- `e` T: " in text
    assert "- exception for `m`: 2026-12-02" in text
    assert "2 private items are left out" in text
    data["results"] = []
    assert "0 gaps." in render_plan(data, "x")


def test_plan_unknown_repo(data: dict[str, Any]) -> None:
    """A repository without results is an error."""
    with pytest.raises(ResultsError, match="no results for repository nope"):
        render_plan(data, "nope")


@pytest.mark.parametrize(
    "value",
    [[], {"format": "other", "version": 1}, {"format": "repo-policy-results", "version": 2}],
)
def test_check_format(value: Any) -> None:  # noqa: ANN401
    """Only results files of the known format and version are read."""
    with pytest.raises(ResultsError):
        check_format(value)


def test_details_with_note() -> None:
    """Notes are appended to the details."""
    from repo_policy.report import _details

    result: dict[str, Any] = {"status": "ok", "details": [], "exception": None, "note": "confirmed"}
    assert _details(result) == "confirmed"
