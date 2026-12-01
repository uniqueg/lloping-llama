"""Tests of status-diff and of the files helpers that run git."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import TODAY, item_data, make_spec, spec_data

from repo_policy.files import LocalFiles, changed_paths
from repo_policy.spec import SpecError
from repo_policy.status_diff import diff, render, spec_at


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
        ("gone", "removed", [], ["low"]),
        ("new", "added", ["low"], []),
    ]
    text = render(changes, "base")
    assert "- **a** (status): status testbed → production; kinds  → " in text
    assert "  - now required: `prod`" in text
    assert "- **gone** (removed): status testbed → None; kinds  → None" in text
    assert "  - no longer required: `low`" in text


def test_diff_items_only(repo: Path) -> None:
    """A new item that applies to an unchanged repository is an items change."""
    old = make_spec(spec_data(items=ITEMS[:1], repos={"a": {"status": "production"}}))
    new = make_spec(spec_data(items=ITEMS[:2], repos={"a": {"status": "production"}}))
    [change] = diff(old, new)
    assert (change["change"], change["required"]) == ("items", ["prod"])
    assert render(diff(new, new), "main").endswith("No repository's requirements change.\n")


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
    with pytest.raises(ValueError, match=r"git show nope:repo-policy\.yaml failed"):
        spec_at(path, "nope", TODAY)
    with pytest.raises(SpecError, match="invalid YAML"):
        spec_at(path, "HEAD", TODAY)


def test_changed_paths(repo: Path) -> None:
    """Changed files against a base; an unknown base is an error."""
    commit_spec(repo, "x: 1\n", "base")
    git(repo, "tag", "base")
    (repo / "README.md").write_text("x", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "readme")
    assert changed_paths(repo, "base") == ["README.md"]
    with pytest.raises(ValueError, match="git diff against nope failed"):
        changed_paths(repo, "nope")


def test_local_files(repo: Path) -> None:
    """A clone's files exclude .git; reads stay inside the clone."""
    commit_spec(repo, "x: 1\n", "base")
    files = LocalFiles(repo)
    assert files.tree() == ["policy/repo-policy.yaml"]
    assert files.read("policy/repo-policy.yaml") == "x: 1\n"
    assert files.read("none") is None
    assert files.read("../outside") is None
