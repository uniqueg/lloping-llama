"""Tests of status-diff and of the files helpers that run git."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import ORG, TODAY, FakeRunner, item_data, make_spec, spec_data

from repo_policy.files import LocalFiles, changed_paths, run_git
from repo_policy.gh import Gh
from repo_policy.spec import DRY_RUN, READINESS, SpecError
from repo_policy.status_diff import count_gaps, diff, render, spec_at


def git(repo: Path, *args: str) -> None:
    """Run git in a test repository.

    Args:
        repo: The repository.
        args: The git arguments.
    """
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "tag.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
    )


def commit_spec(repo: Path, data: dict[str, Any] | str, message: str) -> Path:
    """Write the spec file and commit it.

    Args:
        repo: The repository.
        data: The spec data (or raw text).
        message: The commit message.

    Returns:
        The spec file.
    """
    path = repo / "policy" / "repo-policy.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(data if isinstance(data, str) else yaml.safe_dump(data), encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return path


ITEMS = [
    item_data(id="low", applies={"status": "prototype"}),
    item_data(id="prod", applies={"status": "production"}),
    item_data(id="img", applies={"status": "prototype", "kinds": ["image"]}),
]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Return an empty git repository.

    Args:
        tmp_path: A temporary directory.

    Returns:
        The repository.
    """
    git(tmp_path, "init", "-q", "-b", "main")
    return tmp_path


def test_diff(repo: Path) -> None:
    """Elevations, new kinds, new and removed repositories and items are listed."""
    old = spec_data(
        items=ITEMS[:2],
        repos={
            "a": {"status": "testbed"},
            "b": {"status": "testbed"},
            "c": {"status": "production"},
            "gone": {"status": "testbed"},
            "same": {"status": "prototype"},
        },
    )
    path = commit_spec(repo, old, "base")
    git(repo, "tag", "base")
    new = spec_data(
        items=ITEMS,
        repos={
            "a": {"status": "production"},
            "b": {"status": "testbed", "kinds": ["image"]},
            "c": {"status": "production", "kinds": ["python"]},
            "new": {"status": "prototype"},
            "same": {"status": "prototype"},
        },
    )
    commit_spec(repo, new, "change")
    changes = diff(spec_at(path, "base", TODAY), make_spec(new))
    assert [(c["repo"], c["change"], c["required"], c["dropped"]) for c in changes] == [
        ("a", "status", ["prod"], []),
        ("b", "kinds", ["img"], []),
        ("c", "kinds", [], []),
        ("gone", "removed", [], ["low", READINESS, DRY_RUN]),
        ("new", "added", ["low", READINESS, DRY_RUN], []),
    ]
    text = render(changes, "base")
    assert "- **a** (status): status testbed → production; kinds  → " in text
    assert "  - now required: `prod`" in text
    assert "- **gone** (removed): status testbed → None; kinds  → None" in text
    assert "  - no longer required: `low`, `release.readiness`" in text


def test_diff_items_only(repo: Path) -> None:
    """A new item that applies to an unchanged repository is an items change."""
    old = make_spec(spec_data(items=ITEMS[:1], repos={"a": {"status": "production"}}))
    new = make_spec(spec_data(items=ITEMS[:2], repos={"a": {"status": "production"}}))
    [change] = diff(old, new)
    assert (change["change"], change["required"]) == ("items", ["prod"])
    assert render(diff(new, new), "main").endswith("No repository's requirements change.\n")


def test_count_gaps(gh: Gh, runner: FakeRunner) -> None:
    """Only newly required public items of public repositories are counted."""
    items = [
        item_data(id="low", check={"type": "file", "path": "L"}),
        item_data(
            id="p.gap", applies={"status": "production"}, check={"type": "file", "path": "A"}
        ),
        item_data(id="p.ok", applies={"status": "production"}, check={"type": "file", "path": "B"}),
        item_data(id="p.private", applies={"status": "production"}, visibility="private"),
        item_data(id="p.admin", applies={"status": "production"}, tier="admin"),
    ]
    old = make_spec(
        spec_data(
            items=items,
            repos={
                "alpha": {"status": "testbed"},
                "beta": {"status": "testbed"},
                "gone": {"status": "testbed"},
            },
        )
    )
    new = make_spec(
        spec_data(
            items=items,
            repos={
                "alpha": {"status": "production"},
                "beta": {"status": "testbed", "kinds": ["image"]},
                "secret": {"status": "prototype"},
            },
        )
    )
    runner.json(f"repos/{ORG}/alpha", {"private": False, "default_branch": "main"})
    runner.raw(f"{ORG}/alpha", "B", "main", "x")
    runner.json(f"repos/{ORG}/secret", {"private": True, "default_branch": "main"})
    changes = count_gaps(diff(old, new), new, gh, TODAY)
    counts = [(c["repo"], c["gaps"], c["not_checked"], c["hidden"]) for c in changes]
    assert counts == [
        ("alpha", 1, 1, 1),
        ("beta", 0, 0, 0),
        ("gone", 0, 0, 0),
        ("secret", 0, 0, 3),
    ]
    paths = [call[-1] for call in runner.calls]
    # Only the new items of public repositories with new requirements are checked
    assert sorted(paths) == [
        f"repos/{ORG}/alpha",
        f"repos/{ORG}/alpha/contents/A?ref=main",
        f"repos/{ORG}/alpha/contents/B?ref=main",
        f"repos/{ORG}/secret",
    ]
    text = render(changes, "main", counted=True)
    assert "Gaps now in newly required items (public items only): 1\n" in text
    assert "  - gaps now: 1 (1 not checked, 1 not shown)" in text
    assert "  - gaps now: 0 (3 not shown)" in text
    assert text.count("gaps now:") == 2


def test_count_gaps_with_other_exceptions(gh: Gh, runner: FakeRunner) -> None:
    """Exceptions and confirmations of items that aren't new don't break the count."""
    items = [
        item_data(id="low", check={"type": "file", "path": "L"}),
        item_data(id="prod", applies={"status": "production"}),
    ]
    exception = {"item": "low", "reason": "later", "expires": "2026-12-10"}
    old = make_spec(
        spec_data(items=items, repos={"alpha": {"status": "testbed", "exceptions": [exception]}})
    )
    new = make_spec(
        spec_data(items=items, repos={"alpha": {"status": "production", "exceptions": [exception]}})
    )
    runner.json(f"repos/{ORG}/alpha", {"private": False, "default_branch": "main"})
    [change] = count_gaps(diff(old, new), new, gh, TODAY)
    assert (change["gaps"], change["not_checked"], change["hidden"]) == (1, 0, 0)


def test_count_gaps_unreadable_repository(gh: Gh, runner: FakeRunner) -> None:
    """A repository whose visibility can't be read hides its items."""
    old = make_spec(spec_data(repos={}))
    new = make_spec(spec_data(repos={"alpha": {"status": "prototype"}}))
    [change] = count_gaps(diff(old, new), new, gh, TODAY)
    assert (change["gaps"], change["not_checked"], change["hidden"]) == (0, 0, 3)
    assert f"repos/{ORG}/alpha" in [call[-1] for call in runner.calls]


def test_count_gaps_without_requirements(gh: Gh, runner: FakeRunner) -> None:
    """Without new requirements nothing is read and every count is zero."""
    old = make_spec(spec_data(repos={"alpha": {"status": "testbed"}}))
    new = make_spec(spec_data(repos={"alpha": {"status": "production"}}))
    assert count_gaps([], new, gh, TODAY) == []
    [change] = count_gaps(diff(old, new), new, gh, TODAY)
    assert (change["gaps"], change["not_checked"], change["hidden"]) == (0, 0, 0)
    assert runner.calls == []
    text = render([change], "main", counted=True)
    assert "Gaps now in newly required items (public items only): 0\n" in text
    assert "gaps now:" not in text


def test_spec_at_new_file(repo: Path) -> None:
    """A spec that didn't exist at the ref is None; everything is added."""
    commit_spec(repo, "", "empty")
    (repo / "policy" / "repo-policy.yaml").unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "remove")
    git(repo, "tag", "before")
    path = commit_spec(repo, spec_data(), "add")
    assert spec_at(path, "before", TODAY) is None
    [change] = diff(None, make_spec(spec_data()))
    assert change["change"] == "added"


def test_spec_at_errors(repo: Path) -> None:
    """Unknown refs and invalid old specs are errors."""
    path = commit_spec(repo, "a: [", "broken")
    with pytest.raises(ValueError, match="unknown ref nope"):
        spec_at(path, "nope", TODAY)
    with pytest.raises(SpecError, match="invalid YAML"):
        spec_at(path, "HEAD", TODAY)
    with pytest.raises(ValueError, match="invalid ref"):
        spec_at(path, "-p", TODAY)


def test_changed_paths(repo: Path) -> None:
    """Changed files against a base; an unknown base is an error."""
    commit_spec(repo, "x: 1\n", "base")
    git(repo, "tag", "base")
    (repo / "README.md").write_text("x", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "readme")
    assert changed_paths(repo, "base") == ["README.md"]
    with pytest.raises(ValueError, match="bad revision"):
        changed_paths(repo, "nope")
    with pytest.raises(ValueError, match="invalid base"):
        changed_paths(repo, "--output=x")


def test_local_files(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Only tracked files count; reads stay inside the clone."""
    commit_spec(repo, "x: 1\n", "base")
    (repo / "untracked.txt").write_text("u", encoding="utf-8")
    outside = tmp_path_factory.mktemp("outside") / "secret.json"
    outside.write_text("{}", encoding="utf-8")
    (repo / "link.json").symlink_to(outside)
    (repo / "gone.txt").write_text("g", encoding="utf-8")
    git(repo, "add", "link.json", "gone.txt")
    (repo / "gone.txt").unlink()
    files = LocalFiles(repo)
    assert files.tree() == ["gone.txt", "link.json", "policy/repo-policy.yaml"]
    assert files.read("policy/repo-policy.yaml") == "x: 1\n"
    assert files.read("untracked.txt") is None
    assert files.read("link.json") is None
    assert files.read("gone.txt") is None


def test_run_git_cannot_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A git that fails, can't be run or times out is a ValueError."""
    with pytest.raises(ValueError, match="git status failed: fatal: not a git repository"):
        run_git(tmp_path, "status")

    def fail(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("git", 60)

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(ValueError, match="git status failed: Command"):
        run_git(tmp_path, "status")
