"""Unit tests of how the profile gate reads shell quoting, comments and assignments.

The gate reads a command line the way bash and zsh (the shell of Claude Code's
Bash tool) do where both agree: quotes and backslashes that the shell joins
into a word, line continuations, ANSI-C strings (``$'...'``) whose escapes
both shells decode alike, comments that end at their line, and the assignment
forms that make a variable unknown. End-to-end checks of pushes that use these
forms are in ``test_profile_gate_branches.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import profile_gate as pg
import profile_gate_common as pgc


@pytest.mark.parametrize(
    ("command", "tokens"),
    [
        pytest.param("$'a b'", ["a b"], id="plain"),
        pytest.param("$'a\\nb\\tc'", ["a\nb\tc"], id="letters"),
        pytest.param("$'it\\'s'", ["it's"], id="quote"),
        pytest.param("$'\\\\ \\\" \\?'", ['\\ " ?'], id="backslash-quotes"),
        pytest.param("$'\\x41\\x4a2\\x7\\101\\0147'", ["AJ2\aA\f7"], id="codes"),
        pytest.param("$'\\e\\E\\a\\b\\f\\r\\v'", ["\x1b\x1b\x07\b\f\r\v"], id="controls"),
        pytest.param("x$'y'z", ["xyz"], id="in-a-word"),
        pytest.param('$"a b"', ["a b"], id="locale"),
        pytest.param("\"$'a'\" '$\"b\"'", ["$'a'", '$"b"'], id="in-quotes"),
        pytest.param("\\$'a b'", ["$a b"], id="escaped-dollar"),
        pytest.param("a\\\nb", ["ab"], id="line-continuation"),
        pytest.param('"a\\\nb"', ["ab"], id="line-continuation-double-quotes"),
        pytest.param("'a\\\nb'", ["a\\\nb"], id="no-continuation-in-single-quotes"),
    ],
)
def test_tokenize_decodes_ansi_c_quotes(command: str, tokens: list[str]) -> None:
    """``$'...'`` is one quoted word with its escapes decoded, as in bash and zsh."""
    assert pg.tokenize(command) == tokens


@pytest.mark.parametrize(
    "escape",
    [
        pytest.param("\\main", id="unknown-letter"),
        pytest.param("\\xzz", id="hex-without-digits"),
        pytest.param("\\x{6d}", id="hex-braces"),
        pytest.param("\\0", id="nul"),
        pytest.param("a\\x00b", id="hex-nul"),
        pytest.param("\\400", id="octal-over-a-byte"),
        pytest.param("\\8", id="not-octal"),
        pytest.param("\\cA", id="control"),
        pytest.param("\\u0067", id="unicode"),
        pytest.param("\\U00000067", id="unicode-long"),
        pytest.param("\\N{LATIN SMALL LETTER G}", id="named"),
        pytest.param("a\\\nb", id="continuation"),
    ],
)
def test_escapes_that_bash_and_zsh_read_differently_cant_be_read(escape: str) -> None:
    """An escape that bash and zsh decode differently (or not at all) makes the word unreadable."""
    with pytest.raises(ValueError, match="escape"):
        pg.tokenize(f"echo $'{escape}'")


def test_unterminated_ansi_c_quotes_cant_be_read() -> None:
    """An ``$'`` without its closing quote leaves the command unreadable."""
    with pytest.raises(ValueError, match="quotation"):
        pg.tokenize("echo $'a\\'")


@pytest.mark.parametrize(
    ("command", "joined"),
    [
        pytest.param("a\\\nb", "ab", id="plain"),
        pytest.param('"a\\\nb"', '"ab"', id="double-quotes"),
        pytest.param("'a\\\nb'", "'a\\\nb'", id="single-quotes"),
        pytest.param("$'a\\\nb'", "$'a\\\nb'", id="ansi-c"),
        pytest.param("a\\\\\nb", "a\\\\\nb", id="escaped-backslash"),
        pytest.param("x # c \\\ny", "x # c \\\ny", id="comment"),
        pytest.param("x#y \\\nz", "x#y z", id="hash-in-a-word"),
        pytest.param("${x#y} \\\nz", "${x#y} z", id="hash-in-braces"),
    ],
)
def test_join_continuations(command: str, joined: str) -> None:
    """Line continuations join outside single quotes, ANSI-C strings and comments."""
    assert pg.join_continuations(command) == joined


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param("ls -la", False, id="other"),
        pytest.param("git status", True, id="git"),
        pytest.param('g""it status', True, id="quoted"),
        pytest.param("g\\it status", True, id="backslash"),
        pytest.param("g\\\nh pr list", True, id="line-continuation"),
        pytest.param("echo $'x'", False, id="ansi-c-without-a-name"),
        pytest.param("echo $'\\q'", False, id="ansi-c-unknown-escape"),
        pytest.param("$'\\x67it' log", True, id="ansi-c-hex"),
        pytest.param("$'\\147it' log", True, id="ansi-c-octal"),
        pytest.param("$'\\x{67}it' log", True, id="ansi-c-hex-braces"),
        pytest.param("$'\\u0067it' log", True, id="ansi-c-unicode"),
        pytest.param("$'\\U00000067h' pr list", True, id="ansi-c-unicode-long"),
        pytest.param("$'\\git' log", True, id="ansi-c-unknown-letter"),
        pytest.param("legit digit", False, id="inside-words"),
        pytest.param("echo # x \\\ngit status", True, id="continuation-in-a-comment"),
    ],
)
def test_mentions(command: str, expected: bool) -> None:
    """The name filter sees names through quotes, escapes and either shell's ANSI-C reading."""
    assert pg.mentions(pg.GATED_NAMES, command) is expected


def test_mentions_ignores_unreadable_escapes_elsewhere() -> None:
    """An escape either shell can't read elsewhere in the line doesn't hide a name."""
    assert pg.mentions(pg.GATED_NAMES, "echo $'\\c' $'\\x{zz}' $'\\N{x}'; git log")


@pytest.mark.parametrize(
    "command",
    [
        "echo x # it's\ngit push origin main # '",
        'echo x # say "hi\ngit push origin main',
        "echo hi # x \\\ngit push origin main",
        "echo x # `\ngit push origin main",
    ],
)
def test_comments_end_with_their_line(command: str) -> None:
    """Quotes, backquotes and a trailing backslash in a comment don't reach the next line."""
    text, masked, _ = pg.split_heredocs(command)
    assert len(text) == len(masked)
    assert ["git", "push", "origin", "main"] in pg.simple_commands(pg.tokenize(text))


def test_comment_text_keeps_its_words() -> None:
    """A comment keeps its words (the gate checks them in case it misread the comment)."""
    text, masked, _ = pg.split_heredocs("echo x # git push 'it's' \"q\" \\\n")
    assert len(text) == len(masked)
    words = pg.simple_commands(pg.tokenize(text))
    assert words[1][:4] == [pgc.COMMENT, "#", "git", "push"]


@pytest.mark.parametrize(
    ("word", "name"),
    [
        pytest.param("git", "git", id="plain"),
        pytest.param("/usr/bin/git", "git", id="path"),
        pytest.param("git.exe", "git", id="exe"),
        pytest.param("=git", "git", id="zsh-equals"),
        pytest.param("=", "", id="equals-alone"),
    ],
)
def test_command_name(word: str, name: str) -> None:
    """Paths, ``.exe`` and zsh's ``=`` go."""
    assert pgc.command_name(word) == name


@pytest.mark.parametrize(
    ("words", "rest"),
    [
        pytest.param(["noglob", "git", "push"], ["git", "push"], id="noglob"),
        pytest.param(["nocorrect", "git"], ["git"], id="nocorrect"),
        pytest.param(["-", "git"], ["git"], id="dash"),
        pytest.param(["noglob", "-", "nocorrect", "gh"], ["gh"], id="all"),
    ],
)
def test_zsh_precommand_modifiers_are_stripped(words: list[str], rest: list[str]) -> None:
    """Zsh's precommand modifiers are wrappers without options."""
    assert pg.strip_wrappers(words, pg.Context(None)) == rest


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param("ls -la", False, id="other"),
        pytest.param("git status", True, id="name"),
        pytest.param("/usr/bin/gi[t] push", True, id="glob-and-verb"),
        pytest.param("${G:-gh} api x", True, id="parameter-and-verb"),
        pytest.param("ls *.md", False, id="glob-without-a-verb"),
        pytest.param("echo push", False, id="verb-without-a-glob"),
        pytest.param("/usr/bin/g? pr m$'\\x65'rg\\e 1", True, id="ansi-c-verb"),
    ],
)
def test_may_gate(command: str, expected: bool) -> None:
    """The quick filter lets through names, and verbs where a glob or ``${`` may hide a name."""
    assert pg.may_gate(command) is expected


@pytest.mark.parametrize(
    ("command", "inner"),
    [
        pytest.param("echo $(git push)", "git push", id="command"),
        pytest.param("cat <(git log)", "git log", id="process-input"),
        pytest.param("tee >(git log)", "git log", id="process-output"),
        pytest.param("echo `git log`", "git log", id="backquotes"),
        pytest.param("cat <(git push origin 'x y')", "git push origin 'x y'", id="quotes-kept"),
    ],
)
def test_substitution_text(command: str, inner: str) -> None:
    """A substitution's command is taken from the text with its quotes."""
    m = pg.SUBSTITUTION.search(command)
    assert m is not None
    assert pg.substitution_text(m, command) == inner


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param("$'\\x67'i\\t push", True, id="letters-after-ansi-c"),
        pytest.param("g$'\\x69'\\t push", True, id="letter-after-ansi-c"),
        pytest.param("$'\\x67'\\x69t push", False, id="no-escapes-outside"),
        pytest.param("echo $'\\q' git", True, id="unknown-escape-and-name"),
        pytest.param("echo $'abc", False, id="unterminated"),
        pytest.param("echo $'g\\x{69}t", True, id="unterminated-with-name"),
    ],
)
def test_mentions_decodes_only_ansi_c_quotes(command: str, expected: bool) -> None:
    """Escapes are decoded only inside ``$'...'``; elsewhere a backslash only quotes."""
    assert pg.mentions(pg.GATED_NAMES, command) is expected


@pytest.mark.parametrize(
    ("command", "comment"),
    [
        pytest.param("(:)#x", True, id="subshell"),
        pytest.param("((1))#x", True, id="arithmetic"),
        pytest.param("( (:) )#x", True, id="nested"),
        pytest.param("$(x)#y", False, id="command-substitution"),
        pytest.param("$((1))#y", False, id="arithmetic-substitution"),
        pytest.param("<(x)#y", False, id="process-input"),
        pytest.param(">(x)#y", False, id="process-output"),
        pytest.param("echo =(x)#y", False, id="zsh-process"),
        pytest.param("echo a(b)#y", False, id="zsh-glob-group"),
        pytest.param("$( (:) )#y", False, id="subshell-in-substitution"),
        pytest.param("${x:-(}#y", False, id="in-braces"),
        pytest.param("'(:)'#y", False, id="quoted"),
    ],
)
def test_hash_after_a_closing_parenthesis(command: str, comment: bool) -> None:
    """A ``)`` ends a word unless it closes a substitution, which is part of a word."""
    text, masked, _ = pg.split_heredocs(command + "\ngit push")
    assert len(text) == len(masked)
    assert (pgc.COMMENT in text) is comment
    assert pg.join_continuations(command + " \\\nz").endswith(" \\\nz") is comment


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("x=(a)#y", id="array"),
        pytest.param("case a in a)#y", id="case-pattern"),
        pytest.param("$(case a in a) :;; esac)#y", id="case-in-substitution"),
    ],
)
def test_hash_after_an_unknown_parenthesis_cant_be_read(command: str) -> None:
    """Where bash and zsh disagree, or the ``(`` is unknown, the line can't be read."""
    line = command + " <<EOF\nx\nEOF"
    assert pg.split_heredocs(line) == (line, line, [])
    with pytest.raises(ValueError, match="comment"):
        pg.join_continuations(command)
    with pytest.raises(ValueError, match="comment"):
        pg.tokenize(command)


@pytest.mark.parametrize(
    ("words", "hidden"),
    [
        pytest.param(["git", "push"], False, id="plain"),
        pytest.param(["{git,push}", "origin"], True, id="brace"),
        pytest.param(["{a,b}"], True, id="brace-alone"),
        pytest.param(["/usr/bin/gi[t]", "push", "x"], True, id="glob-and-verb"),
        pytest.param(["${X}", "pr", "edit", "1"], True, id="pr-edit"),
        pytest.param(["${X}", "api"], True, id="api"),
        pytest.param(["${X}", "m?rge"], True, id="verb-glob"),
        pytest.param(["${X}", "${V:-merge}"], True, id="verb-parameter"),
        pytest.param(["${X}", "{a,b}"], True, id="verb-brace"),
        pytest.param(["${X}/bin/python", "-m", "pytest", "tests/api"], False, id="path-argument"),
        pytest.param(["${X}", "scripts/merge.py", "--api"], False, id="verb-in-a-word"),
        pytest.param(["${X}", "tests/api/*.py"], False, id="glob-argument"),
        pytest.param(["*"], False, id="case-pattern"),
        pytest.param(["[", "-f", "push", "]"], False, id="test"),
    ],
)
def test_hidden_command(words: list[str], hidden: bool) -> None:
    """A brace command word, or a glob or ``${`` one with a gated verb after it, is hidden."""
    assert pg.hidden_command(words) is hidden


@pytest.mark.parametrize(
    ("word", "unknown"),
    [
        pytest.param("git", False, id="plain"),
        pytest.param("[", False, id="test"),
        pytest.param("[[", False, id="test-keyword"),
        pytest.param("gi[t]", True, id="bracket"),
        pytest.param("g?t", True, id="question-mark"),
        pytest.param("*", True, id="star"),
        pytest.param("${:-git}", True, id="parameter-expansion"),
        pytest.param("$G", False, id="plain-variable"),
    ],
)
def test_unknown_command_names(word: str, unknown: bool) -> None:
    """A glob or a ``${`` left in the command word hides which command runs."""
    assert pg.unknown_command(word) is unknown


@pytest.mark.parametrize(
    ("words", "name"),
    [
        pytest.param("GIT_DIR+=/x", "GIT_DIR", id="append"),
        pytest.param("GIT_DIR[0]=/x", "GIT_DIR", id="element"),
        pytest.param("export GIT_DIR+=/x", "GIT_DIR", id="export-append"),
    ],
)
def test_other_assignment_forms_change_gits_environment(words: str, name: str) -> None:
    """Appends and array elements of git's variables count as environment changes."""
    assert pg.changes_env(words.split())
    ctx = pg.Context(None)
    assert pg.strip_wrappers(words.split()[-1:], ctx) == []
    assert "$" in ctx.env[name]


@pytest.mark.parametrize("command", ["source x", ". x", "builtin source x"])
def test_source_changes_gits_environment(command: str) -> None:
    """A sourced file may export anything."""
    assert pg.changes_env(command.split())


def test_source_forgets_variables(tmp_path: Path) -> None:
    """After ``source``, variables count as unknown until they are assigned again."""
    shell = pg.Shell()
    pg.actions_in("A=1; B=2; . ./s.sh; B=3", tmp_path, shell=shell)
    assert pg.expand("$A $B $HOME", shell) == "$A 3 $HOME"
    assert shell.env_change


def test_source_in_a_function_body_lasts_for_the_line(tmp_path: Path) -> None:
    """A function that sources a file may run anywhere later: variables stay unknown."""
    shell = pg.Shell()
    pg.actions_in("f() { . ./s.sh; }; B=3", tmp_path, shell=shell)
    assert pg.expand("$B", shell) == "$B"
    assert shell.lost_dir


@pytest.mark.parametrize(
    ("names", "forgotten"),
    [
        pytest.param(["B"], True, id="name"),
        pytest.param(["B[0]"], True, id="element"),
        pytest.param(["B[i+1]"], True, id="expression"),
        pytest.param(["-r"], False, id="option"),
    ],
)
def test_forget(names: list[str], forgotten: bool) -> None:
    """``forget`` takes names and array elements; options are skipped."""
    shell = pg.Shell(variables={"B": "x"})
    pg.forget(names, shell)
    assert (shell.variables["B"] == "$B") is forgotten
