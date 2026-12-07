"""Tests of the profile gate's protected-branch check for ``git push``.

Pushes to a repository's default branch or a protected branch are denied in
every profile. Most tests run with the GitHub lookup failing (see conftest),
so the fallback branches (``main``, ``master``, ``dev``, ``release/*``) and
the clone's ``refs/remotes/<remote>/HEAD`` count as protected. The lookup
tests put a stub ``gh`` first in ``PATH``, so no test calls the real gh or
the network.
"""

from __future__ import annotations

import json
import os
import stat
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import REAL_GH_READ, git

import profile_gate as pg

Result = tuple[str, str] | None

PROFILES = """\
version: 1
unknown: ask
repositories:
  - match: you/*
    profile: owner-sole
  - match: other-org/service
    profile: maintainer
    owner: carol
  - match: upstream-org/*
    profile: contributor
  - match: gitlab.example.com/you/*
    profile: owner-sole
"""

STUB = """\
#!/usr/bin/env bash
printf '%s\\n' "$*" >>"$STUB_GH_LOG"
case $2 in
  */rules/branches/*) out=${STUB_GH_RULES-}; fail=${STUB_GH_RULES_FAIL-} ;;
  */branches/*) out=${STUB_GH_CLASSIC-false}; fail=${STUB_GH_CLASSIC_FAIL-} ;;
  *) out=${STUB_GH_DEFAULT-main}; fail=${STUB_GH_DEFAULT_FAIL-} ;;
esac
if [[ -n $fail ]]; then
  echo "gh: $fail" >&2
  exit 1
fi
printf '%s\\n' "$out"
"""

ORIGIN = "git@github.com:you/tool.git"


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
    """Put a stub ``gh`` first in ``PATH`` and use the real API reader.

    Args:
        tmp_path: The test's directory.
        monkeypatch: Pytest's monkeypatch.

    Returns:
        The file the stub logs its arguments to.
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
    monkeypatch.setattr(pg, "gh_read", REAL_GH_READ)
    monkeypatch.setattr(pg, "STARTED", time.monotonic())
    return log


def run(command: str, cwd: Path, config: Path, session: str = "s1") -> Result:
    """Run the hook on a command.

    Args:
        command: The Bash command.
        cwd: The working directory.
        config: The profiles file.
        session: The session ID.

    Returns:
        The verdict and the reason, or None for no objection.
    """
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(cwd),
        "session_id": session,
    }
    out = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(config)})
    if not out:
        return None
    spec = json.loads(out)["hookSpecificOutput"]
    return spec["permissionDecision"], spec["permissionDecisionReason"]


def verdict(result: Result) -> str | None:
    """Get the verdict of a result.

    Args:
        result: The hook's result.

    Returns:
        ``deny``, ``ask`` or None.
    """
    return result[0] if result else None


def commit(repo: Path) -> None:
    """Make an empty commit, so that branches can be made and listed.

    Args:
        repo: The repository.
    """
    git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "x",
    )


# Refspecs


@pytest.mark.parametrize(
    "command",
    [
        "git push origin main",
        "git push origin HEAD:main",
        "git push origin +main",
        "git push origin refs/heads/main",
        "git push origin feature:refs/heads/main",
        "git push origin feature:dev",
        "git push origin heads/master",
        "git push origin release/1.0",
        "git push origin :main",
        "git push --delete origin main",
        "git push -d origin dev",
        "git push -u origin feature main",
        "git push origin main:",
        "git push --tags origin main",
        "git -C {repo} push origin HEAD:main",
        "git push origin @:main",
    ],
)
def test_refspecs_to_protected_branches_are_denied(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Every refspec form whose destination is a protected branch is denied."""
    repo = make_repo(origin=ORIGIN)
    result = run(command.format(repo=repo), repo, config)
    assert verdict(result) == "deny", command
    assert result is not None
    assert "never" in result[1], command


def test_deny_names_the_branch_and_the_rule(make_repo: Callable[..., Path], config: Path) -> None:
    """The reason names the branch and what to do instead."""
    repo = make_repo(origin=ORIGIN)
    assert run("git push origin HEAD:main", repo, config) == (
        "deny",
        "profile-gate: git push to you/tool updates main, the default branch or a protected "
        "branch: never push to these; push a feature branch and open a PR",
    )


@pytest.mark.parametrize(
    "command",
    [
        "git push -u origin HEAD",
        "git push origin HEAD",
        "git push origin @",
        "git push origin feature",
        "git push origin main:feature",
        "git push origin HEAD:refs/heads/fix-1",
        "git push origin refs/tags/v1.0",
        "git push origin v1.0:refs/tags/v1.0",
        "git push --tags",
        "git push --tags origin",
        "git push origin release",
        "git push origin release/1.0/x",
        "git push origin developer",
    ],
)
def test_pushes_to_other_branches_pass(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Feature branches, tags and names that only look protected pass."""
    repo = make_repo(origin=ORIGIN)
    assert run(command, repo, config) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "git push origin 'refs/heads/*:refs/heads/*'",
        "git push origin feature:HEAD",
        "git push origin 'x*'",
    ],
)
def test_unclear_destinations_ask(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A pattern or HEAD as destination asks (a pattern also as a glob the shell may expand)."""
    repo = make_repo(origin=ORIGIN)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "cannot tell what `git push` pushes" in result[1] or (
        "cannot tell which branches" in result[1]
    )


# Pushes without refspecs


@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git push origin",
        "git push -u origin HEAD",
        "git push --repo origin",
        f"git push {ORIGIN}",
        "git -C {repo} push",
        "cd {repo} && git push",
    ],
)
def test_bare_pushes_on_the_default_branch_are_denied(
    make_repo: Callable[..., Path], tmp_path: Path, config: Path, command: str
) -> None:
    """A push of the current branch is denied on a protected branch, also through -C."""
    repo = make_repo(initial="main", origin=ORIGIN)
    cwd = tmp_path if "{repo}" in command else repo
    result = run(command.format(repo=repo), cwd, config)
    assert verdict(result) == "deny", command


def test_bare_pushes_on_a_feature_branch_pass(
    make_repo: Callable[..., Path], tmp_path: Path, config: Path
) -> None:
    """The standard workflow passes: a feature branch pushed to its own name."""
    repo = make_repo(origin=ORIGIN)
    assert run("git push -u origin HEAD", repo, config) is None
    assert run(f"git -C {repo} push", tmp_path, config) is None
    git(repo, "config", "branch.feature.remote", "origin")
    git(repo, "config", "branch.feature.merge", "refs/heads/feature")
    assert run("git push", repo, config) is None


def test_bare_push_to_a_protected_upstream_is_denied(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """A feature branch that tracks main counts main as a target."""
    repo = make_repo(origin=ORIGIN)
    git(repo, "config", "branch.feature.remote", "origin")
    git(repo, "config", "branch.feature.merge", "refs/heads/main")
    assert verdict(run("git push", repo, config)) == "deny"
    # A refspec in the command replaces the upstream
    assert run("git push origin feature", repo, config) is None


def test_detached_head_asks(make_repo: Callable[..., Path], config: Path) -> None:
    """Without a current branch, the gate can't tell the target."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    git(repo, "checkout", "-q", "--detach")
    assert verdict(run("git push", repo, config)) == "ask"
    assert verdict(run("git push origin HEAD", repo, config)) == "ask"
    assert run("git push origin HEAD:refs/heads/fix-1", repo, config) is None


def test_stored_and_command_line_push_refspecs(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """``remote.<name>.push`` decides a bare push's targets, from -c or the config."""
    repo = make_repo(origin=ORIGIN)
    assert verdict(run("git -c remote.origin.push=HEAD:main push", repo, config)) == "deny"
    assert run("git -c remote.origin.push=HEAD:fix push", repo, config) is None
    git(repo, "config", "remote.origin.push", "refs/heads/feature:refs/heads/dev")
    assert verdict(run("git push", repo, config)) == "deny"
    # git maps a refspec without destination through remote.<name>.push
    assert verdict(run("git push origin feature", repo, config)) == "deny"
    assert run("git push origin feature:feature", repo, config) is None
    assert run("git push origin other", repo, config) is None


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("refs/heads/feat:refs/heads/main", "deny"),
        ("+feat:main", "deny"),
        ("heads/feat:heads/main", "deny"),
        ("refs/heads/feat", None),
        ("feat:refs/heads/fix", None),
        ("refs/heads/*:refs/heads/*", None),
        ("refs/heads/f*:refs/heads/release/*", "deny"),
        ("refs/heads/*:refs/remotes/x/*", None),
        ("refs/heads/feat:refs/tags/v1", None),
        ("refs/heads/fe*:refs/heads/fe", "ask"),
        ("refs/heads/feat:HEAD", "ask"),
        ("refs/heads/other*:refs/heads/main*", None),
        ("refs/heads/fe*at:refs/heads/ma*n", None),
        ("HEAD:refs/heads/main", None),
        ("refs/tags/*:refs/tags/*", None),
    ],
)
def test_refspecs_mapped_through_remote_push(
    make_repo: Callable[..., Path], config: Path, stored: str, expected: str | None
) -> None:
    """A refspec without destination goes where ``remote.<name>.push`` maps it."""
    repo = make_repo(origin=ORIGIN)
    result = run(f"git -c remote.origin.push={stored} push origin feat", repo, config)
    assert verdict(result) == expected, stored


@pytest.mark.parametrize("mode", ["upstream", "tracking", "UPSTREAM"])
def test_push_default_upstream_renames(
    make_repo: Callable[..., Path], config: Path, mode: str
) -> None:
    """With push.default=upstream, ``git push origin feat`` updates feat's upstream."""
    repo = make_repo(origin=ORIGIN)
    git(repo, "config", "branch.feat.remote", "origin")
    git(repo, "config", "branch.feat.merge", "refs/heads/main")
    assert run("git push origin feat", repo, config) is None
    command = f"git -c push.default={mode} push origin feat"
    assert verdict(run(command, repo, config)) == "deny"
    env = f"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=push.default GIT_CONFIG_VALUE_0={mode} "
    assert verdict(run(env + "git push origin feat", repo, config)) == "deny"
    # Without an upstream, only the name counts
    assert run(f"git -c push.default={mode} push origin other", repo, config) is None
    # A URL has no stored refspecs, but push.default still counts
    assert verdict(run(f"git -c push.default={mode} push {ORIGIN} feat", repo, config)) == "deny"


def test_head_is_never_renamed(make_repo: Callable[..., Path], config: Path) -> None:
    """HEAD and @ go to the current branch's name, whatever the renames say."""
    repo = make_repo(origin=ORIGIN)
    git(repo, "config", "branch.feature.remote", "origin")
    git(repo, "config", "branch.feature.merge", "refs/heads/main")
    git(repo, "config", "push.default", "upstream")
    assert run("git push -u origin HEAD", repo, config) is None
    assert run("git push origin @", repo, config) is None
    assert verdict(run("git push origin feature", repo, config)) == "deny"
    git(repo, "config", "--unset", "push.default")
    git(repo, "config", "remote.origin.push", "refs/heads/feature:refs/heads/main")
    assert run("git push origin HEAD", repo, config) is None


def test_remote_names_with_a_slash(make_repo: Callable[..., Path], config: Path) -> None:
    """A remote named like a path (my/fork) keeps its stored settings."""
    repo = make_repo()
    commit(repo)
    git(repo, "remote", "add", "my/fork", ORIGIN)
    assert run("git push my/fork feature", repo, config) is None
    git(repo, "config", "remote.my/fork.push", "refs/heads/x:refs/heads/main")
    assert verdict(run("git push my/fork x", repo, config)) == "deny"
    assert verdict(run("git push my/fork", repo, config)) == "deny"
    git(repo, "config", "--unset", "remote.my/fork.push")
    git(repo, "update-ref", "refs/remotes/my/fork/trunk", "HEAD")
    git(repo, "symbolic-ref", "refs/remotes/my/fork/HEAD", "refs/remotes/my/fork/trunk")
    assert verdict(run("git push my/fork HEAD:trunk", repo, config)) == "deny"
    git(repo, "config", "remote.my/fork.mirror", "true")
    result = run("git push my/fork", repo, config)
    assert result is not None
    assert "never force-push" in result[1]


def test_fork_upstream_doesnt_count(make_repo: Callable[..., Path], config: Path) -> None:
    """A bare push to the fork ignores the upstream of another remote (simple, current)."""
    repo = make_repo(origin=ORIGIN, upstream="git@github.com:other-org/service.git")
    git(repo, "config", "branch.feature.remote", "upstream")
    git(repo, "config", "branch.feature.merge", "refs/heads/main")
    git(repo, "config", "remote.pushDefault", "origin")
    assert run("git push", repo, config) is None
    assert run("git -c push.default=current push", repo, config) is None
    assert verdict(run("git -c push.default=upstream push", repo, config)) == "deny"
    # Pushing to the branch's own remote under simple counts the upstream
    git(repo, "config", "branch.feature.remote", "origin")
    assert verdict(run("git push", repo, config)) == "deny"
    assert run("git -c push.default=current push", repo, config) is None


def test_push_default_modes(make_repo: Callable[..., Path], config: Path) -> None:
    """``matching`` counts the local branches, ``nothing`` none."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    git(repo, "config", "push.default", "nothing")
    assert run("git push", repo, config) is None
    git(repo, "config", "push.default", "matching")
    assert run("git push", repo, config) is None
    git(repo, "branch", "main")
    assert verdict(run("git push", repo, config)) == "deny"


@pytest.mark.parametrize("flag", ["--all", "--branches", "--al", "--bra"])
def test_all_branches(make_repo: Callable[..., Path], config: Path, flag: str) -> None:
    """``--all``, ``--branches`` and ``:`` push every local branch."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    assert run(f"git push {flag} origin", repo, config) is None
    assert run("git push origin :", repo, config) is None
    assert verdict(run(f"git push {flag} origin dev", repo, config)) == "deny"
    git(repo, "branch", "master")
    assert verdict(run(f"git push {flag} origin", repo, config)) == "deny"
    assert verdict(run("git push origin :", repo, config)) == "deny"


def test_branches_that_cant_be_listed_ask(
    make_repo: Callable[..., Path], config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a branch list, ``--all`` and ``:`` ask."""
    repo = make_repo(origin=ORIGIN)
    real = pg.run_git

    def no_list(args: list[str], ctx: pg.Context) -> str | None:
        return None if "for-each-ref" in args else real(args, ctx)

    monkeypatch.setattr(pg, "run_git", no_list)
    assert verdict(run("git push --all origin", repo, config)) == "ask"
    assert verdict(run("git push --all origin feature", repo, config)) == "ask"
    assert verdict(run("git push origin :", repo, config)) == "ask"


def test_remote_head_of_the_clone_counts(make_repo: Callable[..., Path], config: Path) -> None:
    """The default branch the clone records (refs/remotes/origin/HEAD) is protected."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    git(repo, "update-ref", "refs/remotes/origin/trunk", "HEAD")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    assert verdict(run("git push origin HEAD:trunk", repo, config)) == "deny"
    # A URL has no recorded HEAD
    assert run(f"git push {ORIGIN} HEAD:trunk", repo, config) is None
    # A HEAD that points outside the remote's refs is ignored
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/trunk")
    assert run("git push origin HEAD:trunk", repo, config) is None


# Branches that an earlier command of the line may change


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git checkout -q -B main && git push origin HEAD", id="head"),
        pytest.param("git checkout -q -B main && git push -u origin HEAD", id="head-upstream"),
        pytest.param("git switch -C main; git push origin @", id="at"),
        pytest.param("git checkout -q -B main && git push origin HEAD:", id="head-colon"),
        pytest.param("git checkout -q -B main && git push", id="bare"),
        pytest.param("git checkout -q -B main && git push origin", id="remote-only"),
        pytest.param("git checkout -q -B main && git push --repo origin", id="repo-option"),
        pytest.param("git branch main && git push --all origin", id="all"),
        pytest.param("git branch main && git push origin :", id="matching-refspec"),
        pytest.param("git checkout -q -B main && git push --tags", id="tags-default-remote"),
        pytest.param("bash -c 'git checkout -q -B main; git push origin HEAD'", id="shell-string"),
        pytest.param("git push origin HEAD | cat", id="pipeline"),
        pytest.param("for b in main; do git push origin HEAD; done", id="loop-body"),
        pytest.param("X=$(git checkout -q -B main) git push origin HEAD", id="substitution"),
        pytest.param("git config push.default upstream && git push origin feat", id="push-config"),
        pytest.param(
            "git config branch.feat.merge refs/heads/main && git push origin feat",
            id="branch-config",
        ),
        pytest.param("cd . && git push", id="cd"),
        pytest.param("git branch main & git push origin HEAD", id="background"),
        pytest.param("git push -u origin HEAD 2>&1 | tail -5", id="pipeline-reader"),
        pytest.param("git status; git push origin HEAD:feat HEAD", id="mixed-refspecs"),
        pytest.param("git branch main; git push --all --tags origin", id="all-tags"),
        pytest.param(
            "git symbolic-ref refs/heads/feat refs/heads/main && git push origin feat",
            id="symbolic-ref",
        ),
        pytest.param("git update-ref refs/heads/feat HEAD; git push origin feat", id="update-ref"),
    ],
)
def test_current_branch_after_other_commands_asks(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A push of the current branch or local state asks when other commands share the line."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "an earlier command in the same line may change" in result[1], command
    assert "in a command of its own" in result[1], command


def test_current_branch_in_a_git_alias_after_other_commands_asks(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """A git ``!`` alias counts the commands before it, also for a push in it."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    git(repo, "config", "alias.ship", "!git push origin HEAD")
    assert run("git ship", repo, config) is None
    assert verdict(run("git checkout -q -B main && git ship", repo, config)) == "ask"
    git(repo, "config", "alias.ship", "!git checkout -q -B main && git push origin HEAD")
    assert verdict(run("git ship", repo, config)) == "ask"


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git status; git push origin feat", id="list"),
        pytest.param("git checkout -q -B main && git push origin feat fix", id="named-branches"),
        pytest.param("git config user.name x && git push origin feat", id="other-config"),
        pytest.param("git status; git push origin feat:feat feat", id="after-literal"),
        pytest.param("git config include.path more.cfg && git push origin feat", id="include"),
        pytest.param(
            "printf '[push]\\n\\tdefault = upstream\\n' >> .git/config; git push origin feat",
            id="append",
        ),
        pytest.param("cp more.cfg .git/config && git push origin feat", id="copy"),
        pytest.param(
            "echo 'ref: refs/heads/main' > .git/refs/heads/feat; git push origin feat",
            id="ref-file",
        ),
        pytest.param("git sr; git push origin feat", id="alias-symbolic-ref"),
        pytest.param("git cfg && git push origin feat", id="alias-config"),
    ],
)
def test_branches_without_destination_after_other_commands_ask(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A branch named without destination asks: git may push it elsewhere.

    Its upstream, push settings or a symbolic ref may change through
    commands the gate doesn't follow (a file written by another tool, a
    git ``!`` alias), so every such refspec counts.
    """
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    git(repo, "config", "alias.sr", "!git symbolic-ref refs/heads/feat refs/heads/main")
    git(repo, "config", "alias.cfg", "!git config branch.feat.merge refs/heads/main")
    assert run("git push origin feat", repo, config) is None
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "where git pushes 'feat'" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git checkout -q -B main; bash <<'EOF'\ngit push origin HEAD\nEOF", id="bash"),
        pytest.param(
            "git checkout -q -B main; bash -s <<'EOF'\ngit push origin HEAD\nEOF", id="bash-s"
        ),
        pytest.param(
            "git checkout -q -B main; bash <<EOF\ngit push origin HEAD\nEOF", id="unquoted"
        ),
        pytest.param(
            "git checkout -q -B main\nbash <<'EOF'\ngit push origin HEAD\nEOF", id="newline"
        ),
        pytest.param(
            "git checkout -q -B main; cat <<EOF\n$(git push origin HEAD)\nEOF", id="substitution"
        ),
        pytest.param(
            "git checkout -q -B main; bash <<'EOF'\n"
            "gh api -X PATCH repos/{owner}/{repo}/git/refs/heads/{branch} -f sha=abc\nEOF",
            id="gh-api",
        ),
        pytest.param(
            "git checkout -q -B main; cat <<EOF\n"
            "$(gh api -X PATCH repos/{owner}/{repo}/git/refs/heads/{branch} -f sha=abc)\nEOF",
            id="gh-api-substitution",
        ),
    ],
)
def test_heredoc_bodies_after_other_commands_ask(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Commands in a here-document body run after the commands before its owner."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "an earlier command in the same line may change" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("export GIT_DIR={decoy}; export -n GIT_DIR; {push}", id="export-n"),
        pytest.param("declare -x GIT_DIR={decoy}; declare +x GIT_DIR; {push}", id="declare-plus-x"),
        pytest.param("export GIT_DIR={decoy}; env -u GIT_DIR {push}", id="env-u"),
        pytest.param("git status; env -i PATH=/usr/bin {push}", id="env-i"),
        pytest.param("git status; timeout 5 env --unset=HOME {push}", id="env-unset-wrapped"),
        pytest.param("git status; env -C . -u GIT_DIR {push}", id="env-chdir-u"),
        pytest.param("git status; nice -n 5 env -u GIT_DIR {push}", id="nice-env-u"),
        pytest.param("git status; sudo -u x env -i {push}", id="sudo-env-i"),
        pytest.param("git status; env -vi {push}", id="env-cluster"),
        pytest.param("git status; env - {push}", id="env-dash"),
        pytest.param("set -a; GIT_DIR={decoy}; {push}", id="set-a"),
        pytest.param("set -o allexport; GIT_DIR={decoy}; {push}", id="allexport"),
        pytest.param("unset XDG_CONFIG_HOME; {push}", id="unset"),
        pytest.param("GIT_CONFIG_GLOBAL=/x; {push}", id="assignment"),
        pytest.param("typeset -x HOME=/x; {push}", id="typeset"),
        pytest.param("readonly GIT_WORK_TREE=/x; {push}", id="readonly"),
        pytest.param("local GIT_NAMESPACE=x; {push}", id="local"),
        pytest.param(
            "export GIT_DIR={decoy}; gh api -X PATCH repos/you/tool/git/refs/heads/feat -f sha=a",
            id="gh-api",
        ),
    ],
)
def test_git_environment_changes_ask(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Changing git's environment before a push makes the gate's reads unreliable."""
    decoy = make_repo("decoy", origin="../nowhere.git")
    commit(decoy)
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    text = command.format(decoy=decoy / ".git", push="git push origin feat:feat")
    result = run(text, repo, config)
    assert verdict(result) == "ask", text
    assert result is not None
    assert "git's environment" in result[1], text


@pytest.mark.parametrize(
    "owner",
    [
        pytest.param("export GIT_DIR={decoy}; bash <<'EOF'", id="export"),
        pytest.param("GIT_CONFIG_GLOBAL=/x; bash <<'EOF'", id="assignment"),
        pytest.param("git status; env -u GIT_DIR bash <<'EOF'", id="env-u-owner"),
        pytest.param("set -a; GIT_DIR={decoy}; bash <<'EOF'", id="set-a"),
        pytest.param("export GIT_DIR={decoy}; cat <<EOF", id="substitution"),
    ],
)
@pytest.mark.parametrize(
    "body",
    [
        pytest.param("git push origin feat:feat", id="push"),
        pytest.param(
            "gh api -X PATCH repos/{{owner}}/{{repo}}/git/refs/heads/{{branch}} -f sha=abc",
            id="gh-api",
        ),
    ],
)
def test_git_environment_changes_before_heredoc_bodies_ask(
    make_repo: Callable[..., Path], config: Path, owner: str, body: str
) -> None:
    """Here-document bodies see the environment changes of the commands before their owner."""
    decoy = make_repo("decoy", origin="../nowhere.git")
    commit(decoy)
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    line = f"$({body})" if owner.endswith("cat <<EOF") else body
    text = f"{owner}\n{line}\nEOF".format(decoy=decoy / ".git")
    result = run(text, repo, config)
    assert verdict(result) == "ask", text
    assert result is not None
    assert "git's environment" in result[1], text


def test_git_environment_changes_before_substitutions_ask(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """Command substitutions, checked before the line's commands, see its changes too."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run("export GIT_DIR=/x/.git; echo $(git push origin feat:feat)", repo, config)
    assert verdict(result) == "ask"
    assert result is not None
    assert "git's environment" in result[1]


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("export FOO=1; git push origin feat:feat", id="other-variable"),
        pytest.param("GIT_DIR=.git git push origin feat:feat", id="prefix"),
        pytest.param("git push origin feat:feat; export GIT_DIR=/x", id="after"),
        pytest.param("export GIT_DIR=.git", id="no-push"),
        pytest.param("git status; env FOO=1 git push origin feat:feat", id="env-assignment"),
        pytest.param("git status; env -v git push origin feat:feat", id="env-option"),
        pytest.param("git status; env -v", id="env-alone"),
        pytest.param("git status; env -Sxiu git push origin feat:feat", id="env-split-value"),
        pytest.param("git status; env -Cdir_u git push origin feat:feat", id="env-chdir-value"),
        pytest.param("git status; env -C dir_u git push origin feat:feat", id="env-chdir-word"),
        pytest.param("env -u GIT_DIR git push origin HEAD", id="lone-env-u"),
    ],
)
def test_other_environment_changes_pass(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Other variables, prefixes of the push itself and changes after it pass."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    assert run(command, repo, config) is None, command


def test_exported_variables_reach_git(tmp_path: Path) -> None:
    """Variables exported earlier reach the gate's git calls; unknown values don't."""
    git(tmp_path, "init", "-q")
    shell = pg.Shell(
        variables={"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "x.y", "GIT_CONFIG_VALUE_0": "z"},
        exported={"GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"},
    )
    ctx = pg.Context(tmp_path, shell=shell)
    assert pg.run_git(["config", "--get", "x.y"], ctx) == "z"
    shell.variables["GIT_CONFIG_COUNT"] = "$GIT_CONFIG_COUNT"
    assert pg.run_git(["config", "--get", "x.y"], ctx) is None


def test_symbolic_branch_refs_count_their_target(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """A branch that is a symbolic ref to another pushes that one."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    git(repo, "symbolic-ref", "refs/heads/feat", "refs/heads/main")
    assert verdict(run("git push origin feat", repo, config)) == "deny"
    assert verdict(run("git push origin refs/heads/feat", repo, config)) == "deny"
    git(repo, "symbolic-ref", "refs/heads/feat", "refs/remotes/origin/main")
    assert run("git push origin feat", repo, config) is None


def test_force_with_head_after_other_commands_is_denied(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """A + refspec stays a force push, whatever the line does before it."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run("git checkout -q -B main && git push origin +HEAD", repo, config)
    assert result is not None
    assert "never force-push" in result[1]


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git push -u origin HEAD && echo done", id="echo-after"),
        pytest.param("git push origin HEAD; git status", id="status-after"),
        pytest.param("git push origin HEAD && git checkout -q -B main", id="checkout-after"),
        pytest.param("git push origin HEAD # ship it", id="comment"),
        pytest.param("# ship it\ngit push origin HEAD", id="comment-before"),
    ],
)
def test_commands_after_the_push_pass(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Commands that run only after the push, and comments, change nothing it reads."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    assert run(command, repo, config) is None, command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git push origin HEAD", id="single"),
        pytest.param("bash -c 'git push -u origin HEAD'", id="single-shell-string"),
        pytest.param("git checkout -q -B main && git push origin HEAD:feat", id="literal-dst"),
        pytest.param("git checkout -q -B main && git push origin @:refs/heads/fix", id="at-dst"),
        pytest.param("git checkout -q -B main && git push origin v1:refs/tags/v1", id="tag"),
        pytest.param("git checkout -q -B main && git push --tags origin", id="tags-only"),
        pytest.param("git status; git push origin feat:feat", id="literal-named"),
    ],
)
def test_literal_destinations_after_other_commands_pass(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A single command, or a destination named literally, is read as before."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    assert run(command, repo, config) is None, command


def test_protected_branch_after_other_commands_still_denies(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """A protected branch the gate reads denies, even where the line may change it."""
    repo = make_repo(initial="main", origin=ORIGIN)
    commit(repo)
    assert verdict(run("git status && git push origin HEAD", repo, config)) == "deny"
    assert verdict(run("git status && git push origin feat:main", repo, config)) == "deny"


def test_ask_reasons_after_other_commands(make_repo: Callable[..., Path], config: Path) -> None:
    """The ask says what may change and what to do, for git push and gh api writes."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    assert run("git status; git push origin HEAD", repo, config) == (
        "ask",
        "profile-gate: cannot be sure which branches git push to you/tool updates (an earlier "
        "command in the same line may change the current branch); run it in a command of its "
        "own, or name the remote and the destination literally (`git push origin HEAD:<branch>`)",
    )
    endpoint = "repos/{owner}/{repo}/git/refs/heads/{branch}"
    assert run(f"git status; gh api -X PATCH {endpoint} -f sha=abc", repo, config) == (
        "ask",
        f"profile-gate: cannot be sure which branches gh api PATCH {endpoint} to you/tool "
        "updates (an earlier command in the same line may change the current branch); name the "
        "branch literally, in a command of its own",
    )


# Function bodies, coprocesses and traps

API_WRITE = "gh api -X PATCH repos/you/tool/git/refs/heads/main -f sha=abc"
API_CURRENT = "gh api -X PATCH repos/{owner}/{repo}/git/refs/heads/{branch} -f sha=abc"


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("function f { git push origin HEAD:main; }; f", id="function"),
        pytest.param("function f { git push origin HEAD:main; }", id="function-uncalled"),
        pytest.param("function f() { git push origin HEAD:main; }; f", id="function-parens"),
        pytest.param("f() { git push origin HEAD:main; }; f", id="posix-function"),
        pytest.param(
            "function f { function g { git push origin HEAD:main; }; }", id="nested-function"
        ),
        pytest.param(
            "if true; then function f { git push origin HEAD:main; }; fi", id="function-in-block"
        ),
        pytest.param(f"function f {{ {API_WRITE}; }}; f", id="function-gh-api"),
        pytest.param("coproc git push origin HEAD:main", id="coproc"),
        pytest.param("coproc { git push origin HEAD:main; }", id="coproc-group"),
        pytest.param("coproc ship { git push origin HEAD:main; }", id="coproc-named"),
        pytest.param(f"coproc {API_WRITE}", id="coproc-gh-api"),
        pytest.param("trap 'git push origin HEAD:main' EXIT", id="trap"),
        pytest.param("trap -- 'git push origin HEAD:main' INT TERM", id="trap-dashes"),
        pytest.param('trap "git push origin HEAD:main" TERM', id="trap-double-quotes"),
        pytest.param(f"trap '{API_WRITE}' EXIT", id="trap-gh-api"),
        pytest.param("function f g { git push origin HEAD:main; }; f", id="zsh-names"),
        pytest.param("time function f { git push origin HEAD:main; }; f", id="time-function"),
        pytest.param("time -p function f { git push origin HEAD:main; }; f", id="time-p-function"),
        pytest.param("! time function f { git push origin HEAD:main; }; f", id="not-time-function"),
        pytest.param(
            "bash -c 'time function f { git push origin HEAD:main; }; f'", id="time-shell-string"
        ),
        pytest.param(f"function f g h {{ {API_WRITE}; }}; g", id="zsh-names-gh-api"),
        pytest.param(
            "function f { trap 'git push origin HEAD:main' EXIT; }", id="trap-in-function"
        ),
        pytest.param(
            "bash -c \"trap 'git push origin HEAD:main' EXIT\"", id="trap-in-shell-string"
        ),
        pytest.param(
            "B=feat; trap 'git push origin HEAD:$B' INT; B=main", id="trap-signal-variable"
        ),
        pytest.param(
            "B=feat; trap 'git push origin HEAD:feat' INT; trap 'git push origin HEAD:$B' TERM; "
            "B=main",
            id="several-traps",
        ),
    ],
)
def test_functions_coprocesses_and_traps_are_checked(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Commands in function bodies, coprocesses and trap strings are checked."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run(command, repo, config)
    assert verdict(result) == "deny", command
    assert result is not None
    assert "never push to these" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            "function f { git push origin HEAD; }; git checkout -q -B main; f", id="function"
        ),
        pytest.param("function f { git push origin HEAD; }", id="function-alone"),
        pytest.param(
            "function f() { git push origin HEAD; }; git checkout -q -B main; f",
            id="function-parens",
        ),
        pytest.param(
            f"function f {{ {API_CURRENT}; }}; git checkout -q -B main; f", id="function-gh-api"
        ),
        pytest.param("coproc git push origin HEAD; git checkout -q -B main", id="coproc"),
        pytest.param(
            "coproc { git push origin HEAD; }; git checkout -q -B main", id="coproc-group"
        ),
        pytest.param(f"coproc {API_CURRENT}; git checkout -q -B main", id="coproc-gh-api"),
        pytest.param("trap 'git push origin HEAD' EXIT; git checkout -q -B main", id="trap"),
        pytest.param("trap 'git push origin HEAD' EXIT", id="trap-alone"),
        pytest.param(f"trap '{API_CURRENT}' EXIT", id="trap-gh-api"),
    ],
)
def test_functions_coprocesses_and_traps_count_as_compound(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Function bodies and traps run later, coprocesses alongside the line."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "an earlier command in the same line may change" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("trap - EXIT; git push origin HEAD:feat", id="reset"),
        pytest.param("trap EXIT; git push origin HEAD:feat", id="reset-short"),
        pytest.param("trap -p; git push origin HEAD:feat", id="print"),
        pytest.param("trap -p EXIT; git push origin HEAD:feat", id="print-signal"),
        pytest.param("trap -l; git push origin HEAD:feat", id="list"),
        pytest.param("trap '' INT; git push origin HEAD:feat", id="ignore"),
        pytest.param("trap; git push origin HEAD:feat", id="bare"),
        pytest.param("trap '' INT # git push origin HEAD:main", id="ignore-comment"),
        pytest.param("trap 'git push origin HEAD:feat' EXIT", id="literal-destination"),
        pytest.param("coproc git push origin HEAD:feat", id="coproc-literal-destination"),
        pytest.param("function f { git push origin HEAD:feat; }; f", id="function-literal"),
        pytest.param(
            "trap 'rm -rf \"$d\"' EXIT; git push origin HEAD:feat",
            id="trap-without-cd-or-assignment",
        ),
        pytest.param("trap 'echo hi' DEBUG; git push origin HEAD:feat", id="harmless-debug"),
        pytest.param(
            "trap ': ; true; printf %s x; test -f x; rm -f x' ERR; B=feat; git push origin HEAD:$B",
            id="harmless-err",
        ),
        pytest.param(
            "trap 'cd /; rm -rf \"$d\"' EXIT; git push origin HEAD:feat", id="exit-trap-with-cd"
        ),
        pytest.param(
            "trap 'cd /; B=x' INT TERM; git push origin HEAD:feat", id="signal-trap-with-cd"
        ),
    ],
)
def test_harmless_traps_coprocesses_and_functions_pass(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Traps that reset, print or ignore signals run nothing; literal targets pass."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    assert run(command, repo, config) is None, command


def test_traps_are_checked_in_the_directory_the_line_ends_in(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """An EXIT trap runs in the directory the line ends in."""
    repo = make_repo(origin=ORIGIN)
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    result = run(f"trap 'git push origin HEAD:feat' EXIT; cd {up}", repo, config)
    assert result is not None
    assert "contributors push to their fork only" in result[1]


def test_traps_are_checked_with_the_variables_the_line_ends_with(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """A trap string in single quotes expands its variables when it runs."""
    repo = make_repo(origin=ORIGIN)
    result = run("B=feat; trap 'git push origin HEAD:$B' EXIT; B=main", repo, config)
    assert verdict(result) == "deny"
    assert result is not None
    assert "never push to these" in result[1]
    assert "updates main" in result[1]


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("trap 'cd {up}' DEBUG; git push origin HEAD:feat", id="debug"),
        pytest.param("trap 'cd {up}' ERR; false; git push origin HEAD:feat", id="err"),
        pytest.param("trap 'pushd {up}' RETURN; git push origin HEAD:feat", id="return"),
        pytest.param("trap 'cd {up}' DEBUG; cd {repo}; git push origin HEAD:feat", id="cd-after"),
        pytest.param("trap 'echo \"x' DEBUG; git push origin HEAD:feat", id="unreadable"),
        pytest.param("T='cd {up}'; trap \"$T\" DEBUG; git push origin HEAD:feat", id="variable"),
        pytest.param("trap 'cd {up}' err; git push origin HEAD:feat", id="lower-case"),
        pytest.param("trap 'cd {up}' SIGDEBUG; git push origin HEAD:feat", id="sig-prefix"),
        pytest.param("trap 'cd {up}' ZERR; git push origin HEAD:feat", id="zsh-zerr"),
        pytest.param("trap 'cd {up}' INT DEBUG; git push origin HEAD:feat", id="several-signals"),
        pytest.param("TRAPDEBUG() {{ :; }}; git push origin HEAD:feat", id="zsh-trap-function"),
        pytest.param(
            "function TRAPZERR {{ :; }}; git push origin HEAD:feat", id="zsh-trap-keyword"
        ),
        pytest.param("trap 'echo $NO_SUCH_VAR_96' DEBUG; git push origin HEAD:feat", id="unknown"),
        pytest.param(
            'trap "git push origin HEAD:main" ERR; git push origin HEAD:feat', id="push-in-trap"
        ),
    ],
)
def test_traps_that_change_the_directory_make_it_unknown(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """DEBUG, ERR and RETURN traps run mid-line: a cd in a trap leaves the directory unknown."""
    repo = make_repo(origin=ORIGIN)
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    command = command.format(up=up, repo=repo)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "cannot resolve the remote 'origin'" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("trap 'B=main' DEBUG; B=feat; git push origin HEAD:$B", id="assignment"),
        pytest.param("trap 'read B' DEBUG; B=feat; git push origin HEAD:$B", id="read"),
        pytest.param("trap 'export B=main' ERR; B=feat; git push origin HEAD:$B", id="export"),
        pytest.param(
            "T='B=main'; trap \"$T\" DEBUG; B=feat; git push origin HEAD:$B", id="variable"
        ),
        pytest.param("trap 'eval B=main' DEBUG; B=feat; git push origin HEAD:$B", id="eval"),
        pytest.param(
            "f() { :; }; trap f DEBUG; B=feat; git push origin HEAD:$B", id="function-name"
        ),
        pytest.param("TRAPDEBUG() { :; }; B=feat; git push origin HEAD:$B", id="zsh-trap-function"),
        pytest.param("trap '. ./s.sh' DEBUG; B=feat; git push origin HEAD:$B", id="source"),
        pytest.param("trap 'B+=in' DEBUG; B=feat; git push origin HEAD:$B", id="append"),
        pytest.param("trap 'B[0]=main' DEBUG; B=feat; git push origin HEAD:$B", id="array"),
        pytest.param("trap 'print -v B main' DEBUG; B=feat; git push origin HEAD:$B", id="print-v"),
        pytest.param(
            "trap 'printf -v B main' RETURN; B=feat; git push origin HEAD:$B", id="printf-v"
        ),
    ],
)
def test_traps_that_assign_variables_make_them_unknown(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A mid-line trap may assign any variable before any later command.

    It leaves the directory unknown too, so the push asks for that first;
    the variable's state is checked on its own.
    """
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "cannot resolve the remote 'origin'" in result[1], command
    shell = pg.Shell()
    pg.actions_in(command.rpartition("; ")[0], repo, shell=shell)
    assert pg.expand("$B", shell) == "$B", command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("B=feat; function f { git push origin HEAD:$B; }; B=main; f", id="keyword"),
        pytest.param("B=feat; f() { git push origin HEAD:$B; }; B=main; f", id="posix"),
        pytest.param("B=feat; f() { :; git push origin HEAD:$B; }; B=main; f", id="later-command"),
        pytest.param(
            'B=feat; function f { bash -c "git push origin HEAD:$B"; }', id="shell-string"
        ),
        pytest.param("B=main; function f { :; B=feat; }; git push origin HEAD:$B", id="assignment"),
    ],
)
def test_variables_in_function_bodies_are_unknown(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A function body expands its variables when it is called, not where it is defined."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "isn't expanded" in result[1], command


def test_zsh_functions_with_several_names(make_repo: Callable[..., Path], config: Path) -> None:
    """In zsh, ``function f g h { ...; }`` defines three names; the cd is in the body."""
    repo = make_repo(origin=ORIGIN)
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    command = f"function f g h {{ cd {up}; }}; g; git push origin HEAD:feat"
    result = run(command, repo, config)
    assert verdict(result) == "ask"
    assert result is not None
    assert "cannot resolve the remote 'origin'" in result[1]


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("time function f {{ cd {up}; }}; f; git push origin HEAD:feat", id="time"),
        pytest.param(
            "time -p function f {{ cd {up}; }}; f; git push origin HEAD:feat", id="time-p"
        ),
    ],
)
def test_time_before_function_definitions(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """``time`` before ``function`` still defines a function: the cd is in its body."""
    repo = make_repo(origin=ORIGIN)
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    result = run(command.format(up=up), repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "cannot resolve the remote 'origin'" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("g() { B=main; }; B=feat; g; git push origin HEAD:$B", id="posix"),
        pytest.param("function g { :; B=main; }; B=feat; g; git push origin HEAD:$B", id="keyword"),
        pytest.param("g() { read B; }; B=feat; g; git push origin HEAD:$B", id="read"),
        pytest.param("g() { eval B=main; }; B=feat; g; git push origin HEAD:$B", id="eval"),
    ],
)
def test_assignments_in_function_bodies_stay_unknown(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A function may run anywhere later in the line: what it assigns stays unknown."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "isn't expanded" in result[1], command


@pytest.mark.parametrize(
    ("words", "index"),
    [
        pytest.param(["coproc", "git", "push"], 1, id="command"),
        pytest.param(["coproc", "ship", "git", "push"], 1, id="name-is-the-command"),
        pytest.param(["coproc", "ship", "{", "git"], 2, id="named-group"),
        pytest.param(["coproc", "ship", "if", "true"], 2, id="named-if"),
        pytest.param(["coproc", "ship", "[[", "-n", "x", "]]"], 2, id="named-test"),
        pytest.param(["coproc", "while", "true"], 1, id="loop"),
        pytest.param(["coproc", "{", "git"], 1, id="group"),
        pytest.param(["coproc"], 1, id="bare"),
        pytest.param(["then", "coproc", "git", "push"], 2, id="after-keyword"),
        pytest.param(["env", "coproc", "git", "push"], None, id="behind-env"),
        pytest.param(["sudo", "coproc", "git"], None, id="behind-sudo"),
        pytest.param(["git", "push"], None, id="none"),
    ],
)
def test_coproc_command(words: list[str], index: int | None) -> None:
    """The coprocess's command starts after ``coproc`` and a name before a compound command."""
    assert pg.coproc_command(words) == index
    assert pg.is_coproc(words) is (index is not None)


@pytest.mark.parametrize(
    ("words", "rest"),
    [
        pytest.param(["coproc", "ship", "{", "git", "push"], ["git", "push"], id="named-group"),
        pytest.param(["then", "coproc", "git", "push"], ["git", "push"], id="after-keyword"),
        pytest.param(["env", "coproc", "git", "push"], ["git", "push"], id="behind-env"),
        pytest.param(["sudo", "coproc", "ship", "{", "git"], ["git"], id="behind-sudo"),
    ],
)
def test_coprocesses_are_stripped_like_wrappers(words: list[str], rest: list[str]) -> None:
    """``coproc`` and its name go, also after keywords and wrappers (stricter than bash)."""
    assert pg.strip_wrappers(words, pg.Context(None)) == rest


def test_coprocesses_dont_change_the_directory(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """A cd in a coprocess runs in a subshell: later commands may run elsewhere."""
    repo = make_repo(origin=ORIGIN)
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    assert run(f"coproc cd {repo}; git push origin HEAD:feat", up, config) is not None
    assert run(f"coproc {{ cd {repo}; }}; git push origin HEAD:feat", up, config) is not None


@pytest.mark.parametrize(
    ("command", "compound"),
    [
        pytest.param("trap 'git status' EXIT", True, id="trap"),
        pytest.param("trap -- 'git status' EXIT", True, id="trap-dashes"),
        pytest.param("trap - EXIT", False, id="trap-reset"),
        pytest.param("trap -- - EXIT", False, id="trap-dashes-reset"),
        pytest.param("trap EXIT", False, id="trap-signal-alone"),
        pytest.param("trap -p EXIT", False, id="trap-print"),
        pytest.param("trap -l", False, id="trap-list"),
        pytest.param("trap '' INT", False, id="trap-ignore"),
        pytest.param("trap", False, id="trap-bare"),
    ],
)
def test_shell_compound_of_traps(tmp_path: Path, command: str, compound: bool) -> None:
    """A trap's command string runs later: it counts as compound."""
    shell = pg.Shell()
    pg.actions_in(command, tmp_path, shell=shell)
    assert shell.compound is compound


# Quoting, eval, assignment forms and source (#100)

API_UP = "gh api -X PATCH repos/{{owner}}/{{repo}}/git/refs/heads/feat -f sha=abc"


@pytest.mark.parametrize(
    "command",
    [
        pytest.param('g""it push origin HEAD:main', id="empty-double-quotes"),
        pytest.param("g''it push origin HEAD:main", id="empty-single-quotes"),
        pytest.param("g\\it push origin HEAD:main", id="backslash"),
        pytest.param("gi\\\nt push origin HEAD:main", id="line-continuation"),
        pytest.param("$'git' push origin HEAD:main", id="ansi-c"),
        pytest.param("$'\\x67it' push origin HEAD:main", id="ansi-c-hex"),
        pytest.param("$'\\147it' push origin HEAD:main", id="ansi-c-octal"),
        pytest.param("git push origin $'HEAD:m\\x61in'", id="ansi-c-refspec"),
        pytest.param("trap $'git push origin HEAD:main' EXIT", id="ansi-c-trap"),
        pytest.param("bash -c $'git push origin HEAD:main'", id="ansi-c-shell-string"),
        pytest.param('$"git" push origin HEAD:main', id="locale-quotes"),
        pytest.param("=git push origin HEAD:main", id="zsh-equals"),
        pytest.param("=env git push origin HEAD:main", id="zsh-equals-wrapper"),
        pytest.param("G=gi; ${G}t push origin HEAD:main", id="name-from-a-variable"),
        pytest.param('g""h api -X PATCH repos/you/tool/git/refs/heads/main -f sha=abc', id="gh"),
        pytest.param(
            "$'gh' api -X PATCH repos/you/tool/git/refs/heads/main -f sha=abc", id="gh-ansi-c"
        ),
        pytest.param(
            "gh api -X PATCH $'repos/you/tool/git/refs/heads/\\x6dain' -f sha=abc",
            id="gh-ansi-c-endpoint",
        ),
    ],
)
def test_quoted_and_escaped_names_are_checked(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Quotes, escapes and ANSI-C strings that the shell joins into a name are read like it."""
    repo = make_repo(origin=ORIGIN)
    result = run(command, repo, config)
    assert verdict(result) == "deny", command
    assert result is not None
    assert "never push to these" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git push origin HEAD:$'\\main'", id="unknown-letter"),
        pytest.param("git push origin HEAD:refs/heads/$'\\master'", id="unknown-letter-ref"),
        pytest.param("git push origin HEAD:$'\\dev'", id="unknown-letter-dev"),
        pytest.param("git push origin HEAD:$'main\\xzz'", id="hex-without-digits"),
        pytest.param("git push origin HEAD:$'main\\0'feat", id="nul"),
        pytest.param("git push origin HEAD:$'ma\\x00in'", id="hex-nul"),
        pytest.param("git push origin HEAD:$'\\x{6d}ain'", id="hex-braces"),
        pytest.param("git push origin HEAD:$'\\155\\400ain'", id="octal-over-a-byte"),
        pytest.param("git push origin HEAD:$'\\cAmain'", id="control"),
        pytest.param("git push origin HEAD:$'\\u006dain'", id="unicode"),
        pytest.param("git push origin HEAD:$'\\U0000006dain'", id="unicode-long"),
        pytest.param("git push origin HEAD:$'\\N{LATIN SMALL LETTER M}ain'", id="named"),
        pytest.param("git push origin HEAD:$'\\8'", id="not-octal"),
        pytest.param("$'\\git' push origin main", id="name-unknown-letter"),
        pytest.param("$'g\\it' push origin main", id="name-inner-letter"),
        pytest.param("$'\\u0067it' push origin HEAD:main", id="name-unicode"),
        pytest.param(
            "gh api -X PATCH repos/you/tool/git/refs/heads/$'\\main' -f sha=abc", id="gh-api"
        ),
        pytest.param("bash -c $'git push origin HEAD:\\x{6d}ain'", id="shell-string"),
        pytest.param("trap $'git push origin HEAD:\\main' EXIT", id="trap"),
    ],
)
def test_escapes_that_bash_and_zsh_read_differently_ask(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """An ``$'...'`` escape that bash and zsh decode differently can't be read: it asks."""
    repo = make_repo(origin=ORIGIN)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "cannot parse the command" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("cat <(git push origin HEAD:$'\\x6dain')", id="ansi-c-refspec"),
        pytest.param("cat <($'\\x67it' push origin main)", id="ansi-c-name"),
        pytest.param("cat <('git' push origin main)", id="quoted-name"),
        pytest.param("cat <(git push origin HEAD:'main')", id="quoted-refspec"),
        pytest.param("tee >(git push origin HEAD:'main')", id="output"),
        pytest.param("echo $(git push origin HEAD:'main')", id="command"),
        pytest.param("echo \"$(git push origin HEAD:'main')\"", id="command-in-quotes"),
        pytest.param("echo x # it's\necho $(git push origin HEAD:'main')", id="after-comment"),
    ],
)
def test_substitutions_are_read_with_their_quotes(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Quoted parts of a command or process substitution are read as the shell reads them."""
    repo = make_repo(origin=ORIGIN)
    result = run(command, repo, config)
    assert verdict(result) == "deny", command
    assert result is not None
    assert "never push to these" in result[1], command


def test_merges_in_quoted_process_substitutions_are_checked(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """A gh api merge with a quoted endpoint in a process substitution is checked."""
    repo = make_repo(origin=ORIGIN)
    command = "cat <(gh api -X PUT 'repos/upstream-org/tool/pulls/3/merge')"
    assert run(command, repo, config) is not None


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("echo x # it's\ngit push origin main # '", id="apostrophe"),
        pytest.param('echo x # say "hi\ngit push origin main # "', id="double-quote"),
        pytest.param("echo x # $'\ngit push origin main # '", id="ansi-c"),
        pytest.param("echo hi # x \\\ngit push origin main", id="continuation"),
    ],
)
def test_quotes_and_continuations_in_comments_end_with_the_line(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A comment ends at its line: quotes and a trailing backslash in it don't reach the next."""
    repo = make_repo(origin=ORIGIN)
    result = run(command, repo, config)
    assert verdict(result) == "deny", command
    assert result is not None
    assert "never push to these" in result[1], command


def test_comments_in_mid_line_traps_arent_harmless(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """A comment in a DEBUG trap may hide a command from a misreading: the trap counts."""
    repo = make_repo(origin=ORIGIN)
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    commit(repo)
    command = f"trap $'echo x # it\\'s\\ncd {up}\\n#\\'' DEBUG; git push origin HEAD:feat"
    result = run(command, repo, config)
    assert verdict(result) == "ask"
    assert result is not None
    assert "cannot resolve the remote 'origin'" in result[1]


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("noglob git push origin main", id="noglob"),
        pytest.param("nocorrect git push origin main", id="nocorrect"),
        pytest.param(": ; - git push origin main", id="dash"),
        pytest.param("noglob nocorrect - git push origin main", id="all"),
    ],
)
def test_zsh_precommand_modifiers_are_wrappers(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Zsh's ``noglob``, ``nocorrect`` and ``-`` run the command after them."""
    repo = make_repo(origin=ORIGIN)
    result = run(command, repo, config)
    assert verdict(result) == "deny", command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("/usr/bin/gi[t] push origin main", id="bracket"),
        pytest.param("/usr/bin/g?t push origin main", id="question-mark"),
        pytest.param("/usr/bin/g*t push origin main", id="star"),
        pytest.param("${:-git} push origin main", id="parameter-expansion"),
        pytest.param("${NO_SUCH_VAR_100:-gh} api -X PUT repos/you/tool/pulls/1/merge", id="gh"),
    ],
)
def test_command_names_the_gate_cant_tell_ask(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A command name with a glob or a ``${`` in a line that may push or merge asks."""
    repo = make_repo(origin=ORIGIN)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "cannot tell which command" in result[1], command


def test_ansi_c_force_pushes_are_denied(make_repo: Callable[..., Path], config: Path) -> None:
    """A refspec in ``$'...'`` is read like the shell reads it: ``+`` forces."""
    repo = make_repo(origin=ORIGIN)
    result = run("git push origin $'\\x2bHEAD:feat'", repo, config)
    assert verdict(result) == "deny"
    assert result is not None
    assert "never force-push" in result[1]


@pytest.mark.parametrize(
    "command",
    [
        'g""it push origin \'HEAD:main',
        "$'\\x67it' $'\\x70ush' origin 'HEAD:main",
    ],
)
def test_unreadable_commands_with_quoted_names_ask(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """The name filter of an unreadable command reads names the way the shell joins them."""
    repo = make_repo(origin=ORIGIN)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "cannot parse the command" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("eval cd {up}; git push origin HEAD:feat", id="eval"),
        pytest.param("eval 'cd {up}'; git push origin HEAD:feat", id="eval-string"),
        pytest.param("eval cd {up}; " + API_UP, id="eval-gh-api"),
        pytest.param("eval eval cd {up}; git push origin HEAD:feat", id="nested"),
        pytest.param('eval "cd {repo}; cd {up}"; git push origin HEAD:feat', id="several"),
    ],
)
def test_eval_changes_the_directory(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """``eval`` runs its string in the line's shell: a cd in it moves later commands."""
    repo = make_repo(origin=ORIGIN)
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    command = command.format(up=up, repo=repo)
    result = run(command, repo, config)
    assert result is not None, command
    assert "upstream-org/tool" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("f() {{ eval cd {up}; }}; f; git push origin HEAD:feat", id="function"),
        pytest.param("true && eval cd {up}; git push origin HEAD:feat", id="chain"),
        pytest.param("if true; then eval cd {up}; fi; git push origin HEAD:feat", id="block"),
        pytest.param("eval cd '$UNKNOWN_DIR_100'; git push origin HEAD:feat", id="unknown"),
    ],
)
def test_eval_that_may_not_run_leaves_the_directory_unknown(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """An ``eval`` in a function body, a chain or a block may or may not move the line."""
    repo = make_repo(origin=ORIGIN)
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    command = command.format(up=up)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "cannot resolve the remote 'origin'" in result[1], command


def test_eval_into_the_own_clone_passes(make_repo: Callable[..., Path], config: Path) -> None:
    """A literal cd in ``eval`` is followed, so a push from the right clone passes."""
    repo = make_repo(origin=ORIGIN)
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    commit(repo)
    assert run(f"eval cd {repo}; git push origin HEAD:feat", up, config) is None


@pytest.mark.parametrize(
    ("command", "outcome"),
    [
        pytest.param("eval B=main; git push origin HEAD:$B", "deny", id="assignment"),
        pytest.param("true && eval B=feat; git push origin HEAD:$B", "ask", id="chain"),
        pytest.param("B=main; bash -c 'B=feat'; git push origin HEAD:$B", "deny", id="bash-c"),
        pytest.param("B=main; sh -c 'B=feat; :'; git push origin HEAD:$B", "deny", id="sh-c"),
    ],
)
def test_assignments_in_eval_and_shell_strings(
    make_repo: Callable[..., Path], config: Path, command: str, outcome: str
) -> None:
    """``eval`` assigns in the line's shell; ``bash -c`` only in its own process."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    assert verdict(run(command, repo, config)) == outcome, command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("B=ma; B+=in; git push origin HEAD:$B", id="append"),
        pytest.param("B=feat; B[0]=main; git push origin HEAD:$B", id="element"),
        pytest.param("B=feat; B+=(main); git push origin HEAD:$B", id="append-array"),
        pytest.param("B=ma; export B+=in; git push origin HEAD:$B", id="export-append"),
        pytest.param("B=feat; declare B[0]=main; git push origin HEAD:$B", id="declare-element"),
        pytest.param("B=feat; local B+=x; git push origin HEAD:$B", id="local-append"),
        pytest.param("B=feat; unset 'B[0]'; git push origin HEAD:$B", id="unset-element"),
        pytest.param("B=feat; printf -v B main; git push origin HEAD:$B", id="printf-v"),
        pytest.param("B=feat; printf -vB main; git push origin HEAD:$B", id="printf-v-glued"),
        pytest.param("B=feat; print -v B main; git push origin HEAD:$B", id="zsh-print-v"),
        pytest.param("B=feat; mapfile -t B < f; git push origin HEAD:$B", id="mapfile"),
        pytest.param("B=feat; readarray B < f; git push origin HEAD:$B", id="readarray"),
        pytest.param("B=feat; getopts ab B; git push origin HEAD:$B", id="getopts"),
    ],
)
def test_other_assignment_forms_make_the_variable_unknown(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """Appends, array elements and builtins that assign leave the variable unknown."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "isn't expanded" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            "B=ma; B+=in; gh api -X PATCH repos/you/tool/git/refs/heads/$B -f sha=abc",
            id="append",
        ),
        pytest.param(
            "B=feat; printf -v B main; gh api -X PATCH repos/you/tool/git/refs/heads/$B -f sha=a",
            id="printf-v",
        ),
        pytest.param(
            "B=feat; . ./s.sh; gh api -X PATCH repos/you/tool/git/refs/heads/$B -f sha=abc",
            id="source",
        ),
    ],
)
def test_other_assignment_forms_in_api_writes_ask(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """``gh api`` branch writes see the same unknown variables."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    assert verdict(run(command, repo, config)) == "ask", command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("B=feat; . ./s.sh; git push origin HEAD:$B", id="dot"),
        pytest.param("B=feat; source ./s.sh; git push origin HEAD:$B", id="source"),
        pytest.param(". ./c.sh; git push origin HEAD:feat", id="directory"),
        pytest.param(". ./s.sh; git push origin HEAD:$HOME", id="environment"),
        pytest.param("f() {{ . ./s.sh; }}; B=feat; git push origin HEAD:$B", id="function"),
        pytest.param(". ./s.sh; cd {repo}; B=feat; git push origin HEAD:$B", id="git-env"),
        pytest.param(". .venv/bin/activate; git push origin HEAD:feat", id="venv"),
    ],
)
def test_source_makes_directory_variables_and_git_env_unknown(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A sourced file runs in the line's shell: it may change the directory and any variable."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run(command.format(repo=repo), repo, config)
    assert verdict(result) == "ask", command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("trap 'echo x >> ~/.gitconfig' DEBUG; git push origin HEAD:feat", id="append"),
        pytest.param("trap 'echo x > f' ERR; git push origin HEAD:feat", id="write"),
        pytest.param("trap 'echo x>f' RETURN; git push origin HEAD:feat", id="glued"),
        pytest.param("trap 'echo x &> f' DEBUG; git push origin HEAD:feat", id="both"),
        pytest.param("trap 'printf x 2>>f' DEBUG; git push origin HEAD:feat", id="stderr"),
        pytest.param("trap 'echo x >| f' DEBUG; git push origin HEAD:feat", id="clobber"),
        pytest.param("trap 'echo x > >(cat)' DEBUG; git push origin HEAD:feat", id="process"),
        pytest.param("trap 'echo x >&' DEBUG; git push origin HEAD:feat", id="no-target"),
    ],
)
def test_traps_with_redirections_arent_harmless(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A mid-line trap that writes to a file may change git's settings."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "cannot resolve the remote 'origin'" in result[1], command


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param("$'\\x67'i\\t push origin main", "deny", id="hex-then-letters"),
        pytest.param("$'\\147'\\i\\t push origin main", "deny", id="octal-then-letters"),
        pytest.param("g$'\\x69'\\t push origin main", "deny", id="letter-after"),
        pytest.param(
            "$'\\x67'l\\a\\b mr merge 1 -R https://gitlab.example.com/other/x",
            "ask",
            id="glab",
        ),
        pytest.param("/usr/bin/g? pr m$'\\x65'rg\\e 1 --repo other/x", "ask", id="gh-glob"),
    ],
)
def test_escapes_outside_ansi_c_quotes_are_plain_letters(
    make_repo: Callable[..., Path], config: Path, command: str, expected: str
) -> None:
    r"""Outside ``$'...'``, ``\t`` is the letter t: the name filter reads it so."""
    repo = make_repo(origin=ORIGIN)
    assert verdict(run(command, repo, config)) == expected, command


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param("(:)#'\ngit push origin main\n#'", "deny", id="subshell"),
        pytest.param("((1))#'\ngit push origin main\n#'", "deny", id="arithmetic"),
        pytest.param("( (:) )#'\ngit push origin main\n#'", "deny", id="nested"),
        pytest.param("(:)\\\n#'\ngit push origin main\n#'", "deny", id="continuation"),
        pytest.param("bash -c \"(:)#'\ngit push origin main\n#'\"", "deny", id="shell-string"),
        pytest.param("bash <<'EOF'\n(:)#'\ngit push origin main\n#'\nEOF", "deny", id="heredoc"),
        pytest.param("(:)# <<EOF\ngit push origin main\nEOF", "deny", id="no-heredoc"),
        pytest.param("x=(a)#'\ngit push origin main\n#'", "ask", id="zsh-array"),
        pytest.param("case a in a)#'\ngit push origin main\n#'\nesac", "ask", id="case"),
        pytest.param(
            "echo $(case a in a) :;; esac)#'\ngit push origin main\n#'", "ask", id="case-inside"
        ),
    ],
)
def test_comments_after_a_closing_parenthesis(
    make_repo: Callable[..., Path], config: Path, command: str, expected: str
) -> None:
    """A ``#`` after the ``)`` of a subshell or ``((...))`` starts a comment, as in the shell.

    After ``$(...)``, ``$((...))``, ``<(...)`` or ``>(...)`` it goes on as a
    word; where bash and zsh disagree (``x=(a)#``) or the gate can't tell
    which ``(`` the ``)`` closes (a ``case`` pattern), it asks.
    """
    repo = make_repo(origin=ORIGIN)
    assert verdict(run(command, repo, config)) == expected, command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git {push,origin} main", id="git-subcommand"),
        pytest.param("git -C . {push,origin} main", id="git-subcommand-after-option"),
        pytest.param("git {-C,.} push origin main", id="git-option"),
        pytest.param("command {git,push} origin main", id="wrapped-name"),
        pytest.param("{git,push} origin main", id="name"),
        pytest.param("gh {pr,merge} 1 --repo other/x", id="gh"),
        pytest.param("gh {api,-XDELETE} repos/other/x/git/refs/heads/main", id="gh-api"),
        pytest.param("glab {mr,merge} 1 -R https://gitlab.example.com/other/x", id="glab"),
        pytest.param("git pu?h origin main", id="git-subcommand-glob"),
        pytest.param("git pu[s]h origin main", id="git-subcommand-bracket"),
        pytest.param("gh p? merge 1 --repo other/x", id="gh-glob"),
    ],
)
def test_expansions_in_command_words_ask(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A brace expansion or glob up to the subcommand may make a push or merge of it."""
    repo = make_repo(origin=ORIGIN)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "cannot tell which" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git push origin ma[i]n", id="bracket"),
        pytest.param("git push origin mai?", id="question-mark"),
        pytest.param("git push origin 'HEAD:main*'", id="star"),
    ],
)
def test_globs_in_push_arguments_ask(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """A glob in a push argument may match a file named like a branch or an option."""
    repo = make_repo(origin=ORIGIN)
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "isn't expanded" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param('"${VENV}/bin/python" -m pytest tests/api -q', id="path-from-a-variable"),
        pytest.param("${PYTHON:-python3} scripts/merge.py --dry-run", id="default-value"),
        pytest.param('for f in tests/*.py; do "${f%.py}" --api; done', id="loop"),
        pytest.param("${=EDITOR} merge.txt", id="zsh-split"),
        pytest.param("/usr/bin/py* -m api.serve", id="glob"),
    ],
)
def test_unknown_command_names_without_a_gated_verb_pass(
    tmp_path: Path, config: Path, command: str
) -> None:
    """A command word the gate can't read asks only when an argument is a gated verb."""
    assert run(command, tmp_path, config) is None, command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git push -u origin HEAD", id="push-upstream"),
        pytest.param("git push origin HEAD:feat", id="push-refspec"),
        pytest.param("git -C {repo} push -u origin HEAD", id="push-dash-c"),
        pytest.param(
            "git commit -m \"$(cat <<'MSG'\nfix: x\n\nIt's done.\nMSG\n)\"", id="heredoc-commit"
        ),
        pytest.param(
            "gh pr create --draft --repo you/tool --title 'fix: x' --body-file /tmp/b.md",
            id="pr-create",
        ),
        pytest.param(
            "d=$(mktemp -d); trap 'rm -rf \"$d\"' EXIT; git push origin HEAD:feat", id="mktemp-trap"
        ),
        pytest.param("trap 'echo x >/dev/null 2>&1' DEBUG; git push origin HEAD:feat", id="null"),
        pytest.param("trap 'echo x >&2' ERR; git push origin HEAD:feat", id="duplicate"),
        pytest.param("trap 'echo x 2>&-' ERR; git push origin HEAD:feat", id="close"),
        pytest.param("echo $'a\\tb'; git push origin HEAD:feat", id="ansi-c-elsewhere"),
        pytest.param("[ -f x ] && git push origin HEAD:feat", id="test-bracket"),
        pytest.param("[[ -n x ]] && git push origin HEAD:feat", id="test-brackets"),
        pytest.param("ls *.md; git push origin HEAD:feat", id="glob-argument"),
        pytest.param("echo it\\'s # it's\ngit push origin HEAD:feat", id="apostrophe"),
        pytest.param("echo $(date)#x; git push origin HEAD:feat", id="hash-after-substitution"),
        pytest.param("echo $((1))#x; git push origin HEAD:feat", id="hash-after-arithmetic"),
        pytest.param("cat <(echo)#x; git push origin HEAD:feat", id="hash-after-process"),
        pytest.param("(cd x)# it's\ngit push origin HEAD:feat", id="comment-after-subshell"),
        pytest.param("ls {{a,b}}.md; git push origin HEAD:feat", id="brace-argument"),
    ],
)
def test_common_agent_commands_still_pass(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """The commands agents run every day keep passing."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    assert run(command.format(repo=repo), repo, config) is None, command


# Profiles


def test_every_profile_is_checked(make_repo: Callable[..., Path], config: Path) -> None:
    """Maintainers and unknown repositories are denied too; contributors keep their reason."""
    for name, remote in (
        ("maintained", "git@github.com:other-org/service.git"),
        ("unknown", "git@github.com:nobody/tool.git"),
    ):
        repo = make_repo(name, origin=remote)
        # The unknown repository asks once (no profile), then passes
        assert verdict(run("git push origin feature", repo, config, session=name)) in (None, "ask")
        assert run("git push origin feature", repo, config, session=name) is None
        result = run("git push origin main", repo, config, session=name)
        assert verdict(result) == "deny", name
        assert result is not None
        assert "updates main" in result[1]
    repo = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    result = run("git push origin main", repo, config)
    assert result is not None
    assert "contributors push to their fork only" in result[1]
    assert "updates main" not in result[1]


def test_profile_ask_and_branch_ask_combine(
    make_repo: Callable[..., Path], config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ``ask`` of the profile and an unclear target both show."""

    def asking(*args: object) -> pg.Decision:
        return pg.Decision("ask", "profile says ask")

    monkeypatch.setattr(pg, "profile_decision", asking)
    repo = make_repo(origin=ORIGIN)
    result = run("git push origin feature:HEAD", repo, config)
    assert verdict(result) == "ask"
    assert result is not None
    assert "profile says ask; cannot tell which branches" in result[1]
    result = run("git push origin main", repo, config)
    assert verdict(result) == "deny"
    assert run("git push origin feature", repo, config) == (
        "ask",
        "profile-gate: profile says ask",
    )


def test_gitlab_uses_the_fallback(tmp_path: Path, make_repo: Callable[..., Path]) -> None:
    """GitLab remotes get the fallback branches, without gh."""
    config = tmp_path / "profiles.yaml"
    config.write_text(PROFILES, encoding="utf-8")
    repo = make_repo(origin="git@gitlab.example.com:you/project.git")
    assert verdict(run("git push origin main", repo, config)) == "deny"
    assert verdict(run("git push origin release/2", repo, config)) == "deny"
    assert run("git push origin develop", repo, config) is None


# GitHub lookups


def test_default_branch_from_github(
    make_repo: Callable[..., Path], config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The API's default branch counts; fallback names don't when the lookup works."""
    monkeypatch.setenv("STUB_GH_DEFAULT", "trunk")
    monkeypatch.setenv("STUB_GH_CLASSIC_FAIL", "HTTP 404")
    repo = make_repo(origin=ORIGIN)
    assert verdict(run("git push origin HEAD:trunk", repo, config)) == "deny"
    assert run("git push origin HEAD:dev", repo, config) is None
    calls = gh_log.read_text(encoding="utf-8").splitlines()
    assert calls[0] == "api repos/you/tool --jq .default_branch"
    assert calls[1].startswith("api repos/you/tool/rules/branches/dev --jq ")
    assert calls[2] == "api repos/you/tool/branches/dev --jq .protected"


@pytest.mark.parametrize(
    ("rules", "classic", "expected"),
    [
        ("pull_request,deletion", "false", "deny"),
        ("update", "false", "deny"),
        ("required_status_checks", "false", "deny"),
        ("deletion,non_fast_forward,required_signatures,creation", "false", None),
        ("", "true", "deny"),
        ("", "false", None),
    ],
)
def test_rulesets_and_branch_protection(
    make_repo: Callable[..., Path],
    config: Path,
    gh_log: Path,
    monkeypatch: pytest.MonkeyPatch,
    rules: str,
    classic: str,
    expected: str | None,
) -> None:
    """A non-default branch is protected by protecting ruleset rules or classic protection."""
    monkeypatch.setenv("STUB_GH_RULES", rules)
    monkeypatch.setenv("STUB_GH_CLASSIC", classic)
    repo = make_repo(origin=ORIGIN)
    assert verdict(run("git push origin HEAD:staging", repo, config)) == expected


@pytest.mark.parametrize(
    ("variable", "error"),
    [
        ("STUB_GH_DEFAULT_FAIL", "HTTP 500"),
        ("STUB_GH_DEFAULT", ""),
        ("STUB_GH_RULES_FAIL", "HTTP 403"),
        ("STUB_GH_CLASSIC_FAIL", "HTTP 502"),
    ],
)
def test_lookup_failures_fall_back(
    make_repo: Callable[..., Path],
    config: Path,
    gh_log: Path,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    error: str,
) -> None:
    """A failed lookup protects the fallback branches only."""
    monkeypatch.setenv("STUB_GH_DEFAULT", "trunk")
    monkeypatch.setenv(variable, error)
    repo = make_repo(origin=ORIGIN)
    assert verdict(run("git push origin HEAD:release/7", repo, config)) == "deny"
    assert run("git push origin HEAD:staging", repo, config) is None


def test_lookups_are_cached_per_session(
    make_repo: Callable[..., Path], config: Path, gh_log: Path, tmp_path: Path
) -> None:
    """A session looks a repository and branch up once; failures aren't cached."""
    repo = make_repo(origin=ORIGIN)
    for _ in range(2):
        assert run("git push origin HEAD:staging", repo, config) is None
        assert verdict(run("git push origin HEAD:main", repo, config)) == "deny"
    assert len(gh_log.read_text(encoding="utf-8").splitlines()) == 3
    cache = json.loads((tmp_path / "state" / "profile-gate-branches.json").read_text())
    assert cache == {"s1": {"you/tool": {"default": "main", "branches": {"staging": False}}}}
    assert run("git push origin HEAD:staging", repo, config, session="s2") is None
    assert len(gh_log.read_text(encoding="utf-8").splitlines()) == 6
    # Without a session, nothing is cached
    assert run("git push origin HEAD:staging", repo, config, session="") is None
    assert run("git push origin HEAD:staging", repo, config, session="") is None
    assert len(gh_log.read_text(encoding="utf-8").splitlines()) == 12


def test_ssh_aliases_and_other_hosts(
    make_repo: Callable[..., Path], config: Path, gh_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An SSH alias of github.com is looked up; other hosts aren't."""
    monkeypatch.setenv("STUB_GH_DEFAULT", "trunk")
    repo = make_repo(origin="git@github-work:you/tool.git")
    assert verdict(run("git push origin HEAD:trunk", repo, config)) == "deny"
    assert gh_log.read_text(encoding="utf-8").startswith("api repos/you/tool ")
    other = make_repo("other", origin="git@gitlab.example.com:you/project.git")
    gh_log.write_text("", encoding="utf-8")
    assert verdict(run("git push origin HEAD:main", other, config)) == "deny"
    assert run("git push origin HEAD:trunk", other, config) is None
    assert gh_log.read_text(encoding="utf-8") == ""


def test_branch_names_are_quoted(
    make_repo: Callable[..., Path], config: Path, gh_log: Path
) -> None:
    """Special characters in a branch name are escaped in the endpoint."""
    repo = make_repo(origin=ORIGIN)
    assert run("git push origin 'HEAD:fix/a#b'", repo, config) is None
    assert "rules/branches/fix/a%23b " in gh_log.read_text(encoding="utf-8")


def test_gh_missing_or_out_of_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without gh or time left, a read gives None."""
    monkeypatch.setattr(pg, "STARTED", time.monotonic())
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    assert REAL_GH_READ("repos/you/tool", ".default_branch") is None
    monkeypatch.setattr(pg, "STARTED", time.monotonic() - pg.GH_BUDGET)
    assert REAL_GH_READ("repos/you/tool", ".default_branch") is None


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"s1": []}',
        '{"s1": {"you/tool": []}}',
        '{"s1": {"you/tool": {"default": "main", "branches": []}}}',
    ],
)
def test_broken_cache_is_replaced(
    make_repo: Callable[..., Path], config: Path, gh_log: Path, tmp_path: Path, content: str
) -> None:
    """A cache file that isn't what the gate wrote is ignored and rewritten."""
    path = tmp_path / "state" / "profile-gate-branches.json"
    path.parent.mkdir()
    path.write_text(content, encoding="utf-8")
    repo = make_repo(origin=ORIGIN)
    assert run("git push origin HEAD:staging", repo, config) is None
    cached = json.loads(path.read_text(encoding="utf-8"))
    assert cached["s1"]["you/tool"]["branches"] == {"staging": False}


def test_cache_keeps_the_latest_sessions(
    make_repo: Callable[..., Path], config: Path, gh_log: Path, tmp_path: Path
) -> None:
    """Old sessions drop out of the cache."""
    path = tmp_path / "state" / "profile-gate-branches.json"
    path.parent.mkdir()
    path.write_text(json.dumps({f"old{i}": {} for i in range(pg.MAX_SESSIONS)}))
    repo = make_repo(origin=ORIGIN)
    assert run("git push origin HEAD:staging", repo, config) is None
    cached = json.loads(path.read_text(encoding="utf-8"))
    assert len(cached) == pg.MAX_SESSIONS
    assert "old0" not in cached
    assert list(cached)[-1] == "s1"


def test_unwritable_cache_is_skipped(
    make_repo: Callable[..., Path], config: Path, gh_log: Path, tmp_path: Path
) -> None:
    """A cache that can't be written doesn't stop the check."""
    state = tmp_path / "state"
    state.write_text("a file, not a folder", encoding="utf-8")
    repo = make_repo(origin=ORIGIN)
    assert run("git push origin HEAD:staging", repo, config) is None
    assert verdict(run("git push origin HEAD:main", repo, config)) == "deny"
