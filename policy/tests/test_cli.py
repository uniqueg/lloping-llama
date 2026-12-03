"""Tests of the command line."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

import pytest
import yaml
from conftest import SAMPLE_SPEC, FakeRunner, docs_fetch, item_data, spec_data
from test_status_diff import commit_spec, git

from repo_policy.cli import main
from repo_policy.gh import Gh

DATE = ["--date", "2026-12-01"]


def _run(gh: Gh, *args: str) -> int:
    """Run the command line with the sample's date and docs API.

    Args:
        gh: The client.
        args: The arguments after the date.

    Returns:
        The exit status.
    """
    return main([*DATE, *args], gh=gh, fetch=docs_fetch)


def test_validate(gh: Gh, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    """A valid spec is reported with its counts; warnings go to stderr."""
    assert _run(gh, "validate", "--spec", str(SAMPLE_SPEC)) == 0
    assert capsys.readouterr().out.endswith("valid (17 items, 5 repositories)\n")
    assert main(["--date", "2027-03-15", "validate", "--spec", str(SAMPLE_SPEC)], gh=gh) == 0
    assert "warning: repos.ui.exceptions.branching.model: expires on 2027-03-31" in (
        capsys.readouterr().err
    )
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(spec_data(version=2)), encoding="utf-8")
    assert _run(gh, "validate", "--spec", str(bad)) == 2
    assert capsys.readouterr().err.startswith("error: version: 1 was expected")


def test_check_formats(
    recorded: FakeRunner, gh: Gh, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Check writes Markdown, JSON or annotations, to stdout or a file."""
    spec = str(SAMPLE_SPEC)
    assert _run(gh, "check", "--spec", spec, "--tier", "admin") == 1
    assert capsys.readouterr().out.startswith("# Repository policy: example-org")
    out = tmp_path / "out" / "results.json"
    status = _run(
        gh,
        "check",
        "--spec",
        spec,
        "--repo",
        "app",
        "--format",
        "json",
        "--public-only",
        "--out",
        str(out),
    )
    assert status == 1
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["public_only"] is True
    assert data["private_counts"] == {"app": {"not-checked": 2, "ok": 1}}
    assert _run(gh, "check", "--spec", spec, "--repo", "app", "--format", "github") == 1
    assert capsys.readouterr().out.splitlines()[-1].startswith("::notice")


def test_check_argument_errors(gh: Gh, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    """Clone, paths-from and tier files need each other."""
    spec = str(SAMPLE_SPEC)
    assert _run(gh, "check", "--spec", spec, "--clone", str(tmp_path)) == 2
    assert "needs exactly one --repo" in capsys.readouterr().err
    assert _run(gh, "check", "--spec", spec, "--paths-from", "main") == 2
    assert "--paths-from needs --clone" in capsys.readouterr().err
    assert _run(gh, "check", "--spec", spec, "--tier", "files") == 2
    assert "--tier files reads a clone" in capsys.readouterr().err


def test_check_clone_paths_from(gh: Gh, runner: FakeRunner, tmp_path: Path) -> None:
    """The soft gate checks the items whose paths a clone changed."""
    clone = tmp_path / "clone"
    clone.mkdir()
    git(clone, "init", "-q", "-b", "main")
    commit_spec(clone, "x: 1\n", "base")
    git(clone, "tag", "base")
    (clone / "CITATION.cff").write_text("title: x\n", encoding="utf-8")
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "cff")
    out = tmp_path / "r.json"
    args = [
        "check",
        "--spec",
        str(SAMPLE_SPEC),
        "--repo",
        "app",
        "--tier",
        "files",
        "--clone",
        str(clone),
        "--paths-from",
        "base",
        "--format",
        "json",
        "--out",
        str(out),
    ]
    assert _run(gh, *args) == 1
    [result] = json.loads(out.read_text(encoding="utf-8"))["results"]
    assert (result["item"], result["status"]) == ("citation.file", "gap")
    assert runner.calls == []


def test_check_list_fails(gh: Gh, runner: FakeRunner, capsys: pytest.CaptureFixture[str]) -> None:
    """A failed request outside the repositories' checks exits 3."""
    runner.error("orgs/example-org/repos?type=all&per_page=100", "gh: Server Error (HTTP 500)")
    assert _run(gh, "check", "--spec", str(SAMPLE_SPEC)) == 3
    assert "HTTP 500" in capsys.readouterr().err


def test_plan(
    recorded: FakeRunner, gh: Gh, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Plan reads a results file; invalid files exit 2."""
    results = tmp_path / "r.json"
    _run(
        gh,
        "check",
        "--spec",
        str(SAMPLE_SPEC),
        "--tier",
        "admin",
        "--format",
        "json",
        "--out",
        str(results),
    )
    assert _run(gh, "plan", "--repo", "tool", "--results", str(results)) == 0
    assert capsys.readouterr().out.startswith("# Alignment plan: example-org/tool")
    out = tmp_path / "plan.md"
    assert _run(gh, "plan", "--repo", "tool", "--results", str(results), "--out", str(out)) == 0
    assert out.read_text(encoding="utf-8").startswith("# Alignment plan")
    for text in ("{", "[]"):
        results.write_text(text, encoding="utf-8")
        assert _run(gh, "plan", "--repo", "tool", "--results", str(results)) == 2
    assert _run(gh, "plan", "--repo", "tool", "--results", str(tmp_path / "none.json")) == 2
    assert "error:" in capsys.readouterr().err


def test_status_diff(gh: Gh, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    """status-diff prints Markdown or JSON; an unknown ref exits 2."""
    git(tmp_path, "init", "-q", "-b", "main")
    items = [item_data(id="prod", applies={"status": "production"})]
    commit_spec(tmp_path, spec_data(items=items, repos={"a": {"status": "testbed"}}), "base")
    git(tmp_path, "tag", "base")
    path = commit_spec(
        tmp_path, spec_data(items=items, repos={"a": {"status": "production"}}), "elevate"
    )
    assert _run(gh, "status-diff", "--spec", str(path), "--base", "base") == 0
    assert "  - now required: `prod`" in capsys.readouterr().out
    out = tmp_path / "d.json"
    assert (
        _run(
            gh,
            "status-diff",
            "--spec",
            str(path),
            "--base",
            "base",
            "--format",
            "json",
            "--out",
            str(out),
        )
        == 0
    )
    assert json.loads(out.read_text(encoding="utf-8"))[0]["change"] == "status"
    assert _run(gh, "status-diff", "--spec", str(path), "--base", "nope") == 2


def test_status_diff_gaps(
    gh: Gh, runner: FakeRunner, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """--gaps adds the current gap counts; --tier needs --gaps."""
    git(tmp_path, "init", "-q", "-b", "main")
    items = [item_data(id="prod", applies={"status": "production"}, tier="admin")]
    commit_spec(tmp_path, spec_data(items=items, repos={"a": {"status": "testbed"}}), "base")
    git(tmp_path, "tag", "base")
    path = commit_spec(
        tmp_path, spec_data(items=items, repos={"a": {"status": "production"}}), "elevate"
    )
    runner.json("repos/example-org/a", {"private": False, "default_branch": "main"})
    args = ["status-diff", "--spec", str(path), "--base", "base", "--format", "json"]
    assert _run(gh, *args, "--gaps") == 0
    [change] = json.loads(capsys.readouterr().out)
    assert (change["gaps"], change["not_checked"], change["hidden"]) == (0, 1, 0)
    assert _run(gh, *args[:-2], "--gaps") == 0
    assert "  - gaps now: 0 (1 not checked)\n" in capsys.readouterr().out
    assert _run(gh, *args, "--gaps", "--tier", "admin") == 0
    [change] = json.loads(capsys.readouterr().out)
    assert (change["gaps"], change["not_checked"], change["hidden"]) == (1, 0, 0)
    assert _run(gh, *args, "--tier", "admin") == 2
    assert "error: --tier needs --gaps" in capsys.readouterr().err


def test_module_entry_point(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Python -m repo_policy runs the command line."""
    monkeypatch.setattr(sys, "argv", ["repo-policy", "validate", "--spec", str(SAMPLE_SPEC)])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_module("repo_policy", run_name="__main__")
    assert exit_info.value.code == 0
    assert "valid" in capsys.readouterr().out


def test_github_format_is_public_only(
    recorded: FakeRunner, gh: Gh, capsys: pytest.CaptureFixture[str]
) -> None:
    """Annotations never carry private items."""
    _run(
        gh,
        "check",
        "--spec",
        str(SAMPLE_SPEC),
        "--repo",
        "ui",
        "--tier",
        "admin",
        "--format",
        "github",
    )
    out = capsys.readouterr().out
    assert "environments.release" not in out
    assert "rulesets.set" in out


def test_github_format_reports_hidden_failures(
    recorded: FakeRunner, gh: Gh, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Results hidden from annotations still fail visibly, without names."""
    from test_status_diff import git

    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", "README.md")
    status = _run(
        gh,
        "check",
        "--spec",
        str(SAMPLE_SPEC),
        "--repo",
        "app",
        "--tier",
        "files",
        "--clone",
        str(tmp_path),
        "--format",
        "github",
    )
    out = capsys.readouterr().out
    assert status == 1
    assert "failing results of private items or non-public repositories are hidden" in out
    assert "hidden" in out.splitlines()[-1]
    assert "app" not in out
