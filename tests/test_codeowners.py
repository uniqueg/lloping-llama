"""Tests of the implement-issue skill's CODEOWNERS helper (``scripts/codeowners.py``).

The tests run git locally only, in temporary repositories; no test calls gh or the network.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import codeowners

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "skills" / "implement-issue" / "scripts" / "codeowners.py"


def run_git(repo: Path, *args: str) -> None:
    """Run git in a test repository, without signing or user config.

    Args:
        repo: The repository.
        *args: The git arguments.
    """
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.org",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.org",
    }
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def commit(repo: Path, files: dict[str, str], message: str) -> None:
    """Write files and commit them.

    Args:
        repo: The repository.
        files: Paths relative to the repository, and their content.
        message: The commit message.
    """
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    run_git(repo, "add", "--all")
    run_git(repo, "commit", "--quiet", "--message", message)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a repository with a `base` branch and change into it.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's monkeypatch fixture.

    Returns:
        The repository's path.
    """
    path = tmp_path / "repo"
    path.mkdir()
    run_git(path, "init", "--quiet", "--initial-branch", "base")
    commit(path, {"README.md": "x\n"}, "init")
    run_git(path, "checkout", "--quiet", "-b", "feature")
    monkeypatch.chdir(path)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    return path


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("*", "a/b/c.txt", True),
        ("*.py", "src/pkg/mod.py", True),
        ("*.py", "src/pkg/mod.pyc", False),
        ("/docs/", "docs/index.md", True),
        ("/docs/", "src/docs/index.md", False),
        ("docs/", "src/docs/index.md", True),
        ("docs/*", "docs/index.md", True),
        ("docs/*", "docs/sub/index.md", False),
        ("apps/", "apps/web/app.ts", True),
        ("**/logs", "deep/down/logs/x.log", True),
        ("**/logs", "logs", True),
        ("src/**/test_*.py", "src/a/b/test_x.py", True),
        ("src/**/test_*.py", "src/test_x.py", True),
        ("src/**", "src/a/b", True),
        ("file?.txt", "file1.txt", True),
        ("file?.txt", "file10.txt", False),
        ("build", "build/out.js", True),
        ("a.b", "axb", False),
        ("/*", "root.txt", True),
        ("/*", "sub/deep.txt", False),
    ],
)
def test_to_regex(pattern: str, path: str, matches: bool) -> None:
    """Patterns follow GitHub's gitignore-style matching.

    Args:
        pattern: A CODEOWNERS pattern.
        path: A repository path.
        matches: Whether the pattern covers the path.
    """
    assert bool(codeowners.to_regex(pattern).match(path)) is matches


def test_parse_and_last_match_wins() -> None:
    """Comments are skipped, the last matching line wins, and a bare pattern removes owners."""
    rules = codeowners.parse(
        "# a comment\n\n*  @everyone\n/docs/ @writers @editors\t# trailing comment\n/docs/x.md\n"
    )
    assert [r.pattern for r in rules] == ["*", "/docs/", "/docs/x.md"]
    found = codeowners.owner_of(rules, "docs/a.md")
    assert found is not None
    assert found.owners == ("@writers", "@editors")
    bare = codeowners.owner_of(rules, "docs/x.md")
    assert bare is not None
    assert bare.owners == ()
    assert codeowners.owner_of(codeowners.parse("/docs/ @w\n"), "src/a.py") is None


def test_main_reports_owners(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Changed paths get their owners; uncovered ones and file names with spaces are handled.

    Args:
        repo: The test repository.
        capsys: Pytest's output capture.
    """
    run_git(repo, "checkout", "--quiet", "base")
    commit(repo, {".github/CODEOWNERS": "/src/ @dev\n/docs/ @doc\n/docs/free.md\n"}, "owners")
    run_git(repo, "checkout", "--quiet", "-B", "feature")
    commit(
        repo,
        {"src/a b.py": "1\n", "docs/free.md": "2\n", "other.txt": "3\n"},
        "change",
    )
    assert codeowners.main(["base"]) == 0
    out = capsys.readouterr().out
    assert "CODEOWNERS (base:.github/CODEOWNERS) for changed paths:" in out
    assert "  src/a b.py: @dev   [/src/]" in out
    assert "  docs/free.md: (no owner)" in out
    assert "  other.txt: (no owner)" in out
    assert out.endswith("Owners to expect as reviewers: @dev\n")


def test_main_counts_old_path_of_a_rename(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A file moved out of an owned directory still reports the owners of its old path.

    Args:
        repo: The test repository.
        capsys: Pytest's output capture.
    """
    run_git(repo, "checkout", "--quiet", "base")
    commit(
        repo,
        {"CODEOWNERS": "/* @root\n/secure/ @sec\n", "secure/key.py": "secret = 1\n" * 20},
        "owners",
    )
    run_git(repo, "checkout", "--quiet", "-B", "feature")
    run_git(repo, "mv", "secure/key.py", "public.py")
    run_git(repo, "commit", "--quiet", "--message", "move")
    assert codeowners.main(["base"]) == 0
    out = capsys.readouterr().out
    assert "  secure/key.py: @sec   [/secure/]" in out
    assert "  public.py: @root   [/*]" in out
    assert out.endswith("Owners to expect as reviewers: @root @sec\n")


def test_main_no_owners_to_expect(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A CODEOWNERS file in a later location is found; no matching owner gives "none".

    Args:
        repo: The test repository.
        capsys: Pytest's output capture.
    """
    run_git(repo, "checkout", "--quiet", "base")
    commit(repo, {"docs/CODEOWNERS": "/src/ @dev\n"}, "owners")
    run_git(repo, "checkout", "--quiet", "-B", "feature")
    commit(repo, {"README.md": "changed\n"}, "change")
    assert codeowners.main(["base"]) == 0
    out = capsys.readouterr().out
    assert "(base:docs/CODEOWNERS)" in out
    assert out.endswith("Owners to expect as reviewers: none\n")


def test_main_without_codeowners(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A base without CODEOWNERS says so and succeeds.

    Args:
        repo: The test repository.
        capsys: Pytest's output capture.
    """
    assert codeowners.main(["base"]) == 0
    assert capsys.readouterr().out.startswith("No CODEOWNERS file on base (checked ")


def test_main_unknown_base(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An unknown base is an error, not "no CODEOWNERS file".

    Args:
        repo: The test repository.
        capsys: Pytest's output capture.
    """
    assert codeowners.main(["origin/nope"]) == 1
    assert "origin/nope is not a commit" in capsys.readouterr().err


def test_main_diff_fails(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing `git diff` is reported with git's error.

    Args:
        repo: The test repository.
        capsys: Pytest's output capture.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    run_git(repo, "checkout", "--quiet", "base")
    commit(repo, {"CODEOWNERS": "* @all\n"}, "owners")
    real = codeowners.git

    def fake(*args: str) -> subprocess.CompletedProcess[str]:
        if args[0] == "diff":
            return subprocess.CompletedProcess(list(args), 128, "", "fatal: broken\n")
        return real(*args)

    monkeypatch.setattr(codeowners, "git", fake)
    assert codeowners.main(["base"]) == 1
    assert capsys.readouterr().err == "fatal: broken\n"


@pytest.mark.parametrize("argv", [[], ["a", "b"]])
def test_main_usage(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    """Exactly one argument is required.

    Args:
        argv: The arguments.
        capsys: Pytest's output capture.
    """
    assert codeowners.main(argv) == 2
    assert capsys.readouterr().err.startswith("usage: codeowners.py BASE")


def test_main_reads_sys_argv(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without arguments, main reads sys.argv.

    Args:
        repo: The test repository.
        capsys: Pytest's output capture.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(sys, "argv", ["codeowners.py", "base"])
    assert codeowners.main() == 0
    assert "No CODEOWNERS file on base" in capsys.readouterr().out


def test_script_runs(repo: Path) -> None:
    """The script runs as a program, as the skill calls it.

    Args:
        repo: The test repository.
    """
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "base"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0
    assert done.stdout.startswith("No CODEOWNERS file on base")
