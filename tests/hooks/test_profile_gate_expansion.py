"""Tests of which ``$x`` the profile gate expands, as the shell's quotes decide (#145).

The shell expands ``$x`` outside quotes and in double quotes, not in single
quotes (also ``$'...'``) or after a backslash; a second shell (``bash -c``,
``eval``, ``trap``, a here-document) reads its script again and expands what
the first one kept.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

import profile_gate as pg

Result = tuple[str, str] | None

PROFILES = """\
version: 1
unknown: ask
repositories:
  - match: you/*
    profile: owner-sole
"""


@pytest.fixture
def repo(make_repo: Callable[..., Path], monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a clone on a feature branch, without the tests' variables in the environment.

    Args:
        make_repo: The repository factory.
        monkeypatch: Pytest's monkeypatch.

    Returns:
        The clone's path.
    """
    for name in ("B", "C", "G", "X", "Xin", "Y"):
        monkeypatch.delenv(name, raising=False)
    return make_repo(origin="git@github.com:you/tool.git")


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


@pytest.mark.parametrize(
    ("word", "expanded"),
    [
        pytest.param("$x", "V", id="unquoted"),
        pytest.param('"$x"', "V", id="double-quotes"),
        pytest.param("'$x'", "$x", id="single-quotes"),
        pytest.param("${x}", "V", id="braces"),
        pytest.param('"${x}"', "V", id="braces-double-quotes"),
        pytest.param("'${x}'", "${x}", id="braces-single-quotes"),
        pytest.param("\\$x", "$x", id="escaped"),
        pytest.param("\\${x}", "${x}", id="escaped-braces"),
        # shlex keeps this backslash, as the checks of words expect
        pytest.param('"\\$x"', "\\$x", id="escaped-double-quotes"),
        pytest.param("\\\\$x", "\\V", id="escaped-backslash"),
        pytest.param('"\\\\$x"', "\\V", id="escaped-backslash-double-quotes"),
        pytest.param("$'$x'", "$x", id="ansi-c"),
        pytest.param("$'\\x24x'", "$x", id="ansi-c-escape"),
        pytest.param('$"$x"', "V", id="locale"),
        pytest.param("'a'$x\"b\"", "aVb", id="adjacent"),
        pytest.param("'$x'$x\"$x\"", "$xVV", id="adjacent-mixed"),
        pytest.param('"$x"b', "Vb", id="closing-quote-ends-the-name"),
        pytest.param("$x'b'", "Vb", id="opening-quote-ends-the-name"),
        pytest.param("$x\\b", "Vb", id="backslash-ends-the-name"),
        pytest.param("$x$'b'", "Vb", id="ansi-c-ends-the-name"),
        pytest.param("$x$x", "VV", id="next-variable"),
        pytest.param('"$"x', "$x", id="dollar-before-a-closing-quote"),
        pytest.param("$\\x", "$x", id="dollar-before-a-backslash"),
        pytest.param("\"'$x'\"", "'V'", id="single-in-double-quotes"),
        pytest.param("'\"$x\"'", '"$x"', id="double-in-single-quotes"),
        pytest.param("$unknown'b'", "$unknownb", id="unknown"),
        pytest.param("a\x01b", "ab", id="mark-in-the-command"),
    ],
)
def test_quotes_decide_what_expands(
    monkeypatch: pytest.MonkeyPatch, word: str, expanded: str
) -> None:
    """A word's variables expand as in the shell; no mark is left in it."""
    for name in ("xb", "unknown", "unknownb"):
        monkeypatch.delenv(name, raising=False)
    shell = pg.Shell(variables={"x": "V"})
    assert [pg.expand(t, shell) for t in pg.tokenize(word, marks=True)] == [expanded]


def test_a_quoted_substitution_expands_whatever_its_quotes() -> None:
    """In ``"$(cmd '$x')"``, shlex reads the quotes flat: known values go in, as before."""
    shell = pg.Shell(variables={"x": "V"})
    words = pg.tokenize("\"$(echo '$x' $'$x')\"'$x'", marks=True)
    assert [pg.expand(w, shell) for w in words] == ["$(echo 'V' 'V')$x"]


def test_a_quoted_substitution_is_checked_with_its_own_quotes(repo: Path, config: Path) -> None:
    """The command in ``"$(...)"`` is read on its own, with its quotes."""
    assert run("G=git; echo \"$('$G' push origin main)\"", repo, config) is None
    result = run('echo "$(G=git; eval "\\$G push origin main")"', repo, config)
    assert result is not None
    assert result[0] == "deny"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param("B=main; git push origin $B", "deny", id="unquoted"),
        pytest.param('B=main; git push origin "$B"', "deny", id="double-quotes"),
        # Pushes a branch named $B; the gate takes it for an unknown one
        pytest.param("B=main; git push origin '$B'", "ask", id="single-quotes"),
        pytest.param("B=feat; git push origin '$B'", "ask", id="single-quotes-feature"),
        pytest.param("B=main; git push origin \\$B", "ask", id="escaped"),
        pytest.param('X=ma; git push origin $X"in"', "deny", id="adjacent"),
        pytest.param('X=ma; Xin=feat; git push origin "$X"in', "deny", id="adjacent-other-name"),
        pytest.param("B=main; git push origin ''$B''", "deny", id="between-quotes"),
        pytest.param("for B in feat main; do git push origin $B; done", "deny", id="loop"),
        pytest.param("for B in feat fix; do git push origin $B; done", None, id="loop-feature"),
        pytest.param("for B in main; do git push origin '$B'; done", "ask", id="loop-quoted"),
        # The shell looks for a command named $G
        pytest.param("G=git; '$G' push origin main", None, id="quoted-command"),
        pytest.param('G=git; "$G" push origin main', "deny", id="command"),
        # A literal $ in a value stays literal
        pytest.param("Y=main; B='$Y'; git push origin $B", "ask", id="value"),
        pytest.param("Y=main; export B='$Y'; git push origin $B", "ask", id="exported-value"),
        pytest.param('Y=main; export B="$Y"; git push origin $B', "deny", id="expanded-value"),
        pytest.param("export B=main; git push origin $B", "deny", id="exported"),
    ],
)
def test_pushes(repo: Path, config: Path, command: str, expected: str | None) -> None:
    """A push is judged by the value only where the shell puts it in."""
    result = run(command, repo, config)
    assert (result and result[0]) == expected, result


@pytest.mark.parametrize(
    "script",
    [
        pytest.param("bash -c 'git push origin $B'", id="bash"),
        pytest.param('bash -c "git push origin $B"', id="bash-double-quotes"),
        pytest.param('bash -c "git push origin \\$B"', id="bash-escaped"),
        pytest.param("bash -c \"git push origin '$B'\"", id="bash-value-in-quotes"),
        pytest.param("bash -c 'git push origin '\"$B\"", id="bash-adjacent"),
        pytest.param("bash -c 'git push origin \"$B\"'", id="bash-inner-double-quotes"),
        pytest.param("X=-c; bash $X 'git push origin $B'", id="bash-option-in-a-variable"),
        pytest.param("bash -c 'bash -c \"git push origin \\$B\"'", id="bash-nested"),
        pytest.param("eval 'git push origin $B'", id="eval"),
        pytest.param("eval git push origin '$B'", id="eval-words"),
        pytest.param('eval "git push origin \\$B"', id="eval-escaped"),
        pytest.param("trap 'git push origin $B' EXIT", id="trap"),
        pytest.param('trap "git push origin \\$B" EXIT', id="trap-escaped"),
        pytest.param("C='git push origin $B'; eval \"$C\"", id="script-in-a-variable"),
        pytest.param("C='git push origin $B'; bash -c \"$C\"", id="bash-script-in-a-variable"),
        pytest.param('C="git push origin \\$B"; eval "$C"', id="escaped-script-in-a-variable"),
        # The second shell splits an unquoted value into words
        pytest.param("C=\"git push origin $B\"; eval '$C'", id="eval-splits"),
        pytest.param("C=\"git push origin $B\"; bash -c '$C'", id="bash-splits"),
        pytest.param("C=\"origin $B\"; bash -c 'git push $C'", id="bash-splits-arguments"),
        pytest.param("C=env; bash -c '$C git push origin main'", id="bash-wrapper"),
    ],
)
def test_a_second_shell_expands(
    repo: Path, config: Path, monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    """What the first shell keeps in single quotes, ``bash -c`` and the like expand."""
    monkeypatch.delenv("UNKNOWN", raising=False)
    result = run(f"export B=main; {script}", repo, config)
    assert result is not None
    assert result[0] == "deny", result


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param("export B=feat; bash -c 'git push origin $B'", None, id="feature"),
        # The script's own assignment counts, not the line's
        pytest.param("B=feat; bash -c 'B=main; git push origin $B'", "deny", id="reassigned"),
        pytest.param("B=feat; eval 'B=main; git push origin $B'", "deny", id="eval-reassigned"),
        pytest.param("B=feat; trap 'B=main; git push origin $B' EXIT", "deny", id="trap"),
        pytest.param("B=feat; trap 'git push origin $B' EXIT; B=main", "deny", id="trap-later"),
        # Quoted for the second shell as well
        pytest.param("X=1; bash -c 'echo \"$X\"; git push origin feat'", None, id="unrelated"),
    ],
)
def test_the_second_shells_variables(
    repo: Path, config: Path, command: str, expected: str | None
) -> None:
    """The second shell expands with its own assignments."""
    result = run(command, repo, config)
    assert (result and result[0]) == expected, result


@pytest.mark.parametrize(
    "body", ["git push origin $B", "git push origin '$B'", "git push origin \\$B"]
)
def test_here_documents_for_a_shell(
    repo: Path, config: Path, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    """The line's shell expands an unquoted here-document whatever quotes its body has."""
    monkeypatch.setenv("B", "main")
    result = run(f"bash <<EOF\n{body}\nEOF", repo, config)
    assert result is not None
    assert result[0] == "deny", result


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("bash <<EOF\nG=git\n\\$G push origin main\nEOF", id="command"),
        pytest.param("bash <<EOF\nV=push\ngit \\$V origin main\nEOF", id="subcommand"),
        pytest.param("bash <<EOF\nfor v in push; do git \\$v origin main; done\nEOF", id="loop"),
        pytest.param("cat <<EOF | bash\nG=git\n\\$G push origin main\nEOF", id="pipe"),
        pytest.param("bash <<EOF\nB=main\ngit push origin \\$B\nEOF", id="target"),
        pytest.param('bash <<EOF\nB=main\ngit push origin "\\$B"\nEOF', id="quoted-target"),
        pytest.param("bash <<EOF\nG=git; \\$G pu\\\nsh origin main\nEOF", id="continuation"),
        pytest.param("bash <<'EOF'\nG=git\n$G push origin main\nEOF", id="quoted-delimiter"),
        pytest.param("echo `G=git; \\$G push origin main`", id="backquotes"),
        pytest.param("G=git; echo `\\$G push origin main`", id="backquotes-outer-value"),
        pytest.param('echo "`G=git; \\$G push origin main`"', id="quoted-backquotes"),
        # In a script, every known value also goes in whatever its quotes
        pytest.param("bash <<EOF\nG=git; '$G' push origin main\nEOF", id="quoted-in-a-body"),
        pytest.param("trap 'echo `G=git; \\$G push origin main`' EXIT", id="backquotes-in-a-trap"),
    ],
)
def test_an_inner_shell_expands_an_escaped_variable(repo: Path, config: Path, command: str) -> None:
    r"""The shell turns ``\$x`` in a here-document or backquotes into ``$x`` for the inner one."""
    result = run(command, repo, config)
    assert result is not None
    assert result[0] == "deny", result


def test_eval_that_ends_in_two_places_loses_the_directory(repo: Path, config: Path) -> None:
    """Where the readings of a script end in different folders, a push after it asks."""
    result = run("C='cd /'; eval '$C'; git push origin HEAD", repo, config)
    assert result is not None
    assert result[0] == "ask"
    assert "cannot resolve the remote" in result[1]


def test_eval_that_sets_two_values_loses_the_variable(repo: Path, config: Path) -> None:
    """A variable that the readings of a script leave with different values is unknown."""
    result = run("C='B=fix'; B=feat; eval '$C'; git push origin feat:$B", repo, config)
    assert result is not None
    assert result[0] == "ask"
    assert "an argument isn't expanded" in result[1]


def test_a_script_that_one_reading_cant_tell_asks(repo: Path, config: Path) -> None:
    """Where one reading can't be told, an ask stands for it, and the directory is unknown."""
    result = run("C=\"origin fe'at\"; bash -c 'git push $C'", repo, config)
    assert result is not None
    assert result[0] == "ask", result
    shell = pg.Shell(variables={"C": "origin fe'at"})
    line = pg.scan_script("git push $C", repo, 1, shell)
    assert [type(a) is pg.Asked for a in line.actions] == [False, True]
    assert line.cwd is None


def test_a_script_keeps_the_doubts_of_both_readings(repo: Path) -> None:
    """What only the reading with the values put in does counts for later commands."""
    shell = pg.Shell(variables={"C": "git config remote.o.url x"})
    pg.scan_script("$C", repo, 1, shell)
    assert shell.remote_config


def test_an_action_in_both_readings_counts_once(repo: Path) -> None:
    """The same push in both readings of a script is one action."""
    shell = pg.Shell(variables={"X": "1"})
    line = pg.scan_script("echo $X; git push origin feat", repo, 1, shell)
    assert len(line.actions) == 1
    assert line.cwd == repo


def test_a_mid_line_trap_with_known_values_is_harmless(repo: Path, config: Path) -> None:
    """A trap whose variables are known changes nothing for the commands after it."""
    assert run("D=/x; trap 'rm \"$D\"' ERR; git push origin feat", repo, config) is None


def test_a_script_neither_reading_can_tell_asks(repo: Path, config: Path) -> None:
    """A script whose push can't be told in either reading asks."""
    result = run("X=1; bash -c 'echo $X; {git,push} origin'", repo, config)
    assert result is not None
    assert result[0] == "ask", result


def test_env_split_string_expands_quoted_variables(repo: Path, config: Path) -> None:
    """``env -S`` expands ``${B}`` itself, also in single quotes."""
    result = run("export B=main; env -S 'git push origin ${B}'", repo, config)
    assert result is not None
    assert result[0] == "deny", result


@pytest.mark.parametrize("quote", ["'", '"'])
def test_graphql_variables_named_like_shell_variables(repo: Path, config: Path, quote: str) -> None:
    """A query's ``$id`` stays what it is, next to a shell variable of that name."""
    dollar = "$" if quote == "'" else "\\$"
    query = (
        f"mutation({dollar}id: ID!) {{ resolveReviewThread(input: {{threadId: {dollar}id}}) "
        "{ clientMutationId } }"
    )
    fields = f"query={quote}{query}{quote}"
    assert run(f'id="a) {{ x"; gh api graphql -f {fields} -f id="$id"', repo, config) is None
    in_variable = f'id=x; Q={quote}{query}{quote}; gh api graphql -f query="$Q" -f id=$id'
    assert run(in_variable, repo, config) is None


@pytest.mark.parametrize(
    "export",
    [
        pytest.param('export HOME="$P"', id="double-quotes"),
        pytest.param('export HOME="${P}"', id="braces"),
        pytest.param('export HOME=$P""', id="adjacent"),
        pytest.param('HOME="$P"; export HOME', id="assigned-first"),
        pytest.param('declare -x HOME="$P"', id="declare"),
    ],
)
def test_no_mark_reaches_git(
    repo: Path, config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, export: str
) -> None:
    """Git gets an exported value as the shell sets it, so the gate sees its aliases."""
    monkeypatch.delenv("GIT_CONFIG_GLOBAL")
    home = tmp_path / "other"
    home.mkdir()
    (home / ".gitconfig").write_text("[alias]\n  pm = push origin main\n", encoding="utf-8")
    result = run(f"P={home}; {export}; git pm", repo, config)
    assert result is not None
    assert result[0] in ("ask", "deny")


def test_no_mark_reaches_git_from_a_prefix(
    repo: Path, config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git gets a quoted ``$`` in a ``VAR=value`` prefix as it is."""
    monkeypatch.delenv("GIT_CONFIG_GLOBAL")
    home = tmp_path / "a$b"
    home.mkdir()
    (home / ".gitconfig").write_text("[alias]\n  pm = push origin main\n", encoding="utf-8")
    result = run(f"HOME='{home}' git pm", repo, config)
    assert result is not None
    assert result[0] == "deny"


def test_known_values_hold_no_marks(tmp_path: Path) -> None:
    """A known value holds a mark only after a literal ``$``."""
    shell = pg.Shell()
    pg.actions_in('P=/x; A="$P"; export B="$P"/y; C=\'$P\'; git status', tmp_path, shell=shell)
    assert (shell.variables["A"], shell.variables["B"]) == ("/x", "/x/y")
    assert shell.variables["C"] == "$" + pg.LITERAL + "P"


def test_gitlab_host_in_double_quotes(repo: Path, config: Path) -> None:
    """The host of an exported ``GITLAB_HOST="$H"`` is the variable's value."""
    text = config.read_text(encoding="utf-8")
    entry = "  - match: gitlab.example.org/you/*\n    profile: owner-sole\n"
    config.write_text(text + entry, encoding="utf-8")
    command = 'H=gitlab.example.org; export GITLAB_HOST="$H"; glab mr merge 3 -R you/x'
    assert run(command, repo, config) is None
