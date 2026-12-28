"""Tests of the profile-gate hook."""

from __future__ import annotations

import builtins
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import git

import profile_gate as pg
import profile_gate_common as pgc

Result = tuple[str, str] | None

# Remote and refspec of the pushes that must pass after other commands: a bare
# push, HEAD or a branch without destination there asks, because an earlier
# command may change where it goes (see test_profile_gate_branches.py)
TARGET = "origin feature:feature"


def run(
    command: str,
    cwd: Path,
    config: Path,
    session: str = "s1",
    tool: str = "Bash",
) -> Result:
    """Run the hook on a command.

    Args:
        command: The Bash command.
        cwd: The working directory.
        config: The profiles file.
        session: The session ID.
        tool: The tool name.

    Returns:
        The verdict and the reason, or None for no objection.
    """
    payload = {
        "tool_name": tool,
        "tool_input": {"command": command},
        "cwd": str(cwd),
        "session_id": session,
    }
    out = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(config)})
    if not out:
        return None
    spec = json.loads(out)["hookSpecificOutput"]
    assert spec["hookEventName"] == "PreToolUse"
    return spec["permissionDecision"], spec["permissionDecisionReason"]


# Input handling


def test_no_config_does_nothing(tmp_path: Path) -> None:
    """Without the environment variable, the hook stays silent."""
    assert pg.main('{"tool_name": "Bash"}', {}) == ""


def test_other_tools_and_commands_pass(tmp_path: Path, profiles_list: Path) -> None:
    """Non-Bash tools and commands without git or gh pass."""
    assert run("git push", tmp_path, profiles_list, tool="Read") is None
    assert run("ls -la", tmp_path, profiles_list) is None


def test_invalid_input_asks(profiles_list: Path) -> None:
    """Unreadable hook input fails closed."""
    out = pg.main("not json", {pg.CONFIG_ENV: str(profiles_list)})
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert "internal error" in out


def test_missing_cwd_uses_process_cwd(
    make_repo: Callable[..., Path], profiles_list: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Input without cwd falls back to the hook's working directory."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
    monkeypatch.chdir(repo)
    payload = {"tool_name": "Bash", "tool_input": {"command": "git push"}}
    out = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(profiles_list)})
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


# git push


@pytest.mark.parametrize(
    ("url", "verdict"),
    [
        ("git@github.com:upstream-org/tool.git", "deny"),
        ("https://github.com/Upstream-Org/Tool", "deny"),
        ("ssh://git@github.com:22/upstream-org/tool.git", "deny"),
        ("https://user@www.github.com/upstream-org/tool/", "deny"),
        ("git@gitlab.example.com:team/project.git", "deny"),
        ("git@github.com:you/tool.git", None),
        ("git@github.com:example-org/example-site.git", None),
    ],
)
def test_push_by_profile(
    make_repo: Callable[..., Path], profiles_list: Path, url: str, verdict: str | None
) -> None:
    """Contributors can't push upstream; other profiles may push."""
    repo = make_repo(origin=url)
    result = run("git push " + TARGET, repo, profiles_list)
    assert (result[0] if result else None) == verdict
    if result:
        assert "fork" in result[1]


def test_push_uses_push_url_and_default_remote(
    make_repo: Callable[..., Path], profiles_list: Path
) -> None:
    """The push URL and the configured push remote decide the target."""
    repo = make_repo(
        origin="git@github.com:you/tool.git",
        upstream="git@github.com:upstream-org/tool.git",
    )
    assert run("git push", repo, profiles_list) is None
    git(repo, "config", "remote.pushDefault", "upstream")
    assert run("git push", repo, profiles_list) == (
        "deny",
        "profile-gate: git push in upstream-org/tool (contributor): contributors push "
        "to their fork only; push the branch to your fork and open a PR from there",
    )
    git(repo, "config", "remote.origin.pushurl", "git@github.com:upstream-org/x.git")
    assert run("git push origin", repo, profiles_list) is not None


def test_push_branch_remote(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """A branch's push remote and remote are used for a bare push."""
    repo = make_repo(
        origin="git@github.com:you/tool.git",
        upstream="git@github.com:upstream-org/tool.git",
    )
    git(repo, "config", "branch.feature.remote", "upstream")
    assert run("git push", repo, profiles_list) is not None
    git(repo, "config", "branch.feature.pushRemote", "origin")
    assert run("git push", repo, profiles_list) is None


def test_push_detached_head(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """A bare push without a current branch uses origin."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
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
    git(repo, "checkout", "-q", "--detach")
    assert run("git push", repo, profiles_list) is not None


@pytest.mark.usefixtures("no_option_checks")  # it reaches the push check via -c, -o or -f
def test_push_options_and_repo(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """Options with values are skipped; --repo names the target."""
    repo = make_repo(
        origin="git@github.com:you/tool.git",
        upstream="git@github.com:upstream-org/tool.git",
    )
    assert run("git push -o ci.skip origin x", repo, profiles_list) is None
    assert run("git push --repo upstream", repo, profiles_list) is not None
    assert run("git push --repo=upstream", repo, profiles_list) is not None
    assert run("git push --receive-pack", repo, profiles_list) is None
    assert run("git push -- upstream main", repo, profiles_list) is not None


def test_push_to_url_and_path(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """URLs are checked directly; local paths pass."""
    repo = make_repo()
    url = "https://github.com/upstream-org/tool.git"
    assert run(f"git push {url} main", repo, profiles_list) is not None
    assert run("git push ../other main", repo, profiles_list) is None
    assert run("git push /srv/git/x.git main", repo, profiles_list) is None


def test_push_unknown_remote_asks(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """A remote name that doesn't resolve fails closed."""
    repo = make_repo()
    result = run("git push nowhere", repo, profiles_list)
    assert result == ("ask", "profile-gate: cannot resolve the remote 'nowhere'")


def test_push_outside_repo_asks(tmp_path: Path, profiles_list: Path) -> None:
    """A bare push outside a repository fails closed."""
    result = run("git push", tmp_path, profiles_list)
    assert result is not None
    assert "cannot tell" in result[1]


def test_git_global_options(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """-C, -c, --git-dir and other global options are honoured."""
    repo = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    other = make_repo("other", origin="git@github.com:you/tool.git")
    assert run(f"git -C {repo} push", other, profiles_list) is not None
    assert run("git -C ../up push", other, profiles_list) is not None
    assert run(f"git --git-dir={repo}/.git push", other, profiles_list) is not None
    assert run("git --no-pager -c push.default=simple push", repo, profiles_list) is not None
    url = "remote.origin.url=git@github.com:upstream-org/tool.git"
    assert run(f"git -c {url} push", other, profiles_list) is not None
    assert run("git --namespace x push", repo, profiles_list) is not None
    assert run("git --version", repo, profiles_list) is None
    assert run("git", repo, profiles_list) is None


def test_git_read_commands_pass(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """Built-in git commands other than push pass without lookups."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
    assert run("git status && git log -1 && git fetch", repo, profiles_list) is None


def test_git_aliases(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """Aliases are resolved, shell aliases included."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
    git(repo, "config", "alias.p", "push --force-with-lease")
    git(repo, "config", "alias.sp", "!git status && git push")
    git(repo, "config", "alias.st", "status -sb")
    assert run("git p", repo, profiles_list) is not None
    assert run("git sp", repo, profiles_list) is not None
    assert run("git st", repo, profiles_list) is None
    assert run("git nosuchalias", repo, profiles_list) is None


def test_git_alias_loop_asks(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """Recursive aliases stop at the depth limit and ask."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
    git(repo, "config", "alias.loop", "!git loop")
    result = run("git loop", repo, profiles_list)
    assert result is not None
    assert "nests too deeply" in result[1]


# Shell syntax


def test_shell_syntax(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """Chains, wrappers, shells, eval and redirections are looked through."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
    for command in [
        "git status; git push",
        "git status\ngit push",
        "echo x | git push 2>&1",
        "GIT_TRACE=1 env -u X sudo -u me nice -n 5 timeout 10 /usr/bin/git push",
        "command git push >/dev/null",
        "bash -lc 'git push'",
        "bash --norc -c 'git push'",
        "eval git push",
        "echo $(git push)",
        "git push \\\n  origin",
        "env -- git push",
    ]:
        assert run(command, repo, profiles_list) is not None, command
    for command in [
        "bash script.sh git push",
        "bash -c",
        "sh",
        "echo git push",
        "timeout 5",
        "echo hi > out && git status",
        "git status; X=1",
        "git status; timeout 5",
        "git status; ( )",
        "git status; sh -e",
    ]:
        assert run(command, repo, profiles_list) is None, command


def test_cd_is_followed(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """Cd changes the directory of later commands, but not out of a subshell."""
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    mine = make_repo("mine", origin="git@github.com:you/tool.git")
    assert run("cd ../up && git push", mine, profiles_list) is not None
    assert run("pushd -P ../up && git push", mine, profiles_list) is not None
    # Passing pushes after other commands name the branch (TARGET)
    assert run("(cd ../up && git status); git push " + TARGET, mine, profiles_list) is None
    assert run("cd ../mine; git push " + TARGET, up, profiles_list) is None
    assert run(") git push", mine, profiles_list) is None


@pytest.mark.parametrize(
    "command",
    [
        "false && cd ../mine; git push",
        "true || cd ../mine; git push",
        "false || pushd ../mine; git push",
        "false &&\ncd ../mine; git push",
        "false && cd ../mine && git status; git push",
        "cd ../mine | cat; git push",
        "cd ../mine & git push",
        "if false; then cd ../mine; fi; git push",
        "if cd ../mine; then :; fi; git push",
        "if false; then :; else cd ../mine; fi; git push",
        "while false; do cd ../mine; done; git push",
        "until true; do cd ../mine; done; git push",
        "for d in $L; do cd ../mine; done; git push",
        "case x in x) cd ../mine;; esac; git push",
        "false && { true; cd ../mine; }; git push",
        "false && { { cd ../mine; }; }; git push",
        "{ false && cd ../mine; }; git push",
        "cd ../mine |& cat; git push",
        "if false; then :; fi && cd ../mine; git push",
        "false && # note\ncd ../mine; git push",
        "false || #\ncd ../mine\ngit push",
        "f() { cd ../mine; }; git push",
        "f () { cd ../mine; }\ngit push",
        "f()\n{\ncd ../mine\n}\ngit push",
        "function f {\ncd ../mine\n}\ngit push",
        "function f\n{\ncd ../mine\n}\ngit push",
        "time if false; then cd ../mine; fi; git push",
        "time -p if false; then cd ../mine; fi; git push",
        "fish -c 'false; and cd ../mine; git push'",
        "fish -c 'true; or cd ../mine; git push'",
        "fish -c 'false; and begin; cd ../mine; end; git push'",
        "cd ../up; { cd ../mine; begin; } | cat; git push",
        "cd ../up; { cd ../mine; begin; } & git push",
        "cd ../up; { cd ../mine; not {; } | cat; git push",
        "cd ../up; { cd ../mine; and begin; } | cat; git push",
        "function f { cd ../mine; }; f; git push",
    ],
)
def test_conditional_cd_makes_the_directory_unknown(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """A cd that may not run (after && or ||, in a pipe or block) makes the directory unknown."""
    make_repo("mine", origin="git@github.com:you/tool.git")
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    result = run(command, up, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command


# The pushes name the branch (TARGET): after the cd, a bare push would ask
@pytest.mark.parametrize(
    "command",
    [
        "cd ../mine && git push " + TARGET,
        "cd ../mine; git push " + TARGET,
        "cd ../mine\ngit push " + TARGET,
        "{ cd ../mine; }; git push " + TARGET,
        "{ cd ../mine; } && git push " + TARGET,
        "! cd ../mine; git push " + TARGET,
        "true && (cd ../up); cd ../mine; git push " + TARGET,
        "sleep 1 & cd ../mine; git push " + TARGET,
        "if true; then :; fi; cd ../mine; git push " + TARGET,
        "cd ../mine || exit 1; git push " + TARGET,
        "# note\ncd ../mine; git push " + TARGET,
        "time cd ../mine; git push " + TARGET,
    ],
)
def test_unconditional_cd_is_followed(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """A cd that runs whenever the commands after it run still sets their directory."""
    make_repo("mine", origin="git@github.com:you/tool.git")
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    assert run(command, up, profiles_list) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "{ cd ../mine; } | cat; git push",
        "{ cd ../mine; } 2>&1 | cat; git push",
        "{ cd ../mine\n} & git push",
        "{ cd ../mine; } |& cat; git push",
        "if true; then cd ../mine; fi | cat; git push",
        "{ cd ../mine; echo $(date)#tag; } | cat; git push",
        "{ cd ../mine; echo $((1+1))#x; } | cat; git push",
        "{ cd ../mine; echo $(date)#tag; } &\ngit push",
        '{ cd ../mine; "#" ; } | cat; git push',
    ],
)
def test_cd_in_a_piped_group_stays_in_it(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """A cd in a { } group or block in a pipeline runs in a subshell and doesn't leak out."""
    make_repo("mine", origin="git@github.com:you/tool.git")
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    result = run(command, up, profiles_list)
    assert result is not None, command
    assert result[0] == "deny", command


@pytest.mark.parametrize(
    "command",
    [
        "cd ../up # ; cd ../mine\ngit push",
        "cd ../up #; cd ../mine\ngit push",
        "cd ../up; # x; cd ../mine\ngit push",
        "cd ../up; true # x && cd ../mine\ngit push",
        "cd ../up; (true) #; cd ../mine\ngit push",
        "cd ../up; ( cd ../mine # )\ngit status )\ngit push",
        "cd ../up; ( true # ( ; cd ../mine\n) ; git push",
        "cd ../up; if false; then # x; fi\ncd ../mine; fi; git push",
        "cd ../up; { true # ; }\ncd ../mine; } | cat; git push",
        "cd ../up; while false; do # x; done\ncd ../mine; done; git push",
        "cd ../up; \x00 x; cd ../mine\ngit push",
    ],
)
def test_comments_set_no_directory(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """A cd and block words in a comment never resolve a later push to their directory."""
    mine = make_repo("mine", origin="git@github.com:you/tool.git")
    make_repo("up", origin="git@github.com:upstream-org/tool.git")
    result = run(command, mine, profiles_list)
    assert result is not None, command


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m '#1'; cd ../mine; git push " + TARGET,
        'git commit -m "#1"; cd ../mine; git push ' + TARGET,
        "echo x#y a#b; cd ../mine; git push " + TARGET,
        "echo $'#' \\# \"a#b\"; cd ../mine; git push " + TARGET,
        "echo ${x#y}; cd ../mine; git push " + TARGET,
        "cd ../mine # note (see docs)\ngit push " + TARGET,
        "# x; git status\ncd ../mine; git push " + TARGET,
        "cd ../mine # ; git status\ngit push " + TARGET,
        "cd ../mine # a \x00 b\ngit push " + TARGET,
    ],
)
def test_quoted_hashes_and_closed_comments_keep_the_directory(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """Quoted or mid-word # isn't a comment; a comment ends at the end of its line."""
    make_repo("mine", origin="git@github.com:you/tool.git")
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    assert run(command, up, profiles_list) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m '#1'; git push",
        "git status # ; git push",
        "true # (\ngit push",
        "true # )\ngit push",
        "echo '#'; git push",
        "fish -c 'switch x; case y; git push; end'",
        "fish -c 'switch x; case y z; git push; end'",
        "gh pr merge 5 # --repo you/tool",
        "git push # -C ../mine",
        "cd ../mine; gh pr merge 5 ${x:- #} --repo upstream-org/tool",
        "cd ../mine; gh pr merge 5 x\\\n#y --repo upstream-org/tool",
        "cd ../mine; gh pr merge 5 --subject Fix\\ #74 --repo upstream-org/tool",
        "cd ../mine; gh pr merge 5 -b x\\;#y --repo upstream-org/tool",
        "cd ../mine; gh pr merge 5 -b x\\|#y --repo upstream-org/tool",
        "true \\\n# see <<EOF\ngit push --force origin main\nEOF",
        "\\\n# see <<EOF\ngit push\nEOF",
    ],
)
def test_comments_hide_no_gated_command(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """Gated commands after a quoted # or in a comment are still checked."""
    make_repo("mine", origin="git@github.com:you/tool.git")
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    assert run(command, up, profiles_list) is not None, command


@pytest.mark.parametrize(
    "command",
    [
        "( case x in x) :;; esac; cd ../mine ); git push",
        "( case x in (x) :;; esac; cd ../mine ); git push",
        "( case x in x|y) :;; *) :;; esac; cd ../mine ); git push",
        "( case x in x) :;& y) :;;& esac; cd ../mine ); git push",
        "( case x in x) : ; esac; cd ../mine ); git push",
        "( case x in\nx)\n:;;\nesac\ncd ../mine\n); git push",
        "( case a in a) case b in b) :;; esac;; esac; cd ../mine ); git push",
        "( case x in x) (cd ../up);; esac; cd ../mine ); git push",
        "( if true; then case x in x) :;; esac; fi; cd ../mine ); git push",
        "( do_it; case x in x) :;; esac; cd ../mine ); git push",
        "( case x\nin x) :;; esac; cd ../mine ); git push",
        "( case x\n\nin\nx) :;; esac; cd ../mine ); git push",
        '{ "case" x in; }; ( cd ../mine ); git push',
        "{ \\case x in; }; ( cd ../mine ); git push",
        '{ "case" x in x; }; ( cd ../mine ); git push',
    ],
)
def test_case_patterns_keep_the_subshell(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """A case pattern's ) doesn't close a subshell, so a cd in it doesn't leak out."""
    make_repo("mine", origin="git@github.com:you/tool.git")
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    result = run(command, up, profiles_list)
    assert result is not None, command
    assert result[0] == "deny", command


def test_cd_unknown_asks(
    make_repo: Callable[..., Path], profiles_list: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cd -, cd $VAR and cd without arguments leave the directory unknown or home."""
    repo = make_repo(origin="git@github.com:you/tool.git")
    for command in ["cd - && git push", "cd $X && git push", "cd -; cd sub; git push"]:
        result = run(command, repo, profiles_list)
        assert result is not None, command
        assert result[0] == "ask", command
    monkeypatch.setenv("HOME", str(repo))
    assert run("cd && git push " + TARGET, repo.parent, profiles_list) is None


def test_unparsable_command(tmp_path: Path, profiles_list: Path) -> None:
    """Unbalanced quotes ask only when the command looks gated."""
    assert run("git push 'oops", tmp_path, profiles_list) == (
        "ask",
        "profile-gate: cannot parse the command",
    )
    assert run("git log 'oops", tmp_path, profiles_list) is None


# gh pr merge


@pytest.mark.parametrize(
    ("repo", "verdict", "needle"),
    [
        ("example-org/example-site", "ask", "involve alice"),
        ("example-org/example-sdk", "ask", "consensus with bob, dave"),
        ("other-org/example-service", "ask", "ask carol"),
        ("other-org/example-tool", "ask", "maintainers decide; ask carol"),
        ("upstream-org/tool", "deny", "don't merge"),
        ("other-org/merge-ok", None, ""),
        ("you/tool", None, ""),
        ("github.com/you/tool", None, ""),
        ("https://github.com/upstream-org/tool", "deny", "don't merge"),
    ],
)
def test_merge_by_profile(
    tmp_path: Path, profiles_list: Path, repo: str, verdict: str | None, needle: str
) -> None:
    """Merges ask or deny by profile, naming the person to involve."""
    result = run(f"gh pr merge 5 --squash -R {repo}", tmp_path, profiles_list)
    assert (result[0] if result else None) == verdict
    if result:
        assert needle in result[1]


def test_merge_profile_fallback_names(tmp_path: Path, profiles_mapping: Path) -> None:
    """Without people in the entry, the messages name the role."""
    expected = {
        "other-org/blessed": "involve the blessed maintainer",
        "other-org/shared": "consensus with the co-owners",
        "other-org/maintained": "ask the owner",
    }
    for repo, needle in expected.items():
        result = run(f"gh pr merge --repo={repo}", tmp_path, profiles_mapping)
        assert result is not None
        assert needle in result[1]


def test_profile_level_allowed_actions(tmp_path: Path, profiles_mapping: Path) -> None:
    """allowed_actions in a profile definition applies to all its repositories."""
    assert run("gh pr merge -R other-org/dev", tmp_path, profiles_mapping) is None


def test_merge_url_and_flags(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """A PR URL names the repository; --disable-auto is no merge."""
    repo = make_repo(origin="git@github.com:you/tool.git")
    url = "https://github.com/upstream-org/tool/pull/3"
    assert run(f"gh pr merge {url} --auto -b 'x y'", repo, profiles_list) is not None
    assert run(f"gh pr merge {url} --disable-auto", repo, profiles_list) is None
    assert run("gh pr merge -Rupstream-org/tool", repo, profiles_list) is not None
    assert run("gh pr merge -- 5", repo, profiles_list) is None
    assert run("gh pr merge - 5", repo, profiles_list) is None
    assert run("gh pr merge 5 -b", repo, profiles_list) is None


def test_merge_bad_repo_value_asks(tmp_path: Path, profiles_list: Path) -> None:
    """A --repo value that names no repository fails closed."""
    result = run("gh pr merge -R justaname", tmp_path, profiles_list)
    assert result == ("ask", "profile-gate: cannot read the repository 'justaname'")


def test_merge_default_repo(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """The default repository: GH_REPO, gh-resolved, else the strictest remote."""
    repo = make_repo(
        origin="git@github.com:you/tool.git",
        upstream="git@github.com:upstream-org/tool.git",
        local="/srv/git/x.git",
    )
    assert run("gh pr merge 1", repo, profiles_list) is not None
    git(repo, "config", "remote.origin.gh-resolved", "base")
    assert run("gh pr merge 1", repo, profiles_list) is None
    assert run("GH_REPO=upstream-org/tool gh pr merge 1", repo, profiles_list) is not None
    assert run("GH_REPO=x gh pr merge 1", repo, profiles_list) is None


def test_merge_gh_repo_from_environment(
    tmp_path: Path, profiles_list: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GH_REPO in the hook's environment counts."""
    monkeypatch.setenv("GH_REPO", "upstream-org/tool")
    assert run("gh pr merge 1", tmp_path, profiles_list) is not None


def test_merge_without_remotes_asks(tmp_path: Path, profiles_list: Path) -> None:
    """Gh outside a repository with remotes fails closed."""
    result = run("gh pr merge 1", tmp_path, profiles_list)
    assert result == ("ask", "profile-gate: cannot tell which repository gh targets")


def test_other_gh_commands_pass(tmp_path: Path, profiles_list: Path) -> None:
    """Gh commands other than pr merge and api pass."""
    assert run("gh pr view 1 -R upstream-org/tool", tmp_path, profiles_list) is None
    assert run("gh", tmp_path, profiles_list) is None


# gh api


@pytest.mark.parametrize(
    "args",
    [
        "-X PUT repos/upstream-org/tool/pulls/1/merge",
        "--method=put /repos/upstream-org/tool/pulls/1/merge",
        "-XPUT https://api.github.com/repos/upstream-org/tool/pulls/1/merge",
        "repos/upstream-org/tool/merges -f base=main -f head=x",
        "repos/upstream-org/tool/git/refs -f ref=refs/heads/x -f sha=abc",
        "-X DELETE repos/upstream-org/tool/git/refs/heads/x",
        "-X PATCH repos/upstream-org/tool/git/refs/heads/x?force=1 -F sha=abc",
        "-X PUT repos/upstream-org/tool/contents/README.md --input body.json",
        "-X POST repos/upstream-org/tool/branches/main/rename -f new_name=x",
        "-X PUT repos/upstream-org/tool/pulls/1/update-branch",
    ],
)
def test_api_gated(tmp_path: Path, profiles_list: Path, args: str) -> None:
    """API calls that merge or change refs are gated."""
    result = run(f"gh api {args}", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"


@pytest.mark.parametrize(
    "args",
    [
        "repos/upstream-org/tool/pulls/1/merge",
        "repos/upstream-org/tool/git/refs",
        "-X POST repos/upstream-org/tool/issues -f title=x",
        "user",
        "--jq .x",
        "repos/upstream-org",
    ],
)
def test_api_ungated(tmp_path: Path, profiles_list: Path, args: str) -> None:
    """Reads and calls that change nothing gated pass."""
    assert run(f"gh api {args}", tmp_path, profiles_list) is None


def test_api_placeholders(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """{owner}/{repo} and :owner/:repo resolve to the default repository."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
    for endpoint in ["repos/{owner}/{repo}/merges", "repos/:owner/:repo/merges"]:
        result = run(f"gh api {endpoint} -f base=main", repo, profiles_list)
        assert result is not None
        assert result[0] == "deny"


def test_api_bad_repo_asks(tmp_path: Path, profiles_list: Path) -> None:
    """An endpoint whose owner/repo can't be normalised asks."""
    command = "gh api repos/a/.git/git/refs -f ref=refs/heads/x -f sha=a"
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert "cannot tell which repository" in result[1]


def test_graphql(tmp_path: Path, profiles_list: Path) -> None:
    """GraphQL mutations that merge or change refs ask; reads pass."""
    merge = "gh api graphql -f query='mutation { mergePullRequest(input: {}) { x } }'"
    result = run(merge, tmp_path, profiles_list)
    assert result is not None
    assert "mergePullRequest" in result[1]
    read = "gh api graphql -F owner=x -f query='{ viewer { login } }'"
    assert run(read, tmp_path, profiles_list) is None
    (tmp_path / "q.graphql").write_text("mutation { createRef(input: {}) { x } }")
    assert run("gh api graphql -F query=@q.graphql", tmp_path, profiles_list) is not None
    (tmp_path / "r.graphql").write_text("{ viewer { login } }")
    assert run("gh api graphql -F query=@r.graphql", tmp_path, profiles_list) is None
    result = run("gh api graphql -F query=@missing.graphql", tmp_path, profiles_list)
    assert result is not None
    assert "cannot read the GraphQL query" in result[1]


# Unknown repositories


def test_unknown_repo_asks_once(tmp_path: Path, profiles_list: Path) -> None:
    """An unknown repository asks once per session, then defers."""
    command = "gh pr merge -R nobody/thing"
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"
    assert "nobody/thing has no profile; record one in" in result[1]
    assert run(command, tmp_path, profiles_list) is None
    assert run(command, tmp_path, profiles_list, session="s2") is not None
    assert run(command, tmp_path, profiles_list, session="") is not None
    assert run(command, tmp_path, profiles_list, session="") is not None


def test_state_file_locations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The state file follows the state, plugin data and XDG directories."""
    assert pg.state_file() == tmp_path / "state" / "profile-gate-asked.json"
    monkeypatch.delenv(pg.STATE_ENV)
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "data"))
    assert pg.state_file().parent == tmp_path / "data"
    monkeypatch.delenv("CLAUDE_PLUGIN_DATA")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert pg.state_file().parent == tmp_path / "xdg" / "lloping-llama"
    monkeypatch.delenv("XDG_STATE_HOME")
    assert pg.state_file().parent == Path.home() / ".local" / "state" / "lloping-llama"


def test_state_file_robustness(tmp_path: Path) -> None:
    """Corrupt state is replaced; old sessions are pruned; write errors pass."""
    path = pg.state_file()
    path.parent.mkdir()
    path.write_text("[]")
    assert pg.first_ask("s", "a/b")
    path.write_text('{"s": "x"}')
    assert pg.first_ask("s", "a/b")
    path.write_text("garbage")
    assert pg.first_ask("s", "a/b")
    for i in range(pg.MAX_SESSIONS + 5):
        pg.first_ask(f"n{i}", "a/b")
    asked = json.loads(path.read_text())
    assert len(asked) == pg.MAX_SESSIONS
    assert "n0" not in asked
    path.unlink()
    path.parent.chmod(0o500)
    try:
        assert pg.first_ask("s", "a/b")
    finally:
        path.parent.chmod(0o700)


# Profiles file


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("- a\n", "is not a mapping"),
        ("profiles: []\n", "`profiles` is not a mapping"),
        ("profiles: {owner-sole: x}\n", "profile 'owner-sole' is not a mapping"),
        (
            "profiles: {owner-sole: {allowed_actions: [fly]}}\n",
            "`allowed_actions` must",
        ),
        ("repositories: {}\n", "`repositories` must be a list"),
        ("repos: []\n", "`repos` a mapping"),
        ("repositories: [x]\n", "invalid repository entry None"),
        ("repos: {a/b: x}\n", "invalid repository entry 'a/b'"),
        ("repos: {a/b: {profile: boss}}\n", "unknown profile 'boss'"),
        (
            "repos: {a/b: {profile: owner-sole, allowed_actions: merge}}\n",
            "a/b: `allowed",
        ),
        ("a: [\n", "cannot read"),
    ],
)
def test_invalid_profiles(tmp_path: Path, text: str, needle: str) -> None:
    """An invalid profiles file asks on gated actions, saying what's wrong."""
    path = tmp_path / "bad.yaml"
    path.write_text(text, encoding="utf-8")
    result = run("gh pr merge -R a/b", tmp_path, path)
    assert result is not None
    assert result[0] == "ask"
    assert needle in result[1]


def test_missing_profiles_file(tmp_path: Path) -> None:
    """A missing profiles file asks on gated actions only."""
    path = tmp_path / "missing.yaml"
    assert run("gh pr view", tmp_path, path) is None
    result = run("gh pr merge -R a/b", tmp_path, path)
    assert result is not None
    assert "cannot read" in result[1]


def test_custom_profile(tmp_path: Path) -> None:
    """Profiles defined beyond the six raise no verdict of their own."""
    path = tmp_path / "custom.yaml"
    path.write_text("profiles: {guest: {}}\nrepos: {a/b: {profile: guest}}\n")
    assert run("gh pr merge -R a/b", tmp_path, path) is None


def test_empty_profiles_file(tmp_path: Path) -> None:
    """An empty mapping makes every repository unknown."""
    path = tmp_path / "empty.yaml"
    path.write_text("version: 1\n")
    result = run("gh pr merge -R a/b", tmp_path, path)
    assert result is not None
    assert "has no profile" in result[1]


def test_mapping_lookup_order(tmp_path: Path, profiles_mapping: Path) -> None:
    """In ``repos``, an exact name wins over an earlier glob."""
    result = run("gh pr merge -R zzz/y", tmp_path, profiles_mapping)
    assert result is not None
    assert "has no profile" in result[1]
    assert run("gh pr merge -R upstream-org/api", tmp_path, profiles_mapping) is not None
    assert run("gh pr merge -R upstream-org/other", tmp_path, profiles_mapping) is None


def test_missing_pyyaml_asks(
    tmp_path: Path, profiles_list: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without PyYAML, gated actions ask with a hint."""
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 - mirrors __import__
        if name == "yaml":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    result = run("gh pr merge -R a/b", tmp_path, profiles_list)
    assert result is not None
    assert "PyYAML is missing" in result[1]


# Combined verdicts and helpers


def test_strictest_verdict_wins(tmp_path: Path, profiles_list: Path) -> None:
    """Deny beats ask; reasons of the same verdict are joined once."""
    command = (
        "gh pr merge -R example-org/example-site && gh pr merge -R upstream-org/a"
        " && gh pr merge -R upstream-org/b"
    )
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"
    assert "upstream-org/a" in result[1]
    assert "upstream-org/b" in result[1]
    assert "alice" not in result[1]


def test_git_failure_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """run_git returns None when git can't run or the directory is unknown."""
    ctx = pg.Context(tmp_path)
    assert pg.run_git(["--version"], pg.Context(None)) is None

    def broken(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401 - mirrors subprocess.run
        raise OSError("no git")

    monkeypatch.setattr(subprocess, "run", broken)
    assert pg.run_git(["--version"], ctx) is None


@pytest.mark.parametrize(
    ("url", "repo"),
    [
        ("git@github.com:a/b.git", "a/b"),
        ("https://github.com/a/b/c", None),
        ("C:\\work\\repo", None),
        ("relative/path", None),
    ],
)
def test_repo_from_url(url: str, repo: str | None) -> None:
    """Remote URLs map to owner/repo; other shapes to None."""
    assert pg.repo_from_url(url) == repo


def test_glob_match() -> None:
    """Globs don't cross a slash."""
    assert pg.glob_match("a/*", "a/b")
    assert not pg.glob_match("*", "a/b")
    assert pg.glob_match("a/b?", "a/bc")
    assert not pg.glob_match("a/b?", "a/b/")


# Regressions from the review


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m x &&\ngit push",
        "cd . ;\ngit push",
        "(cd .);git push",
        "(cd . && git status)\ngit push",
        "git status |\ngit push",
        "for r in a b; do git push; done",
        "if true; then git push; fi",
        "while true; do git push; done",
        "{ git push; }",
        "! git push",
        "echo `git push`",
        "fish -c 'true; and git push'",
        "pushd ../mine && popd && git push",
    ],
)
def test_review_bypasses_are_gated(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """Operators glued to newlines, shell keywords, backticks and popd are seen."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
    make_repo("mine", origin="git@github.com:you/mine.git")
    assert run(command, repo, profiles_list) is not None, command


def test_gh_repo_flag_before_subcommand(tmp_path: Path, profiles_list: Path) -> None:
    """-R/--repo between pr and merge still names the repository."""
    for command in [
        "gh pr --repo upstream-org/tool merge 1",
        "gh pr -R upstream-org/tool merge 1",
        "gh pr --repo=upstream-org/tool merge 1",
        "gh pr -Rupstream-org/tool merge 1",
    ]:
        result = run(command, tmp_path, profiles_list)
        assert result is not None, command
        assert result[0] == "deny", command
    assert run("gh pr --repo upstream-org/tool view 1", tmp_path, profiles_list) is None


def test_api_by_repository_id_asks(tmp_path: Path, profiles_list: Path) -> None:
    """repositories/<id> routes to gated endpoints ask."""
    command = "gh api repositories/123/git/refs -f ref=refs/heads/x -f sha=a"
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert "cannot tell which repository" in result[1]
    # Merges through gh api are denied in every profile (#123)
    result = run("gh api -X PUT repositories/123/pulls/1/merge", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"
    assert run("gh api repositories/123/issues", tmp_path, profiles_list) is None


def test_graphql_input(tmp_path: Path, profiles_list: Path) -> None:
    """GraphQL bodies from --input are checked; stdin asks."""
    (tmp_path / "m.json").write_text('{"query": "mutation { mergePullRequest }"}')
    assert run("gh api graphql --input m.json", tmp_path, profiles_list) is not None
    result = run("gh api graphql -F query=@-", tmp_path, profiles_list)
    assert result is not None
    assert "stdin" in result[1]


def test_ssh_host_alias(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """A remote on an SSH host alias gets the owner/repo profile."""
    repo = make_repo(origin="github-work:upstream-org/tool.git")
    result = run("git push", repo, profiles_list)
    assert result is not None
    assert result[0] == "deny"


def test_unknown_deny(tmp_path: Path) -> None:
    """unknown: deny denies gated actions on unknown repositories."""
    path = tmp_path / "deny.yaml"
    path.write_text("unknown: deny\n")
    result = run("gh pr merge -R a/b", tmp_path, path)
    assert result is not None
    assert result[0] == "deny"
    path.write_text("unknown: maybe\n")
    result = run("gh pr merge -R a/b", tmp_path, path)
    assert result is not None
    assert "`unknown` must be" in result[1]


@pytest.mark.parametrize(
    "command",
    [
        "gh browse -R upstream-org/tool; git push",
        "gh pr -R upstream-org/tool; git push",
        "gh -R upstream-org/tool; git push",
        "gh browse --repo=upstream-org/tool && git push",
        'out="$(git push)"',
        'echo "`git push`"',
        "cat <(git push)",
    ],
)
def test_round_two_regressions(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """Repository options without a subcommand end; quoted substitutions are seen."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
    result = run(command, repo, profiles_list)
    assert result is not None, command
    assert result[0] == "deny", command


# Force pushes


@pytest.mark.parametrize(
    "command",
    [
        "git push --force origin x",
        "git push -f origin x",
        "git push -fu origin x",
        "git push -uf origin x",
        "git push origin +x",
        "git push origin x +HEAD:refs/heads/y",
        "git push --force-with-lease origin x",
        "git push --force-with-lease=x:abc origin x",
        "git push --force-if-includes origin x",
        "git push --mirror origin",
        "git push -o ci.skip -f origin x",
        "git -C {repo} push origin x --force",
        "git -c push.default=simple push -f",
        "git fp",
        "git push --forc origin x",
        "git push --force-w origin x",
        "git push --mirr origin",
        "git push --m origin",
        "git config remote.origin.mirror true",
        "git config remote.origin.push +refs/heads/*:refs/heads/*",
        "git -c remote.origin.push=+HEAD:refs/heads/x push origin",
        "git -c remote.origin.mirror=true push origin",
    ],
)
def test_force_pushes_are_denied(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """Force pushes are denied in every profile, owner-sole included."""
    repo = make_repo(origin="git@github.com:you/tool.git")
    git(repo, "config", "alias.fp", "push --force")
    if command.startswith("git config "):
        # Force set in the stored config: a later plain push forces
        git(repo, *command.split()[1:])
        command = "git push origin"
    result = run(command.format(repo=repo), repo, profiles_list)
    assert result is not None, command
    assert result[0] == "deny", command
    assert "never force-push" in result[1], command


@pytest.mark.usefixtures("no_option_checks")  # it reaches the push check via -c, -o or -f
@pytest.mark.parametrize(
    "command",
    [
        "git push -u origin x",
        "git push --follow-tags origin x",
        "git push -o force origin x",
        "git push -oci.force origin x",
        "git push -ofoo origin x",
        "git -c remote.origin.push=HEAD:refs/heads/x push origin",
        "git -c remote.origin.mirror=false push origin x",
        "git push origin x  # (it) pushes",
        "git push --force ../other main",
        "git push -f /srv/git/x.git main",
    ],
)
def test_other_pushes_are_not_force(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """Push options that only look like force, and local targets, pass."""
    repo = make_repo(origin="git@github.com:you/tool.git")
    assert run(command, repo, profiles_list) is None, command


def test_stored_refspecs_yield_to_the_command(
    make_repo: Callable[..., Path], profiles_list: Path
) -> None:
    """Command refspecs replace a forced ``remote.<name>.push``; other remotes don't count."""
    repo = make_repo(origin="git@github.com:you/tool.git")
    git(repo, "config", "remote.origin.push", "+refs/heads/*:refs/heads/*")
    git(repo, "config", "remote.other.mirror", "true")
    git(repo, "config", "remote.origin.mirror", "false")
    assert run("git push origin x", repo, profiles_list) is None


# Here-documents and quoting


@pytest.mark.parametrize(
    "command",
    [
        "cat > /tmp/b.md <<'EOF'\nWe can't git push --force; merge isn't 'easy\nEOF\n"
        "gh pr create --draft --body-file /tmp/b.md",
        'python3 - <<"PY"\nimport subprocess\nprint("git push \'x")\nPY',
        "cat <<-EOF\n\tgit push 'x\n\tEOF\ngit status",
        "cat <<'EOF'\n$(git push)\nEOF",
        "cat <<\\EOF\n`git push`\nEOF",
        "cat <<< 'git push'",
        "sed -i 's|x|`git -C /nowhere push origin`|' f",
        "echo '$(git push)'",
    ],
)
def test_heredoc_bodies_and_single_quotes_are_data(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """Text in here-documents and single quotes is neither parsed nor run."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
    assert run(command, repo, profiles_list) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "bash <<'EOF'\ngit push\nEOF",
        "sudo sh -s <<EOF\ngit status\ngit push\nEOF",
        "cat <<EOF\n$(git push)\nEOF",
        "cat <<EOF\n`git push`\nEOF",
        "git commit -F - <<'EOF'\nmessage with a 'quote\nEOF\ngit push",
        "cat <<A <<B\nx\nA\ny\nB\ngit push",
        "echo $((1<<2)); git push",
        "x=$((y<<z))\ngit push",
        '"$(cat <<EOF\nx\nEOF\n)" ; git push',
    ],
)
def test_heredoc_commands_are_still_seen(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """Shells reading a here-document, expanding bodies and later commands count."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
    assert run(command, repo, profiles_list) is not None, command


def test_heredoc_without_delimiter_line(tmp_path: Path, profiles_list: Path) -> None:
    """A missing delimiter line leaves the command as it is (and unparsable)."""
    result = run("cat <<EOF\ngit push 'oops", tmp_path, profiles_list)
    assert result == ("ask", "profile-gate: cannot parse the command")


@pytest.mark.parametrize(
    "command",
    [
        "echo hi # <<EOF\ngit push origin main\nEOF",
        "x=$((1<<y))\ngit push origin main\ny",
        "(( x = 1<<y ))\ngit push origin main\ny",
        'cat <<E"OF"\nEOF\ngit push origin main\nE',
        "cat <<E'OF'\nEOF\ngit push origin main\nE",
        "echo $'\\'' $(git push origin main) #'",
        "cat <<EOF | bash\ngit push origin main\nEOF",
        "cat <<EOF | sh\ngh pr merge 1 --repo upstream-org/tool\nEOF",
        "<<EOF bash\ngit push origin main\nEOF",
        "source /dev/stdin <<EOF\ngit push origin main\nEOF",
        ". /dev/stdin <<EOF\ngit push origin main\nEOF",
        "xargs -I{} sh -c {} <<EOF\ngit push origin main\nEOF",
        "bash <<'EOF' 2>&1\ngit push origin main\nEOF",
        "bash <<'EOF' >/dev/null 2>&1 | tail\ngit push origin main\nEOF",
        "bash <<'EOF' && echo done\ngit push origin main\nEOF",
        "bash <<'A'; cat <<'B'\ngit push origin main\nA\nhi\nB",
        "cat <<'EOF' |\ngit push origin main\nEOF\nbash",
        "cat <<'EOF' &&\ngit push origin main\nEOF\ntrue",
        'echo $(true)#"$(git push origin main)"',
    ],
)
def test_misread_heredocs_keep_gating(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """A ``<<`` that bash doesn't read as a here-document, or a body that runs, is gated."""
    repo = make_repo(origin="git@github.com:upstream-org/tool.git")
    result = run(command, repo, profiles_list)
    assert result is not None, command
    assert result[0] in ("ask", "deny"), command


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("bash <<EOF", True),
        ("env X=1 sh -s <<EOF", True),
        ("bash 'oops <<EOF", True),
        ("cat <<EOF | bash", True),
        ("<<EOF bash", True),
        ("source /dev/stdin <<EOF", True),
        ("bash -c 'cat' <<EOF", False),
        ("cat > f <<EOF", False),
        ("gh pr create --body-file - <<EOF", False),
        ("<<EOF", False),
        ("X=1 <<EOF", False),
    ],
)
def test_body_is_code(line: str, expected: bool) -> None:
    """A body is code when a shell, ``source`` or ``eval`` in its line reads it."""
    assert pg.body_is_code(line) is expected


# Local remotes and variables


@pytest.mark.usefixtures("no_option_checks")  # it reaches the push check via -c, -o or -f
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            "S={s}; rm -rf $S; mkdir -p $S; cd $S; git init -q --bare remote.git; "
            "git init -q -b dev work; cd work; git remote add origin ../remote.git; "
            "git push -q origin dev",
            None,
        ),
        (
            "D={s}; git init -q --bare $D/remote.git; git init -q $D/work; "
            "git -C $D/work remote add -f -t dev origin $D/remote.git; "
            'git -C $D/work push origin "$(git -C $D/work rev-parse HEAD):main"',
            None,
        ),
        (
            "git init -q {s}/new; git -C {s}/new remote add origin "
            "git@github.com:upstream-org/tool.git; git -C {s}/new push origin x",
            "deny",
        ),
        ("git -C {s}/new remote set-url origin /srv/x.git; git -C {s}/new push origin x", None),
        ("git -C {s}/new remote add origin; git -C {s}/new push", "ask"),
        (
            "git -C {s}/new remote add foo /tmp/x; "
            "git -C {s}/new config remote.foo.pushurl git@github.com:you/tool.git; "
            "git -C {s}/new push -f foo main",
            "ask",
        ),
    ],
)
def test_local_remotes_made_in_the_same_command(
    tmp_path: Path, profiles_list: Path, command: str, expected: str | None
) -> None:
    """Remotes added in the same command line resolve, local ones pass."""
    result = run(command.format(s=tmp_path / "pt"), tmp_path, profiles_list)
    assert (result and result[0]) == expected


def test_set_url_of_an_existing_remote_counts(
    make_repo: Callable[..., Path], profiles_list: Path
) -> None:
    """A remote changed earlier in the command line is checked with its new URL too."""
    repo = make_repo(origin="git@github.com:you/tool.git")
    command = "git remote set-url origin git@github.com:upstream-org/tool.git; git push origin x"
    result = run(command, repo, profiles_list)
    assert result is not None
    assert result[0] == "deny"


@pytest.mark.usefixtures("no_option_checks")  # it reaches the push check via -c, -o or -f
@pytest.mark.parametrize(
    "command",
    [
        "git push origin $(printf +x)",
        'git push origin "$(printf +x)"',
        "git push origin $(echo -f) x",
        "read r; git push origin $r",
        "git push origin {+x,y}",
        "git -c url.git@github.com:upstream-org/.pushInsteadOf=x: push origin x",
    ],
)
def test_pushes_with_unknown_arguments_ask(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """Arguments the gate can't expand may force: such a push asks."""
    repo = make_repo(origin="git@github.com:you/tool.git")
    result = run(command, repo, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command


def test_reading_git_config_changes_nothing(
    make_repo: Callable[..., Path], profiles_list: Path
) -> None:
    """Reading remote settings or aliases earlier in the command doesn't make a push ask."""
    repo = make_repo(origin="git@github.com:you/tool.git")
    command = "git config --get remote.origin.url; git config --get alias.x; git push origin x:x"
    assert run(command, repo, profiles_list) is None


def test_unclosed_arithmetic_is_kept(tmp_path: Path, profiles_list: Path) -> None:
    """An arithmetic ``((`` without its end leaves the rest as it is."""
    result = run("(( x <<EOF\ngit push 'oops", tmp_path, profiles_list)
    assert result == ("ask", "profile-gate: cannot parse the command")


@pytest.mark.usefixtures("no_option_checks")  # it reaches the push check via -c, -o or -f
def test_alias_defined_in_the_same_command_asks(
    make_repo: Callable[..., Path], profiles_list: Path
) -> None:
    """An alias set earlier in the command line can't be looked up yet."""
    repo = make_repo(origin="git@github.com:you/tool.git")
    result = run("git config alias.zz 'push -f'; git zz origin main", repo, profiles_list)
    assert result is not None
    assert result[0] == "ask"


def test_variables_resolve(make_repo: Callable[..., Path], profiles_list: Path) -> None:
    """Variables assigned earlier resolve; loop, read and substitution values don't."""
    up = make_repo("up", origin="git@github.com:upstream-org/tool.git")
    local = make_repo("wt", origin="../remote.git")
    base = up.parent
    assert run(f"S={base}; git -C $S/wt push origin x", base, profiles_list) is None
    assert run(f"export S={base} T=1; git -C ${{S}}/wt push", base, profiles_list) is None
    result = run(f"S={base}; git -C $S/up push origin x", base, profiles_list)
    assert result is not None
    assert result[0] == "deny"
    result = run("r=upstream-org/tool; gh pr merge 1 --repo $r", local, profiles_list)
    assert result is not None
    assert result[0] == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "r=you/tool; for r in upstream-org/tool; do :; done; gh pr merge 1 --repo $r",
        "r=you/tool; read -r r; gh pr merge 1 --repo $r",
        "r=you/tool; unset r; gh pr merge 1 --repo $r",
        "r=$(echo you/tool); gh pr merge 1 --repo $r",
        "false && r=you/tool; gh pr merge 1 --repo $r",
        "true || r=you/tool; gh pr merge 1 --repo $r",
        "(r=you/tool); gh pr merge 1 --repo $r",
        "r=you/tool | cat; gh pr merge 1 --repo $r",
        "if false; then r=you/tool; fi; gh pr merge 1 --repo $r",
        "if false\nthen\nr=you/tool\nfi\ngh pr merge 1 --repo $r",
        "false && export r=you/tool; gh pr merge 1 --repo $r",
        "false &&\nr=you/tool; gh pr merge 1 --repo $r",
        "false ||\n\nr=you/tool; gh pr merge 1 --repo $r",
        "false && # x\nr=you/tool; gh pr merge 1 --repo $r",
    ],
)
def test_unknown_variables_ask(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """Values from loops, read, substitutions or branches that may not run are unknown."""
    local = make_repo("wt", origin="../remote.git")
    result = run(command, local, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command


def test_variables_from_the_environment(
    make_repo: Callable[..., Path], profiles_list: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Variables the command line doesn't set come from the hook's environment."""
    local = make_repo("wt", origin="../remote.git")
    monkeypatch.setenv("GATE_TEST_REPO", "upstream-org/tool")
    result = run("gh pr merge 1 --repo $GATE_TEST_REPO", local, profiles_list)
    assert result is not None
    assert result[0] == "deny"
    result = run("GATE_TEST_REPO=$(x); gh pr merge 1 --repo $GATE_TEST_REPO", local, profiles_list)
    assert result is not None
    assert result[0] == "ask"


# Tilde expansion and loops over literal lists (#62)


def test_tilde_in_git_context_options(
    make_repo: Callable[..., Path], profiles_list: Path, tmp_path: Path
) -> None:
    """``~`` in -C, --git-dir and --work-tree values expands to the home directory."""
    make_repo("home/mine", origin="git@github.com:you/tool.git")
    make_repo("home/up", origin="git@github.com:upstream-org/tool.git")
    for command in [
        "git -C ~/mine push -u origin HEAD",
        "git -C ~ -C mine push",
        "git --git-dir ~/mine/.git --work-tree ~/mine push",
    ]:
        assert run(command, tmp_path, profiles_list) is None, command
    result = run("git -C ~/up push origin x", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"
    # The shell doesn't expand ~ after = in an option, so git gets it as it is
    result = run("git --git-dir=~/mine/.git push", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"


def test_tilde_in_assignments(
    make_repo: Callable[..., Path], profiles_list: Path, tmp_path: Path
) -> None:
    """A tilde-prefixed assignment value expands, as the shell does."""
    make_repo("home/mine", origin="git@github.com:you/tool.git")
    make_repo("home/up", origin="git@github.com:upstream-org/tool.git")
    for command in [
        "d=~/mine; git -C $d push " + TARGET,
        "export d=~/mine; git -C $d push " + TARGET,
        "d=~; git -C $d/mine push " + TARGET,
        "GIT_DIR=~/mine/.git git push",
    ]:
        assert run(command, tmp_path, profiles_list) is None, command
    result = run("d=~/up; git -C $d push origin x", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "for o in you example-org; do gh pr merge 1 --repo $o/tool; done",
        "for r in you/tool example-org/x\ndo\n  gh pr merge 1 --repo $r\ndone",
        "for o in you example-org; do for r in a b; do gh pr merge 1 --repo $o/$r; done; done",
        "for d in ~/mine; do git -C $d push " + TARGET + "; done",
        "for r in you/tool; do gh pr merge 1 --repo $r; done; git status",
    ],
)
def test_loops_over_known_repos_pass(
    make_repo: Callable[..., Path], profiles_list: Path, tmp_path: Path, command: str
) -> None:
    """A loop over a literal list checks each value; owner-sole repositories pass."""
    make_repo("home/mine", origin="git@github.com:you/tool.git")
    assert run(command, tmp_path, profiles_list) is None


@pytest.mark.parametrize(
    "command",
    [
        "for r in you/tool upstream-org/tool; do gh pr merge 1 --repo $r; done",
        "for r in tool; do gh pr merge 1 --repo upstream-org/$r; done",
        "for d in mine up; do git -C ~/$d push origin x; done",
    ],
)
def test_loops_deny_if_one_value_denies(
    make_repo: Callable[..., Path], profiles_list: Path, tmp_path: Path, command: str
) -> None:
    """The strictest verdict over all loop values counts."""
    make_repo("home/mine", origin="git@github.com:you/tool.git")
    make_repo("home/up", origin="git@github.com:upstream-org/tool.git")
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "for r in you/tool unknown-org/x; do gh pr merge 1 --repo $r; done",
        "for r in tool; do gh pr merge 1 --repo example-org/example-sdk; done",
        "for r in $(cat list); do gh pr merge 1 --repo $r; done",
        "for r in `cat list`; do gh pr merge 1 --repo $r; done",
        "for r in $LIST; do gh pr merge 1 --repo $r; done",
        "for r in you/*; do gh pr merge 1 --repo $r; done",
        "for r in you/{a,b}; do gh pr merge 1 --repo $r; done",
        "for r; do gh pr merge 1 --repo $r; done",
        "for r in; do gh pr merge 1 --repo $r; done",
        "for r in you/tool; do gh pr merge 1 --repo $r",
        "for r in you/tool <(x); do gh pr merge 1 --repo $r; done",
        "for 1r in you/tool; do gh pr merge 1 --repo $1r; done",
        "select r in you/tool; do gh pr merge 1 --repo $r; done",
    ],
)
def test_loops_ask_if_a_value_stays_unknown(
    tmp_path: Path, profiles_list: Path, command: str
) -> None:
    """Unknown repositories, non-literal lists and the variable after the loop ask."""
    result = run(command, tmp_path, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command


def test_loops_with_too_many_values_ask(tmp_path: Path, profiles_list: Path) -> None:
    """A loop that would unroll into too many commands isn't unrolled, so it asks."""
    values = " ".join(f"you/r{i}" for i in range(pg.MAX_LOOP_COMMANDS))
    result = run(f"for r in {values}; do gh pr merge 1 --repo $r; done", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"


def test_glab_loops(tmp_path: Path, profiles_list: Path) -> None:
    """Loops resolve glab's --repo/-R values too (an unexpanded value would ask)."""
    command = "for p in project; do glab mr merge 1 -R gitlab.example.com/team/$p; done"
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "for r in you/tool; do if true; then :; fi; gh pr merge 1 --repo $r; done",
        "for r in you/tool; do while read -r x; do :; done; gh pr merge 1 --repo $r; done",
    ],
)
def test_loops_with_nested_blocks(tmp_path: Path, profiles_list: Path, command: str) -> None:
    """An if or while block in a loop body doesn't end the loop early."""
    assert run(command, tmp_path, profiles_list) is None


def test_assignment_after_a_block_in_a_loop_is_unsure(
    make_repo: Callable[..., Path], profiles_list: Path
) -> None:
    """An assignment in a loop body after a nested block may not run, so it is unknown."""
    local = make_repo("wt", origin="../remote.git")
    command = "for x in $L; do if a; then :; fi; r=you/tool; done; gh pr merge 1 --repo $r"
    result = run(command, local, profiles_list)
    assert result is not None
    assert result[0] == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "for d in ~/up ~/mine; do cd $d; [ -f READY ] && break; done; git push origin x",
        "for d in ~/mine; do cd $d; done | cat; git push origin x",
        "for d in ~/mine; do cd $d; done & git push origin x",
        "cd ~/up; for d in ~/mine; do false || continue; cd $d; done; git push origin x",
        "for d in mine; do cd $d && git push origin x; cd ..; done",
        "for d in mine; do cd ~/$d && git push origin x; done",
    ],
)
def test_directory_changes_in_loops_are_unsure(
    make_repo: Callable[..., Path], profiles_list: Path, tmp_path: Path, command: str
) -> None:
    """A cd in a loop body may be skipped or stay in a subshell, so the directory is unknown."""
    make_repo("home/mine", origin="git@github.com:you/tool.git")
    up = make_repo("home/up", origin="git@github.com:upstream-org/tool.git")
    result = run(command, up.parent, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command


def test_loop_budget_covers_the_whole_command(tmp_path: Path, profiles_list: Path) -> None:
    """Loops that each stay under the cap but together exceed it ask."""
    values = " ".join(f"you/r{i}" for i in range(pg.MAX_LOOP_COMMANDS // 3))
    loop = f"for r in {values}; do gh pr merge 1 --repo $r; done"
    assert run(loop, tmp_path, profiles_list) is None
    assert run(f"{loop}; {loop}", tmp_path, profiles_list) == (
        "ask",
        "profile-gate: the command's loops unroll into too many commands to check",
    )


@pytest.mark.parametrize(
    "body",
    [
        "builtin cd $d",
        "command cd $d",
        "X=1 cd $d",
        "if cd $d; then :; fi",
        "while cd $d; do break; done",
    ],
)
def test_wrapped_directory_changes_in_loops_are_unsure(
    make_repo: Callable[..., Path], profiles_list: Path, body: str
) -> None:
    """A cd behind a wrapper, prefix or condition in a loop body counts as a cd too."""
    make_repo("home/mine", origin="git@github.com:you/tool.git")
    up = make_repo("home/up", origin="git@github.com:upstream-org/tool.git")
    command = f"for d in ~/up ~/mine; do {body}; [ -f R ] && break; done; git push origin x"
    result = run(command, up.parent, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command


@pytest.mark.parametrize(
    "command",
    [
        "if test -f X; then and done; r=you/tool; fi; gh pr merge 1 --repo $r",
        "while test -f X; do not esac; r=you/tool; done; gh pr merge 1 --repo $r",
        "if test -f X; then or fi; r=you/tool; fi; gh pr merge 1 --repo $r",
    ],
)
def test_fish_keywords_close_no_block(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """In bash, and/or/not are commands, so a closer after them is an argument."""
    local = make_repo("wt", origin="../remote.git")
    result = run(command, local, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command


@pytest.mark.parametrize(
    "command",
    [
        'git -C "~/mine" push origin x',
        'd="~/mine"; git -C $d push origin x',
        "git -C ~/mine push origin x",
    ],
)
def test_tilde_stays_literal_where_a_tilde_entry_exists(
    make_repo: Callable[..., Path], profiles_list: Path, command: str
) -> None:
    """Where ``./~`` exists, a quoted ``~`` may name it, so the gate keeps the word literal."""
    make_repo("home/mine", origin="git@github.com:you/tool.git")
    up = make_repo("home/up", origin="git@github.com:upstream-org/tool.git")
    (up / "~").mkdir()
    make_repo("home/up/~/mine", origin="git@github.com:upstream-org/tool.git")
    result = run(command, up, profiles_list)
    assert result is not None, command
    assert result[0] == "deny", command


def test_tilde_after_another_c_option_stays_literal(
    make_repo: Callable[..., Path], profiles_list: Path, tmp_path: Path
) -> None:
    """After an earlier -C, a literal ``~`` would be relative to it, so it isn't expanded."""
    make_repo("home/mine", origin="git@github.com:you/tool.git")
    result = run("git -C home -C ~/mine push", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"


C = pgc.COMMENT


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("case x in x) :;; esac", [["case", "x", "in", "x"], ";", [":"], ";;", ["esac"]]),
        (
            "case x in (x|y) :;; esac",
            [["case", "x", "in", "x"], "|", ["y"], ";", [":"], ";;", ["esac"]],
        ),
        # Not a case of bash: the parentheses stay a subshell
        ('"case" x in; ( : )', [["case", "x", "in"], ";", [], ["("], "(", [":"], [")"], ")", []]),
        # An unbalanced parenthesis in a comment is kept, balanced ones are dropped
        ("true # (", [["true"], C + ";", [C, "#"], [C, "("], C + "(", [C]]),
        ("true # ( )", [["true"], C + ";", [C, "#"], [C], C + "(", [C], [C], C + ")", [C]]),
    ],
)
def test_command_items(command: str, expected: list[list[str] | str]) -> None:
    """Case patterns lose their parentheses; a comment starts commands of its own."""
    text = pg.split_heredocs(command)[0]
    assert pg.command_items(pg.tokenize(text)) == expected
