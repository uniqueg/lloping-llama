"""Tests of unusual forms of gated commands, judged like their usual form (#160).

Directories set by wrappers (``env -C``, ``sudo -D``), gh's and glab's
built-in aliases, and substitutions other than ``$(...)``.
"""

from __future__ import annotations

import json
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
  - match: upstream-org/*
    profile: contributor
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
def feat(make_repo: Callable[..., Path]) -> Path:
    """Create two clones side by side: ``feat`` on a feature branch, ``main`` on main.

    Args:
        make_repo: The repository factory.

    Returns:
        The path of ``feat``.
    """
    origin = "git@github.com:you/tool.git"
    path = make_repo("feat", origin=origin)
    git(path, "symbolic-ref", "HEAD", "refs/heads/feat")
    git(make_repo("main", origin=origin), "symbolic-ref", "HEAD", "refs/heads/main")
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


# 1. Wrappers that change the directory

PUSH = "git push origin HEAD"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param(f"env -C ../main {PUSH}", "deny", id="env-word"),
        pytest.param(f"env -C../main {PUSH}", "deny", id="env-attached"),
        pytest.param(f"env -vC ../main {PUSH}", "deny", id="env-cluster"),
        pytest.param(f"env --chdir=../main {PUSH}", "deny", id="env-long"),
        pytest.param(f"env --chdir ../main {PUSH}", "deny", id="env-long-word"),
        pytest.param(f"env FOO=1 -C ../main {PUSH}", None, id="env-after-assignment"),
        pytest.param(f"sudo -D ../main {PUSH}", "deny", id="sudo-word"),
        pytest.param(f"sudo -nD ../main {PUSH}", "deny", id="sudo-cluster"),
        pytest.param(f"sudo -u x --chdir=../main {PUSH}", "deny", id="sudo-long"),
        pytest.param(f"sudo --chdir ../main {PUSH}", "deny", id="sudo-long-word"),
        pytest.param(f"timeout 5 env -C ../main {PUSH}", "deny", id="nested"),
        pytest.param(f"env -C .. env -C main {PUSH}", "deny", id="chained"),
        pytest.param(f"env -C ../feat -C ../main {PUSH}", "deny", id="last-counts"),
        pytest.param(f"D=../main; env -C $D {PUSH}", "deny", id="variable"),
        pytest.param(f"env -C ../main bash -c '{PUSH}'", "deny", id="shell-string"),
        pytest.param(f"(env -C ../main {PUSH}) | tail -1", "deny", id="subshell"),
        # The option's value belongs to another option, or is none
        pytest.param(f"env -u C {PUSH}", None, id="env-u"),
        pytest.param(f"sudo -u D {PUSH}", None, id="sudo-u"),
        pytest.param(f"sudo -uD {PUSH}", None, id="sudo-u-attached"),
        pytest.param(f"env -C . {PUSH}", None, id="same-directory"),
        # Only the wrapped command moves
        pytest.param(f"env -C ../main git status; {PUSH}", None, id="later-command"),
        pytest.param(f"env -C ../main echo $({PUSH})", None, id="substitution"),
        # As git -C with an unknown directory
        pytest.param(f"git -C $UNKNOWN_DIR {PUSH[4:]}", "ask", id="git-unknown"),
        pytest.param(f"env -C $UNKNOWN_DIR {PUSH}", "ask", id="env-unknown"),
        pytest.param(f"env -C ../m* {PUSH}", "ask", id="env-glob"),
        pytest.param(f"env -C ../missing {PUSH}", "ask", id="env-missing"),
        pytest.param(f"env -C {PUSH}", None, id="env-takes-git-as-directory"),
        pytest.param("env -C", None, id="env-without-value"),
        # A login shell starts in the home directory, a chroot elsewhere
        pytest.param(f"sudo -i {PUSH}", "ask", id="sudo-login"),
        pytest.param(f"sudo --login {PUSH}", "ask", id="sudo-login-long"),
        pytest.param(f"sudo -R /srv {PUSH}", "ask", id="sudo-chroot"),
        pytest.param(f"sudo --chroot=/srv {PUSH}", "ask", id="sudo-chroot-long"),
        pytest.param(f"sudo -n {PUSH}", None, id="sudo-n"),
    ],
)
def test_wrapper_directories(
    feat: Path, config: Path, monkeypatch: pytest.MonkeyPatch, command: str, expected: str | None
) -> None:
    """The wrapped command is judged in the directory the wrapper starts it in."""
    monkeypatch.delenv("UNKNOWN_DIR", raising=False)
    result = run(command, feat, config)
    assert (result and result[0]) == expected, result


def test_wrapper_directory_never_loosens(feat: Path, config: Path) -> None:
    """From a clone on main, the push stays denied: the shell's directory counts too."""
    main = feat.parent / "main"
    for command in (
        PUSH,
        f"env -C ../feat {PUSH}",
        # An unknown directory doesn't turn the denial into a prompt
        f"env -C $(pwd) {PUSH}",
        "env -C ../missing git push origin main",
        "env -C ../missing git push -f origin feat",
        f"env -C ../missing bash -c '{PUSH}'",
    ):
        result = run(command, main, config)
        assert result is not None, command
        assert result[0] == "deny", command


def test_endpoint_glob_under_a_wrapper(feat: Path, config: Path) -> None:
    """The shell expands a ? in its own directory, whatever the wrapper's is."""
    name = "repos/you/tool/git/refs/heads/f?x"
    (feat / name).parent.mkdir(parents=True)
    (feat / name.replace("?", "y")).touch()
    for prefix in ("", "env -C ../main "):
        result = run(f"{prefix}gh api -X PATCH {name} -f sha=a", feat, config)
        assert result is not None, prefix
        assert result[0] == "ask", prefix


def test_wrapper_directory_from_outside(feat: Path, config: Path) -> None:
    """From a directory without a repository, the wrapper's still counts."""
    result = run(f"env -C main {PUSH}", feat.parent, config)
    assert result is not None
    assert result[0] == "deny"


# 2. Built-in aliases of gh and glab


@pytest.mark.parametrize("checkout", ["gh pr co 5", "gh co 5", "glab co 5"])
def test_checkout_aliases(feat: Path, config: Path, checkout: str) -> None:
    """A push of the current branch asks after an alias of pr checkout."""
    result = run(f"{checkout} && {PUSH}", feat, config)
    assert result is not None
    assert result[0] == "ask"


def test_glab_mr_new(feat: Path, config: Path) -> None:
    """``glab mr new`` is ``glab mr create``, which pushes and may merge."""
    for name in ("create", "new"):
        command = f"glab mr {name} --auto-merge --repo https://gitlab.com/upstream-org/tool"
        result = run(command, feat, config)
        assert result is not None, name
        assert result[0] in ("ask", "deny"), name


# 3. Substitutions in backquotes and in ${ cmd; }


@pytest.mark.parametrize(
    "query",
    [
        '"$(cat q)"',
        '"`cat q`"',
        "`cat q`",
        '"${ cat q; }"',
        "${ cat q; }",
        '"${| cat q; }"',
        "${| cat q; }",
        '"{ `cat q` }"',
        '"{ ${ cat q; } }"',
        '"${\tcat q; }"',
        '"${\ncat q\n}"',
    ],
)
def test_substituted_queries_ask(feat: Path, config: Path, query: str) -> None:
    """A query from any kind of substitution isn't expanded, so it asks."""
    for tool in ("gh", "glab"):
        result = run(f"{tool} api graphql -f query={query}", feat, config)
        assert result is not None, tool
        assert result[0] == "ask", tool


@pytest.mark.parametrize(
    "query",
    [
        "'{ a(b: \"`x`\") }'",
        "'{ a(b: \"${ x; }\") }'",
        '"{ a(b: \\"\\`x\\`\\") }"',
        '"query(\\$n: Int) { a(b: \\$n) }"',
        "'query($n: Int) { a(b: $n) { c } }'",
    ],
)
def test_literal_queries_pass(feat: Path, config: Path, query: str) -> None:
    """Quoted or escaped backquotes and dollars are text."""
    assert run(f"gh api graphql -f query={query}", feat, config) is None


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        # Commands in the substitution are checked
        pytest.param("echo ${ git push origin main; }", "deny", id="unquoted"),
        pytest.param('echo "${ git push origin main; }"', "deny", id="quoted"),
        pytest.param('echo "${| git push origin main; }"', "deny", id="value"),
        pytest.param('echo "${ git push origin ${B}main; }"', "ask", id="variable-inside"),
        pytest.param('echo "${ { git push origin main; }; }"', "deny", id="group-inside"),
        pytest.param("cat <<E\n${ git push origin main; }\nE", "deny", id="heredoc"),
        pytest.param("cat <<'E'\n${ git push origin main; }\nE", None, id="quoted-heredoc"),
        pytest.param("echo '${ git push origin main; }'", None, id="single-quotes"),
        pytest.param('echo "\\${ git push origin main; }"', None, id="escaped"),
        pytest.param("echo ${ git push origin feat; }", None, id="feature-branch"),
        # It runs in the line's own shell
        pytest.param(f"echo ${{ cd ../main; }}; {PUSH}", "ask", id="cd"),
        pytest.param(f"echo ${{ git switch main; }}; {PUSH}", "ask", id="switch"),
        pytest.param("X=feat; echo ${ X=main; }; git push origin $X", "ask", id="assigned-over"),
        pytest.param("echo ${ X=main; }; git push origin $X", "ask", id="assigned-inside"),
        # Words it cuts
        pytest.param("X=feat; X=${ echo main; }; git push origin $X", "ask", id="assignment"),
        pytest.param("git push origin ${ echo main; }", "ask", id="refspec"),
        pytest.param("gh api repos/you/tool/pulls/${ cat n; }/merge -X PUT", "ask", id="endpoint"),
        pytest.param("echo ${X:-a}; git push origin feat", None, id="parameter"),
        pytest.param('echo "${X} {a}" {b,c} ${ date; } }; git push origin feat', None, id="braces"),
    ],
)
def test_brace_substitutions(feat: Path, config: Path, command: str, expected: str | None) -> None:
    """Bash 5.3's ``${ cmd; }`` and ``${| cmd; }`` are read as substitutions."""
    result = run(command, feat, config)
    assert (result and result[0]) == expected, result
