"""Tests of the asks that protected nothing and are gone (#154).

Measured on two weeks of recorded commands: these asks were never rejected,
and the gate can settle each case itself. The asks and denies next to them
that stay are pinned here too.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import git

import profile_gate as pg

Result = tuple[str, str] | None

PROFILES = """\
version: 1
unknown: ask
repositories:
  - match: you/*
    profile: owner-sole
"""

ORIGIN = "git@github.com:you/tool.git"
QUERY = "query($n: Int!) { viewer { login } }"


@pytest.fixture
def config(tmp_path: Path) -> Path:
    """Write the profiles file of these tests.

    Args:
        tmp_path: The test's directory.

    Returns:
        The file's path.
    """
    path = tmp_path / "profiles.yaml"
    path.write_text(PROFILES, encoding="utf-8")
    return path


def run(command: str, cwd: Path, config: Path) -> Result:
    """Run the hook on a command.

    Args:
        command: The Bash command.
        cwd: The working directory.
        config: The profiles file.

    Returns:
        The verdict and the reason, or None for no objection.
    """
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
    out = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(config)})
    if not out:
        return None
    spec = json.loads(out)["hookSpecificOutput"]
    return spec["permissionDecision"], spec["permissionDecisionReason"]


# 1. HEAD on a detached HEAD: git refuses the push


@pytest.fixture
def detached(make_repo: Callable[..., Path]) -> Path:
    """Create a clone with a detached HEAD, a GitHub origin and a local remote.

    Args:
        make_repo: The repository factory.

    Returns:
        The clone's path.
    """
    bare = make_repo("bare")
    git(bare, "config", "core.bare", "true")
    path = make_repo(origin=ORIGIN, local=str(bare))
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    git(path, *identity, "commit", "-q", "--allow-empty", "-m", "x")
    git(path, "checkout", "-q", "--detach")
    return path


@pytest.mark.parametrize("spec", ["HEAD", "@"])
def test_head_on_a_detached_head_passes(detached: Path, config: Path, spec: str) -> None:
    """Git pushes nothing for HEAD without a branch, so there is nothing to ask."""
    assert run(f"git push -u origin {spec}", detached, config) is None
    assert run(f"git -C {detached} push origin {spec} 2>&1 | tail -1", detached, config) is None
    # What the gate relies on: git itself refuses
    with pytest.raises(subprocess.CalledProcessError) as error:
        git(detached, "push", "local", spec)
    assert "not a full refname" in error.value.stderr


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param("git push", "ask", id="bare"),
        pytest.param("git push origin", "ask", id="no-refspec"),
        pytest.param("git checkout -q main; git push origin HEAD", "ask", id="switch-first"),
        pytest.param("git switch main && git push origin @", "ask", id="switch-at"),
        pytest.param("python3 x.py; git push origin HEAD", "ask", id="script-first"),
        pytest.param("git push origin HEAD:HEAD", "ask", id="to-head"),
        pytest.param("git push origin --delete HEAD", "ask", id="delete"),
        pytest.param("git push -d origin HEAD", "ask", id="delete-short"),
        pytest.param("git push origin HEAD:main", "deny", id="to-main"),
        pytest.param("git push origin HEAD main", "deny", id="and-main"),
        pytest.param("git push -f origin HEAD", "deny", id="force"),
    ],
)
def test_other_pushes_on_a_detached_head(
    detached: Path, config: Path, command: str, expected: str
) -> None:
    """Pushes that may update a branch ask or are denied as before."""
    result = run(command, detached, config)
    assert result is not None
    assert result[0] == expected


def test_unreadable_head_asks(
    detached: Path, config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where git can't tell the branch (a timeout), HEAD isn't taken as detached."""
    real = pg.run_git

    def no_head(args: list[str], ctx: pg.Context) -> str | None:
        return None if args[-1] == "HEAD" else real(args, ctx)

    monkeypatch.setattr(pg, "run_git", no_head)
    result = run("git push origin HEAD", detached, config)
    assert result is not None
    assert result[0] == "ask"


# 2. Queries read with "$(cat <file>)"


def test_query_from_cat_is_read(tmp_path: Path, config: Path) -> None:
    """A query from "$(cat <file>)" is checked like one from query=@<file>."""
    (tmp_path / "read.graphql").write_text(QUERY, encoding="utf-8")
    (tmp_path / "merge.graphql").write_text(
        "mutation { mergePullRequest(input: {}) { x } }", encoding="utf-8"
    )
    (tmp_path / "ref.graphql").write_text(
        "mutation { createRef(input: {}) { x } }", encoding="utf-8"
    )
    for name in ("read.graphql", f"{tmp_path}/read.graphql"):
        command = f'gh api graphql -f query="$(cat {name})" -F n=1 > r.json'
        assert run(command, tmp_path, config) is None
    for name, expected in (("merge", "deny"), ("ref", "ask")):
        result = run(f'gh api graphql -f query="$(cat {name}.graphql)"', tmp_path, config)
        assert result is not None
        assert result[0] == expected


def test_glab_query_from_cat(tmp_path: Path, config: Path) -> None:
    """Glab queries from "$(cat <file>)" are read too; mutations ask."""
    command = 'glab api graphql -f query="$(cat q)"'
    (tmp_path / "q").write_text(QUERY, encoding="utf-8")
    assert run(command, tmp_path, config) is None
    (tmp_path / "q").write_text("mutation { x }", encoding="utf-8")
    result = run(command, tmp_path, config)
    assert result is not None
    assert result[0] == "ask"


@pytest.mark.parametrize(
    "command",
    [
        pytest.param('gh api graphql -f query="$(cat missing)"', id="missing"),
        pytest.param('gh api graphql -f query="$(cat -n q)"', id="option"),
        pytest.param('gh api graphql -f query="$(cat q q)"', id="two-files"),
        pytest.param('gh api graphql -f query="$(cat q*)"', id="glob"),
        pytest.param('gh api graphql -f query="$(cat $F)"', id="variable"),
        pytest.param('gh api graphql -f query="$(cat q; cat r)"', id="two-commands"),
        pytest.param('gh api graphql -f query="$(sed p q)"', id="other-command"),
        pytest.param('gh api graphql -f query="{ $(cat q) }"', id="part-of-the-query"),
        pytest.param('gh api graphql -f query="$(cat .hidden)"', id="hidden"),
        pytest.param('gh api graphql -f query="$(cat /etc/hostname)"', id="outside"),
        pytest.param('gh api graphql -F query="$(cat at)"', id="names-a-file"),
        # Another command may change the file after the gate reads it
        pytest.param('cp r q; gh api graphql -f query="$(cat q)"', id="earlier-command"),
        pytest.param('gh api graphql -f query="$(cat q)" -f x="$(cp r q)"', id="substitution"),
        pytest.param(
            'gh api graphql -f query="$(cat q)" -f x="$(cp r q $((1)))"', id="nested-parentheses"
        ),
        pytest.param('cat <<E >q; gh api graphql -f query="$(cat q)"\nx\nE', id="heredoc"),
    ],
)
def test_unclear_queries_from_cat_ask(tmp_path: Path, config: Path, command: str) -> None:
    """Forms the gate can't read, or whose file may change, ask as before."""
    for name in ("q", "r", ".hidden"):
        (tmp_path / name).write_text(QUERY, encoding="utf-8")
    (tmp_path / "at").write_text("@q", encoding="utf-8")
    result = run(command, tmp_path, config)
    assert result is not None
    assert result[0] == "ask"


# 3. Release notes generated by GitHub


def test_generate_notes_passes(tmp_path: Path, config: Path) -> None:
    """Generating release notes changes nothing; release writes ask as before."""
    releases = "gh api repos/you/tool/releases"
    sha = "-f target_commitish=$(git rev-parse HEAD)"
    assert run(f"{releases}/generate-notes -f tag_name=v1 {sha}", tmp_path, config) is None
    for endpoint in ("", "/5", "/$ID", "/generate-notes$(cat x)"):
        result = run(f"{releases}{endpoint} -f tag_name=v1 {sha}", tmp_path, config)
        assert result is not None, endpoint
        assert result[0] == "ask", endpoint
    result = run(f"{releases}/generate-notes -X DELETE", tmp_path, config)
    assert result is not None
    assert result[0] == "deny"
