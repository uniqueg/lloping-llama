"""Tests of the profile gate's guarded paths (``merge_asks``).

A stub ``gh`` placed first in ``PATH`` stands in for the GitHub API: it logs
its arguments and prints the file names the test sets, so no test calls the
real gh or the network.
"""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path

import pytest

import profile_gate as pg

Result = tuple[str, str] | None

PROFILES = """\
version: 1
profiles:
  developer:
    allowed_actions: [merge]
repositories:
  - match: you/kit
    profile: owner-sole
    merge_asks:
      who: owner-login
      paths: [hooks/, rules/*.md, "sweeper/**/rules.py", profiles.yaml]
  - match: you/plain
    profile: owner-sole
  - match: you/allowed
    profile: maintainer
    owner: carol
    allowed_actions: [merge]
    merge_asks: {who: carol, paths: [hooks/]}
  - match: other-org/svc
    profile: maintainer
    owner: carol
    merge_asks: {paths: [hooks/]}
  - match: other-org/dev
    profile: developer
    owner: carol
    merge_asks: {paths: [hooks/]}
  - match: upstream-org/*
    profile: contributor
    merge_asks: {who: x, paths: [hooks/]}
"""

STUB = """\
#!/usr/bin/env bash
printf '%s\\n' "$*" >>"$STUB_GH_LOG"
if [[ -n ${STUB_GH_FAIL:-} ]]; then
  echo "HTTP 404" >&2
  exit 1
fi
printf '%s' "${STUB_GH_FILES:-}"
"""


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


@pytest.fixture
def gh_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a stub ``gh`` first in ``PATH``.

    Args:
        tmp_path: The test's directory.
        monkeypatch: Pytest's monkeypatch.

    Returns:
        The file the stub logs its arguments to (one call per line).
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "gh"
    stub.write_text(STUB, encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "gh.log"
    log.touch()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_GH_LOG", str(log))
    monkeypatch.delenv("STUB_GH_FAIL", raising=False)
    monkeypatch.setenv("STUB_GH_FILES", "")
    monkeypatch.setattr(pg, "STARTED", time.monotonic())
    return log


def files(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Set the file names the stub ``gh`` returns.

    Args:
        monkeypatch: Pytest's monkeypatch.
        *names: The file names, one per line of output.
    """
    monkeypatch.setenv("STUB_GH_FILES", "".join(f"{n}\n" for n in names))


def run(command: str, cwd: Path, config: Path) -> Result:
    """Run the hook on a command.

    Args:
        command: The Bash command.
        cwd: The working directory.
        config: The profiles file.

    Returns:
        The verdict and the reason, or None for no objection.
    """
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(cwd),
        "session_id": "s1",
    }
    out = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(config)})
    if not out:
        return None
    spec = json.loads(out)["hookSpecificOutput"]
    return spec["permissionDecision"], spec["permissionDecisionReason"]


def calls(log: Path) -> list[str]:
    """Read the stub's calls.

    Args:
        log: The stub's log file.

    Returns:
        The argument lines, one per call.
    """
    return log.read_text(encoding="utf-8").splitlines()


def test_guarded_files_ask(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A merge of a PR that touches a guarded path asks, naming who merges."""
    files(monkeypatch, "docs/a.md", "hooks/gate.py", "rules/global.md")
    result = run("gh pr merge 7 --squash --repo you/kit", tmp_path, config)
    assert result is not None
    verdict, reason = result
    assert verdict == "ask"
    assert "owner-login" in reason
    assert "#7" in reason
    assert "hooks/gate.py, rules/global.md" in reason
    assert "docs/a.md" not in reason
    assert calls(gh_log) == [
        "api repos/you/kit/pulls/7/files?per_page=100 --paginate --jq "
        ".[] | .filename, (.previous_filename // empty)"
    ]


def test_unguarded_files_pass(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A merge of a PR that touches only other paths passes."""
    # The blank entry checks that empty output lines are skipped
    files(monkeypatch, "docs/a.md", "rules/sub/x.md", "", "skills/hooks/x.md")
    assert run("gh pr merge 7 --squash --repo you/kit", tmp_path, config) is None
    assert len(calls(gh_log)) == 1


def test_many_guarded_files_are_shortened(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The message lists a few guarded files and counts the rest."""
    files(monkeypatch, *(f"hooks/f{i}.py" for i in range(8)))
    result = run("gh pr merge 7 --repo you/kit", tmp_path, config)
    assert result is not None
    assert "hooks/f4.py" in result[1]
    assert "hooks/f5.py" not in result[1]
    assert "and 3 more" in result[1]


def test_old_name_of_a_renamed_file_counts(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old file name in the list (previous_filename, see the --jq filter) counts too."""
    files(monkeypatch, "other/gate.py", "hooks/gate.py")
    result = run("gh pr merge 7 --repo you/kit", tmp_path, config)
    assert result is not None
    assert result[0] == "ask"


def test_pr_url_selects_the_pr(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PR URL gives the repository and the number."""
    files(monkeypatch, "profiles.yaml")
    result = run("gh pr merge https://github.com/You/Kit/pull/9 --squash", tmp_path, config)
    assert result is not None
    assert result[0] == "ask"
    assert calls(gh_log)[0].startswith("api repos/you/kit/pulls/9/files?")


def test_pr_without_number_asks(tmp_path: Path, config: Path, gh_log: Path) -> None:
    """A merge without a PR number or URL (branch, current branch) asks."""
    for command in ("gh pr merge feature --repo you/kit", "gh pr merge --repo you/kit"):
        result = run(command, tmp_path, config)
        assert result is not None
        assert result[0] == "ask"
        assert "cannot tell which PR" in result[1]
    assert calls(gh_log) == []


def test_auto_merge_asks(tmp_path: Path, config: Path, gh_log: Path) -> None:
    """Auto-merge asks: later pushes may add guarded files before it merges."""
    result = run("gh pr merge 7 --auto --squash --repo you/kit", tmp_path, config)
    assert result is not None
    assert result[0] == "ask"
    assert "auto-merge" in result[1]
    assert calls(gh_log) == []


def test_file_list_failure_asks(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing or missing gh fails closed."""
    monkeypatch.setenv("STUB_GH_FAIL", "1")
    result = run("gh pr merge 7 --repo you/kit", tmp_path, config)
    assert result is not None
    assert result[0] == "ask"
    assert "cannot list the files of PR #7" in result[1]
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    result = run("gh pr merge 7 --repo you/kit", tmp_path, config)
    assert result is not None
    assert "cannot list the files of PR #7" in result[1]


def test_api_merges(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """API merges of a PR check its files; branch merges always ask."""
    files(monkeypatch, "hooks/gate.py")
    result = run("gh api -X PUT repos/you/kit/pulls/3/merge", tmp_path, config)
    assert result is not None
    assert "#3" in result[1]
    files(monkeypatch, "README.md")
    assert run("gh api -X PUT repos/you/kit/pulls/3/merge", tmp_path, config) is None
    # Into feat: a merge into main is denied as a protected-branch write first
    result = run("gh api repos/you/kit/merges -f base=feat -f head=x", tmp_path, config)
    assert result is not None
    assert "cannot tell which PR" in result[1]


def test_unguarded_repositories_skip_the_lookup(tmp_path: Path, config: Path, gh_log: Path) -> None:
    """Repositories without merge_asks, and pushes, never call gh."""
    assert run("gh pr merge 7 --repo you/plain", tmp_path, config) is None
    assert run("gh pr merge --auto --repo you/plain", tmp_path, config) is None
    remote = "git@github.com:you/kit.git"
    assert run(f"git push {remote} HEAD:feature", tmp_path, config) is None
    assert calls(gh_log) == []


def test_profile_verdicts_combine(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deny stays deny; an ask keeps both reasons; allowed merges still ask."""
    files(monkeypatch, "hooks/gate.py")
    result = run("gh pr merge 7 --repo upstream-org/tool", tmp_path, config)
    assert result is not None
    assert result[0] == "deny"
    assert calls(gh_log) == []
    result = run("gh pr merge 7 --repo other-org/svc", tmp_path, config)
    assert result is not None
    assert result[0] == "ask"
    assert "ask carol" in result[1]
    assert "carol merges these" in result[1]
    for repo in ("you/allowed", "other-org/dev"):
        result = run(f"gh pr merge 7 --repo {repo}", tmp_path, config)
        assert result is not None
        assert result[0] == "ask"
        assert "guarded paths" in result[1]
    files(monkeypatch, "docs/x.md")
    result = run("gh pr merge 7 --repo other-org/svc", tmp_path, config)
    assert result is not None
    assert "guarded paths" not in result[1]
    assert run("gh pr merge 7 --repo you/allowed", tmp_path, config) is None


@pytest.mark.parametrize(
    ("value", "needle"),
    [
        ("[hooks/]", "`merge_asks` must be a mapping"),
        ("{who: x}", "`merge_asks.paths` must be a non-empty list"),
        ("{paths: []}", "`merge_asks.paths` must be a non-empty list"),
        ("{paths: [1]}", "`merge_asks.paths` must be a non-empty list"),
        ("{paths: ['']}", "`merge_asks.paths` must be a non-empty list"),
        ("{paths: [a/], who: [x]}", "`merge_asks.who` must be a GitHub login"),
        ("{paths: [a/], extra: 1}", "unknown `merge_asks` field"),
        ("{paths: [/hooks/]}", "drop the leading /"),
    ],
)
def test_invalid_merge_asks(tmp_path: Path, value: str, needle: str) -> None:
    """An invalid merge_asks field makes gated actions ask."""
    path = tmp_path / "bad.yaml"
    path.write_text(
        f"repositories:\n  - match: you/kit\n    profile: owner-sole\n    merge_asks: {value}\n",
        encoding="utf-8",
    )
    result = run("gh pr merge 1 -R you/kit", tmp_path, path)
    assert result is not None
    assert result[0] == "ask"
    assert needle in result[1]


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("hooks/", "hooks/a.py", True),
        ("hooks/", "hooks/sub/a.py", True),
        ("hooks/", "hooks", True),
        ("hooks", "hooks/a.py", True),
        ("hooks", "hooksx/a.py", False),
        ("hooks/", "skills/hooks/a.py", False),
        ("generic/*/settings/", "generic/x/settings/a/b.json", True),
        ("generic/*/settings/", "generic/x/y/settings/a.json", False),
        ("rules/*.md", "rules/global.md", True),
        ("rules/*.md", "rules/sub/global.md", False),
        ("sweeper/**/rules.py", "sweeper/rules.py", True),
        ("sweeper/**/rules.py", "sweeper/a/b/rules.py", True),
        ("sweeper/**/rules.py", "sweeper/a/rules.pyc", False),
        ("generic/*/settings/**", "generic/x/settings/a.json", True),
        ("profiles.yaml", "profiles.yaml", True),
        ("profiles.yaml", "me/profiles.yaml", False),
        ("rules/*.md", "rules/global.md/x", True),
        ("file?.md", "file1.md", True),
        ("file?.md", "file/.md", False),
        ("a+b.md", "a+b.md", True),
    ],
)
def test_path_match(pattern: str, path: str, matches: bool) -> None:
    """Guarded path patterns: trailing / for folders, * within a folder, ** across."""
    assert pg.path_match(pattern, path) is matches


@pytest.mark.parametrize(
    ("command", "pr"),
    [
        ("gh pr merge '#7' --repo you/kit", "7"),
        ("gh pr merge -R you/kit 7 --squash", "7"),
        ("gh pr merge --squash -R you/kit -- 7", "7"),
        ("gh pr merge https://github.com/you/kit/pull/7?x=1", "7"),
        ("gh pr merge https://github.com/you/kit/pull/7/ -R you/kit", "7"),
        ("gh api -X PUT repos/you/kit/pulls/7/merge?x=1", "7"),
    ],
)
def test_pr_forms(
    tmp_path: Path,
    config: Path,
    gh_log: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    pr: str,
) -> None:
    """Every way of naming the PR lists its files."""
    files(monkeypatch, "hooks/gate.py")
    result = run(command, tmp_path, config)
    assert result is not None
    assert f"PR #{pr} touches guarded paths" in result[1]
    assert calls(gh_log)[0].startswith(f"api repos/you/kit/pulls/{pr}/files?")


def test_url_repository_counts_besides_repo_flag(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PR URL's repository is checked even when --repo names another one."""
    files(monkeypatch, "hooks/gate.py")
    command = "gh pr merge https://github.com/you/kit/pull/5 -R you/plain --squash"
    result = run(command, tmp_path, config)
    assert result is not None
    assert "in you/kit" in result[1]
    result = run("gh pr merge https://github.com/you/kit/pull/5 --auto", tmp_path, config)
    assert result is not None
    assert "auto-merge" in result[1]


def test_push_in_the_same_command_asks(tmp_path: Path, config: Path, gh_log: Path) -> None:
    """A push in the same command may change the PR after the files are listed."""
    remote = "git@github.com:you/kit.git"
    result = run(f"git push {remote} HEAD:feat && gh pr merge 5 --repo you/kit", tmp_path, config)
    assert result is not None
    assert result[0] == "ask"
    assert "also pushes" in result[1]
    assert calls(gh_log) == []


def test_file_list_limits(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A list GitHub may have cut short, or no time left, asks."""
    files(monkeypatch, *(f"docs/f{i}.md" for i in range(pg.MAX_PR_FILES)))
    result = run("gh pr merge 7 --repo you/kit", tmp_path, config)
    assert result is not None
    assert "cannot list the files of PR #7" in result[1]
    files(monkeypatch, "docs/a.md")
    monkeypatch.setattr(pg, "STARTED", time.monotonic() - pg.GH_BUDGET)
    result = run("gh pr merge 7 --repo you/kit", tmp_path, config)
    assert result is not None
    assert "cannot list the files of PR #7" in result[1]
    assert len(calls(gh_log)) == 1


def test_who_defaults_to_the_entry_people(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without who, the message names the entry's owner or maintainer, else the owner."""
    files(monkeypatch, "hooks/gate.py")
    path = tmp_path / "who.yaml"
    path.write_text(
        "repositories:\n"
        "  - match: you/blessed\n    profile: owner-blessed-maintainer\n    maintainer: alice\n"
        "    merge_asks: {paths: [hooks/]}\n"
        "  - match: you/sole\n    profile: owner-sole\n    merge_asks: {paths: [hooks/]}\n",
        encoding="utf-8",
    )
    result = run("gh pr merge 7 --repo you/blessed", tmp_path, path)
    assert result is not None
    assert "alice merges these" in result[1]
    result = run("gh pr merge 7 --repo you/sole", tmp_path, path)
    assert result is not None
    assert "the owner merges these" in result[1]


@pytest.mark.parametrize(
    "edit",
    [
        "gh pr edit 12 -R you/kit --base main",
        "gh pr edit https://github.com/you/kit/pull/12 -B main",
        "gh pr edit 12 --repo=you/kit --base=main --title x",
        "gh api -X PATCH repos/you/kit/pulls/12 -f base=main",
    ],
)
def test_base_change_in_the_same_command_asks(
    tmp_path: Path, config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch, edit: str
) -> None:
    """A base change in the same command changes the files the merge lands."""
    files(monkeypatch, "docs/a.md")
    result = run(f"{edit} && gh pr merge 12 -R you/kit --squash", tmp_path, config)
    assert result is not None
    assert "changes a PR's base" in result[1]
    assert calls(gh_log) == []


def test_other_edits_pass(tmp_path: Path, config: Path, gh_log: Path) -> None:
    """Base changes alone, other edits and other PATCH calls are no objection."""
    for command in (
        "gh pr edit 12 -R you/kit --base main",
        "gh pr edit 12 -R upstream-org/tool --base main",
        "gh api -X PATCH repos/you/kit/pulls/12 -f base=main",
        "gh pr edit 12 -R you/kit --title x",
        "gh api -X PATCH repos/you/kit/pulls/12 -f title=x",
    ):
        assert run(command, tmp_path, config) is None, command
    result = run("gh pr edit 12 -R justaname --base main", tmp_path, config)
    assert result is not None
    assert "cannot read the repository" in result[1]


def test_other_github_hosts(tmp_path: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another GitHub instance is asked with --hostname; an SSH alias isn't."""
    files(monkeypatch, "hooks/gate.py")
    path = tmp_path / "hosts.yaml"
    path.write_text(
        "repositories:\n"
        "  - match: ghe.example.com/you/kit\n    profile: owner-sole\n"
        "    merge_asks: {paths: [hooks/]}\n",
        encoding="utf-8",
    )
    result = run("gh pr merge https://ghe.example.com/you/kit/pull/3", tmp_path, path)
    assert result is not None
    assert calls(gh_log)[0].startswith("api --hostname ghe.example.com repos/you/kit/pulls/3/")
