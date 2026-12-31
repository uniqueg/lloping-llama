"""Tests of commands whose program or subcommand the profile gate can't tell (#195).

One rule: if a value that the gate doesn't know decides what a ``git``, ``gh``
or ``glab`` command does, it asks. The question only adds to the other
verdicts, and everyday commands with variables elsewhere pass.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

import pytest

import profile_gate as pg
import profile_gate_verbs as pgv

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
def verdict(make_repo: Callable[..., Path], tmp_path: Path) -> Callable[[str], str | None]:
    """Judge commands in a clone with a fork as origin and an upstream remote.

    Args:
        make_repo: The repository factory.
        tmp_path: The test's directory.

    Returns:
        A function from a command to ``deny``, ``ask`` or None.
    """
    config = tmp_path / "profiles.yaml"
    config.write_text(PROFILES, encoding="utf-8")
    repo = make_repo(origin="git@github.com:you/tool.git", up="git@github.com:upstream-org/x.git")

    def judge(command: str) -> str | None:
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(repo),
            "session_id": "s",
        }
        answer = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(config)})
        return json.loads(answer)["hookSpecificOutput"]["permissionDecision"] if answer else None

    return judge


@pytest.mark.parametrize(
    "command",
    [
        # Values set under a condition, in a loop or by a trap
        "V=push && git $V up main",
        "x || V=push; git $V up main",
        "if x; then V=push; fi; git -C . $V up main",
        "case $x in a) V=push;; esac; git $V up main",
        "for i in $L; do git $V up main; V=push; done",
        'for i in $L; do V=push; x="$(git $V up main)"; done',
        "V=merge && gh pr $V 5 -R upstream-org/x",
        "V=api && gh $V -X DELETE repos/you/r",
        "V=merge && glab mr $V 5",
        "V=create && glab release $V v1",
        'A=pu && export V="${A}sh"; git $V up main',
        "V='-C . push' && git $V up main",
        # Values the gate doesn't follow
        "git ${V:-push} up main",
        "V=pushx; git ${V%x} up main",
        "V=pu; V+=sh; git $V up main",
        "W=V; V=push; git ${!W} up main",
        "read V <<< push; git $V up main",
        "printf -v V push; git $V up main",
        "V=$(echo push); git $V up main",
        "git $(echo push) up main",
        'git "$(echo push)" up main',
        "git `echo push` up main",
        "V=push; sh -c 'git $1 up main' _ $V",
        "V=push; bash <<EOF\ngit $V up main\nEOF",
        'f() { git "$@"; }; f push up main',
        'x="$(gh pr $V 5 -R upstream-org/x)"',
        'gh api graphql -f query="$A$B"',
        # A substitution is first checked before the line's values are known
        'V=view; x="$(gh pr $V 5 -R upstream-org/x)"',
        'MYV=1; x="$(gh pr $V 5 -R upstream-org/x)"; V=view',
        'printf -v V push; x="$(git $V up main)"; for V in log; do :; done',
        "V=merge; cat <<EOF\n$(gh pr $V 5 -R upstream-org/x)\nEOF",
        'x="$(git $V up main)"; V=log',
        "V=$(cat f); cat <<EOF\n$(git $V up main)\nEOF",
        'for c in log status; do git $c; done; while read -r c; do x="$(git $c up)"; done',
        # The program
        "V='gh pr' && ${V} merge 5 -R upstream-org/x",
        "V='git push' && $V up main",
        "V='gh pr merge' && export W=1; $V 5 -R upstream-org/x",
        "export V='gh pr' && $V $W 5 -R upstream-org/x",
        "V=git && $V push up main",
        "V=git && $V $W up main",
        '"$(which git)" push up main',
        "CMD=$(which git); $CMD push up main",
        # Programs that may run the command they get
        "flock l git push up main",
        "setsid -w git push up main",
        "nice setsid git $V up main",
        "watch git push up main",
        r"find . -exec git push up main \;",
        "ssh h git push up main",
        "W=flock && $W l gh pr merge 5 -R upstream-org/x",
        "V=sudo && $V git push up main",
        # A wrapper in a variable isn't taken off, even if the value is known
        "V=sudo; $V git push up main",
        "V='command git'; $V push up main",
        "V='timeout 60'; $V gh api -X DELETE repos/you/r",
        "setsid " + "git " * 100 + "log",
    ],
)
def test_unknown_commands_ask(verdict: Callable[[str], str | None], command: str) -> None:
    """A command that a value the gate can't tell may make a gated one asks."""
    assert verdict(command) == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "V='sh -c'; $V -c 'git push up main'",
        # Shells with options that read their script from a here-document
        "bash -euo pipefail -c \"$(cat)\" <<'EOF'\ngit push up main\nEOF",
        "bash -o pipefail -c 'bash' <<'EOF'\ngit push up main\nEOF",
        "bash -o pipefail -c 'bash -s' <<'EOF'\ngit push up main\nEOF",
        "bash -o pipefail -c 'source /dev/stdin' <<'EOF'\ngit push up main\nEOF",
        "zsh -opipefail -c 'git push up main'",
        "A=pu; V=${A}sh; git $V up main",
    ],
)
def test_known_values_are_read(verdict: Callable[[str], str | None], command: str) -> None:
    """A value that the line surely sets is read, a shell in it too."""
    assert verdict(command) == "deny"


LOOP = " ".join(f"d{i}" for i in range(20))


@pytest.mark.parametrize(
    "command",
    [
        f'for d in {LOOP}; do git -C $d status; git -C "$d" log -1; done',
        f'for d in {LOOP}; do x="$(git -C $d rev-parse HEAD)"; gh pr list -R up/$d; done',
        "for n in $(seq 20); do gh pr view $n -R upstream-org/x --json state; done",
        "for c in status log diff; do git $c; done",
        'gh api search/code -X GET -f query="$A$B"',
        "rsync -a $W/bin/git $D; tar cf x.tar stubs/gh $F",
        "V=status; git $V",
        'if x; then V=log; echo "$(git -C "$V" status)"; fi',
        "$RUN something; git status",
        "$RUN git status",
        'G="git -C $d"; $G status',
        'G="git -C $(pwd)"; $G log -1',
        "PY=python3; [ -x v ] && PY=v/bin/python; $PY -m pytest; git status",
        'B="$(git rev-parse --show-toplevel)/bin"; $B/tool push',
        "cp $W/bin/gh $W/bin/glab",
        "cp $W/bin/gh $D; ln -s /usr/bin/git $T; chmod +x stubs/git $F",
        "bash -euo pipefail -c 'git status'",
        "echo git push up main; grep -rn git push docs; which git gh",
        "git status  # then setsid git push up main",
        "git ${V} --help",
        "gh issue $V 5; glab ci $V",
        "G=git; '$G' push up main",
        "git; gh; glab mr",
    ],
)
def test_harmless_commands_pass(verdict: Callable[[str], str | None], command: str) -> None:
    """Values elsewhere, and commands that can't be gated ones, raise no question."""
    assert verdict(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "N=fork && git remote add $N git@github.com:upstream-org/y.git; {}",
        "V=log && git $V; {}",
        "{}; V=log && git $V",
        'x="$(git $V)"; {}',
        "$X merge; {}",
        "flock l git push; {}",
        "for i in $L; do git $V; done; {}",
    ],
)
@pytest.mark.parametrize(
    "denied",
    [
        "git push up main",
        "git push --force origin feat",
        "gh api -X DELETE repos/you/r",
        "gh api graphql -f query=\"$A$B\" -f query='mutation{deleteRef(input:{})}'",
    ],
)
def test_doubts_hide_no_denial(
    verdict: Callable[[str], str | None], command: str, denied: str
) -> None:
    """A denied command stays denied next to one the gate can't tell."""
    assert verdict(denied) == "deny"
    assert verdict(command.format(denied)) == "deny"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ('gh api -X PUT "repos/you/r/pulls/$p" -f merge_method=squash', "ask"),
        ('gh api -X PUT "repos/you/r/pulls/$1"', "ask"),
        ('gh api -X PUT "repos/$R/pulls/$p"', "ask"),
        ('gh api -X PUT "repos/you/r/branches/$b"', "ask"),
        ('gh api -X POST "repos/you/r/branches/$b"', "ask"),
        ('gh api -X PATCH "repos/you/r/pulls/$p" -f title=x', None),
        ('gh api "repos/you/r/pulls/$p"', None),
        ('gh api "repos/you/r/branches/$b"', None),
        ('gh api -X PUT "repos/you/r/issues/$n/labels" -f "labels[]=x"', None),
    ],
)
def test_writes_without_a_route_of_their_own(
    verdict: Callable[[str], str | None], command: str, expected: str | None
) -> None:
    """A write that GitHub has no route for asks: its variable holds the rest of one."""
    assert verdict(command) == expected


def test_long_lines_are_checked_in_time(verdict: Callable[[str], str | None]) -> None:
    """Many tools and values in a line don't make the check slow."""
    line = "setsid " + "git " * 3000 + "; " + "V='git log' && $V; " * 300
    started = time.monotonic()
    assert verdict(line) == "ask"
    assert time.monotonic() - started < 10


def test_long_scripts_with_substitutions(verdict: Callable[[str], str | None]) -> None:
    """A long script of substitutions is checked in time and hides no denial."""
    lines = [f'V{i}=a{i}; x{i}="$(git -C $V{i} status)"' for i in range(300)]
    started = time.monotonic()
    assert verdict("\n".join([*lines, "git push --force origin feat"])) == "deny"
    assert time.monotonic() - started < 10


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("V='timeout 60'; $V git push origin \"$B\"; git push up main", "deny"),
        ("V=sudo; $V git push up $X; gh api -X DELETE repos/you/r", "deny"),
        ("V=env; $V B=feat; git push origin $B", "ask"),
    ],
)
def test_wrappers_in_variables_hide_no_verdict(
    verdict: Callable[[str], str | None], command: str, expected: str
) -> None:
    """A wrapper from a variable neither hides a denial nor makes a value known."""
    assert verdict(command) == expected


def test_gated_groups_match_the_gate() -> None:
    """The glab commands that count as pushes are in the groups."""
    groups = pgv.GATED_GROUPS["glab"]
    assert all(command in groups[group] for group, command in pg.GLAB_PUSH_COMMANDS)
