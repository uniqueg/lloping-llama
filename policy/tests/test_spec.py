"""Tests of loading and validating specs."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import ORG, SAMPLE_SPEC, TODAY, FakeRunner, item_data, make_spec, spec_data

from repo_policy.gh import Gh
from repo_policy.spec import SpecError, SpecSource, add_months, load, parse_text


def _problems(data: dict[str, Any]) -> list[str]:
    """Return the problems of invalid spec data.

    Args:
        data: The spec data.

    Returns:
        The problems.
    """
    with pytest.raises(SpecError) as error:
        make_spec(data)
    return error.value.problems


def test_sample_spec_is_valid(gh: Gh) -> None:
    """The sample spec uses every check type and is valid."""
    spec = load(str(SAMPLE_SPEC), gh, TODAY)
    assert spec.org == ORG
    assert {item.check["type"] for item in spec.items} == {
        "repo_settings",
        "endpoint",
        "branches",
        "rulesets",
        "environments",
        "names_present",
        "labels",
        "issue_labels",
        "file",
        "workflow",
        "dependabot",
        "dockerignore",
        "community_profile",
        "external",
        "confirmed",
    }
    assert spec.item("citation.file").paths == ("CITATION.cff",)
    assert spec.repos["ui"].exceptions["branching.model"].decision == "D-1"
    assert spec.warnings == ()
    with pytest.raises(KeyError):
        spec.item("nope")


def test_minimal_spec_defaults() -> None:
    """Optional fields get defaults."""
    spec = make_spec(spec_data(repos={"alpha": {"status": "testbed"}}))
    entry = spec.repos["alpha"]
    assert (entry.kinds, entry.vars, entry.exceptions, entry.since) == ((), {}, {}, None)
    item = spec.items[0]
    assert (item.why, item.kinds, item.dormant, item.paths) == (None, (), False, ())


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"version": 2}, "version: 1 was expected"),
        ({"lifecycle": ["dormant"]}, "lifecycle.0"),
        ({"items": [item_data(check={"type": "nope"})]}, "items.0.check.type"),
        ({"items": [item_data(check={"type": "file"})]}, "items.0.check"),
        ({"items": [item_data(fix={"class": "agent-pr"})]}, "items.0.fix"),
        ({"items": [item_data(tier="root")]}, "items.0.tier"),
        ({"repos": {"alpha": {"status": "testbed", "extra": 1}}}, "repos.alpha"),
        ({"repos": {"a/b": {"status": "testbed"}}}, "repos"),
    ],
)
def test_schema_errors(change: dict[str, Any], message: str) -> None:
    """Schema violations are reported with their location."""
    problems = _problems(spec_data(**change))
    assert any(problem.startswith(message) or message in problem for problem in problems)


def test_top_level_must_be_mapping() -> None:
    """A spec that isn't a mapping is reported at the top level."""
    with pytest.raises(SpecError) as error:
        make_spec([])  # type: ignore[arg-type]
    assert error.value.problems[0].startswith("top level:")


def test_semantic_errors() -> None:
    """References, statuses, kinds, regexes and duplicates are checked."""
    items = [
        item_data(id="a", applies={"status": "golden", "kinds": ["rust"]}),
        item_data(id="a"),
        item_data(
            id="b",
            check={"type": "rulesets", "reference": {"main": "x.json"}, "compare_bypass": True},
        ),
        item_data(id="c", check={"type": "file", "path": "x", "regex": "("}),
        item_data(
            id="d",
            check={
                "type": "dependabot",
                "path": "x",
                "ecosystems": [{"accept": ["pip"], "marker": "["}],
            },
        ),
        item_data(
            id="e", check={"type": "dockerignore", "dockerfile": "(", "required_any": [["x"]]}
        ),
        item_data(id="f", release_blocking=True),
    ]
    repos = {
        "alpha": {
            "status": "gold",
            "kinds": ["rust"],
            "exceptions": [
                {"item": "zzz", "reason": "r", "expires": "2027-01-01"},
                {"item": "f", "reason": "r", "expires": "2027-01-01"},
                {"item": "f", "reason": "r", "decision": "D", "expires": "2027-07-01"},
            ],
        },
        "Alpha": {"status": "testbed"},
    }
    problems = _problems(spec_data(items=items, repos=repos))
    expected = [
        "items.a.applies.status: not a lifecycle level",
        "items.a.applies.kinds: unknown kinds ['rust']",
        "items.a: duplicate ID",
        "items.b: compare_bypass needs tier admin",
        "items.c.check.regex: invalid regex",
        "items.d.check.ecosystems[0].marker: invalid regex",
        "items.e.check.dockerfile: invalid regex",
        "repos.alpha.status: not one of",
        "repos.alpha.kinds: unknown kinds ['rust']",
        "repos.alpha.exceptions.zzz: unknown item",
        "repos.alpha.exceptions.f: a release-blocking item needs a decision ID",
        "repos.alpha.exceptions.f: duplicate entry",
        "repos.alpha.exceptions.f: expires 2027-07-01 is more than 6 months ahead "
        "(latest 2027-06-01)",
        "repos.Alpha: duplicate name",
    ]
    for line in expected:
        assert any(problem.startswith(line) for problem in problems), line


def test_exception_terms_and_warnings() -> None:
    """Expired and soon-expiring exceptions and confirmations are warnings."""
    repos = {
        "alpha": {
            "status": "production",
            "exceptions": [
                {"item": "x.item", "reason": "r", "decision": "D-1", "expires": "2026-11-30"}
            ],
            "confirmations": [
                {
                    "item": "x.item",
                    "by": "alice",
                    "date": datetime.date(2026, 6, 1),
                    "evidence": "seen",
                    "expires": datetime.date(2026, 12, 31),
                }
            ],
        },
        "beta": {
            "status": "production",
            "exceptions": [
                {"item": "x.item", "reason": "r", "decision": "d129", "expires": "2027-06-01"}
            ],
        },
    }
    spec = make_spec(spec_data(repos=repos))
    assert spec.warnings == (
        "repos.alpha.exceptions.x.item: expired on 2026-11-30",
        "repos.alpha.confirmations.x.item: expires on 2026-12-31",
    )
    assert spec.repos["alpha"].confirmations["x.item"].by == "alice"


def test_since() -> None:
    """``since`` is a date of the past (or today); a future date is an error."""
    repos = {"alpha": {"status": "dormant", "since": datetime.date(2026, 6, 1)}}
    spec = make_spec(spec_data(repos=repos))
    assert spec.repos["alpha"].since == datetime.date(2026, 6, 1)
    repos = {"alpha": {"status": "dormant", "since": str(TODAY)}}
    assert make_spec(spec_data(repos=repos)).repos["alpha"].since == TODAY
    repos = {"alpha": {"status": "dormant", "since": "2026-12-02"}}
    assert _problems(spec_data(repos=repos)) == ["repos.alpha.since: 2026-12-02 is in the future"]
    assert _problems(spec_data(repos={"alpha": {"status": "dormant", "since": "soon"}}))


def test_impossible_dates_are_spec_errors() -> None:
    """Well-formed but impossible dates are spec errors, not a crash."""
    repos = {
        "alpha": {
            "status": "dormant",
            "since": "2026-02-30",
            "exceptions": [{"item": "x.item", "reason": "r", "expires": "2027-02-30"}],
        }
    }
    problems = _problems(spec_data(repos=repos))
    assert any(p.startswith("repos.alpha.since: '2026-02-30' is not a 'date'") for p in problems)
    assert any(p.startswith("repos.alpha.exceptions.0.expires") for p in problems)


def test_credentials_are_refused() -> None:
    """A credential-like string anywhere in the spec is an error."""
    token = "ghp_" + "a" * 36
    problems = _problems(spec_data(items=[item_data(title=token)]))
    assert problems == ["spec contains a credential-like string; specs hold names only"]


def test_applies() -> None:
    """Levels are cumulative; kinds are any-of; dormant and archived are special."""
    items = [
        item_data(id="low", applies={"status": "prototype"}),
        item_data(id="high", applies={"status": "production"}),
        item_data(id="img", applies={"status": "prototype", "kinds": ["image"]}),
        item_data(id="sec", applies={"status": "production", "dormant": True}),
    ]
    repos = {
        "t": {"status": "testbed", "kinds": ["python"]},
        "d": {"status": "dormant", "kinds": ["image"]},
        "a": {"status": "archived"},
    }
    spec = make_spec(spec_data(items=items, repos=repos))

    def applying(name: str) -> list[str]:
        return [item.id for item in spec.items if spec.applies(item, spec.repos[name])]

    assert applying("t") == ["low"]
    assert applying("d") == ["sec"]
    assert applying("a") == []
    assert spec.level("dormant") == -1


@pytest.mark.parametrize(
    ("day", "months", "expected"),
    [
        (datetime.date(2026, 8, 31), 6, datetime.date(2027, 2, 28)),
        (datetime.date(2026, 12, 1), 6, datetime.date(2027, 6, 1)),
        (datetime.date(2026, 1, 15), 11, datetime.date(2026, 12, 15)),
    ],
)
def test_add_months(day: datetime.date, months: int, expected: datetime.date) -> None:
    """Months are added in the calendar, clamped to the month's end."""
    assert add_months(day, months) == expected


def test_load_errors(tmp_path: Path, gh: Gh) -> None:
    """Missing files and invalid YAML are spec errors."""
    with pytest.raises(SpecError, match="No such file"):
        load(str(tmp_path / "none.yaml"), gh, TODAY)
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [", encoding="utf-8")
    with pytest.raises(SpecError, match="invalid YAML"):
        load(str(bad), gh, TODAY)


def test_load_from_github(runner: FakeRunner, gh: Gh) -> None:
    """A gh: location is read through the API; relative files too."""
    text = yaml.safe_dump(spec_data())
    runner.raw(f"{ORG}/.github", "policy/repo-policy.yaml", "main", text)
    runner.raw(f"{ORG}/.github", "policy/reference/x.json", "main", "{}")
    location = f"gh:{ORG}/.github/policy/repo-policy.yaml@main"
    spec = load(location, gh, TODAY)
    assert spec.source.label == location
    assert spec.source.read_relative("reference/x.json") == "{}"
    with pytest.raises(SpecError, match="not found"):
        load(f"gh:{ORG}/.github/policy/none.yaml@main", gh, TODAY)


def test_read_relative_local(tmp_path: Path) -> None:
    """Local relative files are read next to the spec; escapes are refused."""
    spec_file = tmp_path / "repo-policy.yaml"
    (tmp_path / "ref.json").write_text("{}", encoding="utf-8")
    source = SpecSource("local", path=spec_file)
    assert source.read_relative("ref.json") == "{}"
    assert source.read_relative("none.json") is None
    for bad in ("../x.json", "/etc/passwd"):
        with pytest.raises(ValueError, match="must be relative"):
            source.read_relative(bad)


def test_parse_text_dates_as_strings() -> None:
    """Quoted and unquoted dates are both accepted."""
    text = yaml.safe_dump(
        spec_data(
            repos={
                "alpha": {
                    "status": "testbed",
                    "exceptions": [{"item": "x.item", "reason": "r", "expires": "2027-01-01"}],
                }
            }
        )
    )
    spec = parse_text(text, SpecSource("text", path=SAMPLE_SPEC), TODAY)
    assert spec.repos["alpha"].exceptions["x.item"].expires == datetime.date(2027, 1, 1)


def test_read_relative_symlink(tmp_path: Path) -> None:
    """A symlink that leaves the spec's directory is refused."""
    folder = tmp_path / "spec"
    folder.mkdir()
    (tmp_path / "secret.json").write_text("{}", encoding="utf-8")
    (folder / "ref.json").symlink_to(tmp_path / "secret.json")
    source = SpecSource("local", path=folder / "repo-policy.yaml")
    with pytest.raises(ValueError, match="outside the spec's directory"):
        source.read_relative("ref.json")


def test_load_from_github_fails(runner: FakeRunner, gh: Gh) -> None:
    """A spec that can't be fetched is a spec error."""
    runner.error(f"repos/{ORG}/.github/contents/p.yaml?ref=main", "gh: Forbidden (HTTP 403)")
    with pytest.raises(SpecError, match="Forbidden"):
        load(f"gh:{ORG}/.github/p.yaml@main", gh, TODAY)


def test_impossible_unquoted_date_in_yaml() -> None:
    """An impossible unquoted YAML date is a spec error, not a crash."""
    text = SAMPLE_SPEC.read_text(encoding="utf-8").replace("since: 2026-06-01", "since: 2026-02-30")
    with pytest.raises(SpecError, match="test: invalid value: day "):
        parse_text(text, SpecSource("test", path=SAMPLE_SPEC), TODAY)
