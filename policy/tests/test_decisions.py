"""Tests of exceptions: they count only with the owner's recorded decision."""

from __future__ import annotations

import datetime
import json
from typing import Any

import pytest
import yaml
from conftest import (
    DECISIONS,
    ORG,
    SAMPLE_SPEC,
    TODAY,
    FakeRunner,
    decision_data,
    item_data,
    make_spec,
    serve_decisions,
    spec_data,
)

from repo_policy.cli import main
from repo_policy.decisions import load_decisions, names
from repo_policy.engine import UNNAMED_RECORDS, Engine, Result, Run
from repo_policy.gh import Gh
from repo_policy.plan import render_plan
from repo_policy.report import render_github, render_markdown
from repo_policy.spec import Spec, SpecError

ITEM = "release.workflow"


def _spec(expires: str = "2027-01-15", blocking: bool = True, **exception: Any) -> Spec:  # noqa: ANN401
    """Return a spec whose ``alpha`` misses ``release.workflow``, with an exception.

    Args:
        expires: The exception's expiry.
        blocking: Whether the item is release-blocking.
        exception: Further fields of the exception (e.g. ``decision``).

    Returns:
        The spec.
    """
    items = [
        item_data(
            id=ITEM,
            title="Release workflow",
            check={"type": "file", "path": "release.yml"},
            release_blocking=blocking,
        )
    ]
    entry = {"item": ITEM, "reason": "no releases yet", "expires": expires, **exception}
    return make_spec(
        spec_data(items=items, repos={"alpha": {"status": "testbed", "exceptions": [entry]}})
    )


def _run(gh: Gh, runner: FakeRunner, spec: Spec, records: dict[str, Any] | None) -> Run:
    """Check ``release.workflow`` of ``alpha``, which lacks the file.

    Args:
        gh: The client.
        runner: The fake runner.
        spec: The spec.
        records: The decision records, or ``None`` for a run without them.

    Returns:
        The run.
    """
    runner.json(f"repos/{ORG}/alpha", {"private": False, "default_branch": "main"})
    decisions = None
    if records is not None:
        serve_decisions(runner, records)
        decisions = load_decisions(DECISIONS, gh, TODAY)
    return Engine(spec, gh, TODAY, decisions=decisions).run(["alpha"], items={ITEM})


def _result(
    gh: Gh, runner: FakeRunner, spec: Spec, records: dict[str, Any] | None = None
) -> Result:
    """Return the only result of :func:`_run`.

    Args:
        gh: The client.
        runner: The fake runner.
        spec: The spec.
        records: The decision records, if any.

    Returns:
        The result.
    """
    [result] = _run(gh, runner, spec, records).results
    return result


def _assert_undecided(result: Result, why: str) -> None:
    """Assert that a result is an undecided gap.

    Args:
        result: The result.
        why: Text of the last detail.
    """
    assert result.status == "gap"
    assert result.details[0] == "`release.yml` missing"
    assert result.details[-1].startswith("undecided: ")
    assert why in result.details[-1]
    assert result.fix["class"] == "exception"
    assert "`alpha`" in result.fix["question"]
    assert f"`{ITEM}`" in result.fix["question"]
    assert result.fix["options"][0] == "meet the item: agent PR (light lane)"
    assert "owner" in result.fix["options"][1]
    assert result.fix["recommendation"].startswith("(a)")


def test_recorded_decision_excepts(gh: Gh, runner: FakeRunner) -> None:
    """A decision whose question names repository and item excepts, and is quoted."""
    question = f"Is `{ORG}/alpha` excepted from `{ITEM}`?"
    result = _result(gh, runner, _spec(decision="D-7"), {"D-7": decision_data(question=question)})
    assert result.status == "excepted"
    assert result.exception is not None
    assert result.exception["record"] == {
        "question": question,
        "by": "alice",
        "date": "2026-11-20",
        "expires": "2027-01-15",
        "source": DECISIONS,
    }
    assert result.fix["class"] == "agent-pr"


def test_expired_with_decision(gh: Gh, runner: FakeRunner) -> None:
    """After its last day, a decided exception is expired."""
    spec = _spec(decision="D-7", expires="2026-11-30")
    result = _result(gh, runner, spec, {"D-7": decision_data()})
    assert result.status == "exception-expired"


@pytest.mark.parametrize(
    "decision", ["the owner's decision", "D", "owner", 'README.md "No overrides"', "D-7 (approved)"]
)
def test_free_text_is_no_decision(gh: Gh, runner: FakeRunner, decision: str) -> None:
    """Free text is never an ID, whatever the records hold; validation warns."""
    spec = _spec(decision=decision)
    _assert_undecided(
        _result(gh, runner, spec, {"D-7": decision_data()}), "isn't a decision ID or link"
    )
    assert any("isn't a decision ID or link" in warning for warning in spec.warnings)


def test_no_decision(gh: Gh, runner: FakeRunner) -> None:
    """An exception without a decision is undecided, release-blocking or not."""
    spec = _spec(blocking=False)
    _assert_undecided(
        _result(gh, runner, spec, {"D-7": decision_data()}), "the exception cites no decision"
    )
    assert any("cites no decision" in warning for warning in spec.warnings)


def test_unread_records(gh: Gh, runner: FakeRunner) -> None:
    """Without the decision records, no exception counts."""
    _assert_undecided(_result(gh, runner, _spec(decision="D-7")), "--decisions")


def test_unknown_decision(gh: Gh, runner: FakeRunner) -> None:
    """A made-up ID isn't in the records."""
    _assert_undecided(
        _result(gh, runner, _spec(decision="D-8"), {"D-7": decision_data()}),
        "D-8 isn't in the decision records",
    )


@pytest.mark.parametrize(
    ("question", "missing"),
    [
        ("How does alpha build its release assets?", f"`{ITEM}`"),
        (f"Is alpha excepted from {ITEM}-assets?", f"`{ITEM}`"),
        (f"Is alpha excepted from pre-{ITEM}?", f"`{ITEM}`"),
        (f"Is alpha excepted from {ITEM}.name?", f"`{ITEM}`"),
        (f"Is beta excepted from {ITEM}?", "`alpha`"),
    ],
)
def test_neighbouring_decision(gh: Gh, runner: FakeRunner, question: str, missing: str) -> None:
    """A decision on another topic or repository is a mismatch."""
    _assert_undecided(
        _result(gh, runner, _spec(decision="D-7"), {"D-7": decision_data(question=question)}),
        f"question of decision D-7 doesn't name {missing}",
    )


@pytest.mark.parametrize(
    "changes",
    [
        {
            "question": f"Is alpha excepted from branching.model, and beta from {ITEM}?",
            "items": ["branching.model"],
        },
        {"question": f"Is beta excepted from {ITEM} until alpha is out?", "repos": ["beta"]},
    ],
)
def test_mentioned_only(gh: Gh, runner: FakeRunner, changes: dict[str, Any]) -> None:
    """A question that only mentions both names isn't about this exception."""
    result = _result(gh, runner, _spec(decision="D-7"), {"D-7": decision_data(**changes)})
    _assert_undecided(result, f"decision D-7 isn't about `{ITEM}` of `alpha`")


def test_decision_term(gh: Gh, runner: FakeRunner) -> None:
    """An exception can't be extended beyond its decision."""
    records = {"D-7": decision_data(expires="2027-01-14")}
    _assert_undecided(
        _result(gh, runner, _spec(decision="D-7"), records),
        "decision D-7 holds until 2027-01-14, the exception until 2027-01-15",
    )


def test_decision_without_or_with_long_term(gh: Gh, runner: FakeRunner) -> None:
    """A decision holds for 6 months at most, whatever its own term says."""
    for record in (
        decision_data(date="2026-07-14", expires="2099-12-31"),
        {k: v for k, v in decision_data(date="2026-07-14").items() if k != "expires"},
    ):
        _assert_undecided(
            _result(gh, runner, _spec(decision="D-7"), {"D-7": record}),
            "decision D-7 holds until 2027-01-14, the exception until 2027-01-15",
        )


def test_expired_undecided(gh: Gh, runner: FakeRunner) -> None:
    """The question on an expired entry asks for a new date."""
    result = _result(gh, runner, _spec(expires="2026-11-30", decision="D-7"))
    assert "again, with a new date (the entry expired on 2026-11-30)?" in result.fix["question"]


@pytest.mark.parametrize("change", [{"approved": False}, {"question": "About assets?"}])
def test_public_only_withholds_the_outcome(
    gh: Gh, runner: FakeRunner, change: dict[str, Any]
) -> None:
    """Public output doesn't say what the records say about an exception."""
    run = _run(gh, runner, _spec(decision="D-7"), {"D-7": decision_data(**change)})
    data = run.to_json(public_only=True)
    assert data["results"][0]["details"][-1] == "no recorded decision counts for the exception"
    assert data["results"][0]["fix"]["class"] == "exception"
    assert data["decisions"] == UNNAMED_RECORDS
    assert "claimed exception until 2027-01-15, D-7 (alice" in render_markdown(run.to_json())
    assert "alice" not in render_markdown(data)
    notice = render_github(data).splitlines()[-1]
    assert notice.endswith(f"decisions on exceptions: {UNNAMED_RECORDS}")


def test_declined(gh: Gh, runner: FakeRunner) -> None:
    """A decision against the exception leaves an ordinary gap."""
    result = _result(
        gh,
        runner,
        _spec(decision="D-7"),
        {"D-7": decision_data(approved=False, expires="2026-11-20")},
    )
    assert (result.status, result.fix["class"]) == ("gap", "agent-pr")
    assert result.details[-1] == "decision D-7 declines the exception"


def test_link_as_decision(gh: Gh, runner: FakeRunner) -> None:
    """A link is looked up in the records like an ID."""
    link = "https://github.com/example-org/app/issues/3#issuecomment-1"
    assert _result(gh, runner, _spec(decision=link), {link: decision_data()}).status == "excepted"
    _assert_undecided(_result(gh, runner, _spec(decision=link), {}), "isn't in the decision")


def test_names() -> None:
    """Names match as whole tokens, in any case, also at the end of a sentence."""
    assert names(f"Drop {ITEM}.", ITEM)
    assert names(f"({ITEM.upper()})", ITEM)
    assert names("In example-org/.github?", ".github")
    assert not names("In .github/workflows?", ".github")


def test_public_only_hides_the_record(gh: Gh, runner: FakeRunner) -> None:
    """Public output has no question, person or place of a possibly private record."""
    records = {"D-7": decision_data()}
    run = _run(gh, runner, _spec(decision="D-7"), records)
    [public] = run.to_json(public_only=True)["results"]
    assert public["exception"]["record"] is None
    assert public["exception"]["decision"] == "D-7"
    assert "records/decisions" not in json.dumps(run.to_json(public_only=True))
    text = render_markdown(run.to_json(public_only=True))
    assert "exception until 2027-01-15, D-7: no releases yet" in text
    assert run.to_json()["results"][0]["exception"]["record"]["by"] == "alice"


def test_reports(gh: Gh, runner: FakeRunner) -> None:
    """Reports quote the decision; plans ask the undecided question."""
    data = _run(gh, runner, _spec(decision="D-7"), {"D-7": decision_data()}).to_json()
    quoted = (
        'D-7 (alice, 2026-11-20, valid until 2027-01-15, "Is alpha excepted from '
        f'{ITEM}?", {DECISIONS})'
    )
    assert quoted in render_markdown(data)
    assert quoted in render_plan(data, "alpha")
    data = _run(gh, runner, _spec(decision="D-7"), None).to_json()
    plan = render_plan(data, "alpha")
    assert "## Exceptions to decide" in plan
    for text in (plan, render_markdown(data)):
        assert "Options: (a) meet the item: agent PR (light lane); (b) except it" in text
        assert "Recommended: (a), unless the owner confirms the reason given" in text


@pytest.mark.parametrize(
    ("location", "message"),
    [
        ("decisions.yaml", "must be gh:"),
        (f"{DECISIONS}@my-branch", "must be gh:"),
        (f"gh:{ORG}/records/none.yaml", "file not found"),
        (f"gh:{ORG}/secret/decisions.yaml", "HTTP 404"),
    ],
)
def test_records_location(gh: Gh, runner: FakeRunner, location: str, message: str) -> None:
    """Records come from a repository's default branch only."""
    serve_decisions(runner, {})
    with pytest.raises(SpecError, match=message):
        load_decisions(location, gh, TODAY)


@pytest.mark.parametrize(
    "text",
    [
        "a: [",
        "version: 1\ndecisions: {D-7: {question: Is a excepted: secret}}",
        yaml.safe_dump({"version": 1, "decisions": {"D-7": decision_data(question=["secret"])}}),
        "date: 2026-02-30",
        "[]",
        yaml.safe_dump({"version": 1, "decisions": {"D-7": {"question": "q"}}}),
        yaml.safe_dump({"version": 1, "decisions": {"owner": decision_data()}}),
        yaml.safe_dump({"version": 1, "decisions": {7: decision_data()}}),
        yaml.safe_dump({"version": 1, "decisions": {"D-7": decision_data(approved="yes")}}),
        'version: 1\ndecisions: {D-7: {question: "a"}, D-7: {question: "b"}}',
        "version: 1\ndecisions: {7: {question: q}, D-7: {question: q}}",
        "version: 1\ndecisions: {https://github.com/acme/secret/issues/3: {question: q}}",
        "version: 1\ndecisions: {dismiss secret in March: }",
        "approved: !!bool secret",
        "decisions: !!map [a, b]",
        "date: !!timestamp secret",
        "a: &a [*a]",
        "[" * 5000,
    ],
)
def test_invalid_records(gh: Gh, runner: FakeRunner, text: str) -> None:
    """Records that can't be read as decisions are refused."""
    serve_decisions(runner, {})
    runner.raw(f"{ORG}/records", "decisions.yaml", "main", text)
    with pytest.raises(SpecError) as error:
        load_decisions(DECISIONS, gh, TODAY)
    # The records may be private, and errors land in public logs
    for quoted in ("records/decisions", "secret", "excepted", "yes", "owner"):
        assert quoted not in str(error.value)


def test_invalid_record_place(gh: Gh, runner: FakeRunner) -> None:
    """Errors name a record by its position and the field, not by its ID."""
    serve_decisions(runner, {"D-7": decision_data(), "D-8": decision_data(approved="yes")})
    with pytest.raises(SpecError, match=r"decisions\.#2\.approved: violates `type`"):
        load_decisions(DECISIONS, gh, TODAY)


@pytest.mark.parametrize("path", [f"repos/{ORG}/records", None])
def test_unreachable_records(gh: Gh, runner: FakeRunner, path: str | None) -> None:
    """Errors of a request don't say where the records are."""
    serve_decisions(runner, {})
    path = path or f"repos/{ORG}/records/contents/decisions.yaml?ref=main"
    runner.error(path, f'Get "https://api.github.com/{path}": net/http: TLS handshake timeout')
    with pytest.raises(SpecError) as error:
        load_decisions(DECISIONS, gh, TODAY)
    assert str(error.value) == "decision records: can't be read (request failed)"


@pytest.mark.parametrize("date", ["2062-11-20", "9999-12-31", str(TODAY + datetime.timedelta(2))])
def test_future_decision(gh: Gh, runner: FakeRunner, date: str) -> None:
    """A decision from the future, e.g. with a mistyped year, would count for too long."""
    serve_decisions(runner, {"D-7": decision_data(), "D-8": decision_data(date=date)})
    with pytest.raises(SpecError, match="decision #2 has a date in the future") as error:
        load_decisions(DECISIONS, gh, TODAY)
    assert date not in str(error.value)


def test_decision_of_today(gh: Gh, runner: FakeRunner) -> None:
    """Where the decision was made it may be tomorrow already."""
    serve_decisions(runner, {"D-7": decision_data(date=str(TODAY + datetime.timedelta(1)))})
    assert load_decisions(DECISIONS, gh, TODAY).records


def test_cli(gh: Gh, runner: FakeRunner, tmp_path: Any, capsys: Any) -> None:  # noqa: ANN401
    """``check --decisions`` reads the records; without it the exception doesn't count."""
    items = [item_data(id=ITEM, check={"type": "file", "path": "release.yml"})]
    exception = {"item": ITEM, "reason": "r", "decision": "D-7", "expires": "2027-01-15"}
    spec = tmp_path / "spec.yaml"
    spec.write_text(
        yaml.safe_dump(
            spec_data(items=items, repos={"a": {"status": "testbed", "exceptions": [exception]}})
        ),
        encoding="utf-8",
    )
    runner.json(f"repos/{ORG}/a", {"private": False, "default_branch": "main"})
    serve_decisions(
        runner,
        {"D-7": decision_data(question=f"Is example-org/a excepted from {ITEM}?", repos=["A"])},
    )
    args = ["--date", str(TODAY), "check", "--spec", str(spec), "--repo", "a", "--format", "json"]
    main([*args, "--decisions", DECISIONS], gh=gh)
    assert json.loads(capsys.readouterr().out)["results"][0]["status"] == "excepted"
    main(args, gh=gh)
    assert json.loads(capsys.readouterr().out)["results"][0]["status"] == "gap"
    assert main([*args, "--decisions", "x.yaml"], gh=gh) == 2


def test_cli_named_records(recorded: FakeRunner, gh: Gh, capsys: Any) -> None:  # noqa: ANN401
    """If the spec names the records, no others are read, and output names them."""
    args = ["--date", str(TODAY), "check", "--spec", str(SAMPLE_SPEC), "--repo", "ui"]
    assert main([*args, "--decisions", f"gh:{ORG}/mine/decisions.yaml"], gh=gh) == 2
    assert f"the spec reads decisions from {DECISIONS} only" in capsys.readouterr().err
    main([*args, "--decisions", DECISIONS, "--public-only"], gh=gh)
    assert f"Decisions on exceptions: {DECISIONS}." in capsys.readouterr().out
