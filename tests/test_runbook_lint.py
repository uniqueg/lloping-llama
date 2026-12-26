"""Tests of the runbook-lint command (``lib/runbook_lint.py``, run as ``bin/runbook-lint``)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import runbook_lint as rl

ROOT = Path(__file__).resolve().parent.parent


def block(*lines: str, info: str = "sh") -> str:
    """Wrap lines in a fenced block after one line of prose (so the first is line 3)."""
    return "\n".join(["Some prose.", f"```{info}", *lines, "```", "More prose.", ""])


@pytest.mark.parametrize(
    "line",
    [
        "Then restart the server and wait",
        "Don't run this on the wrong cluster",
        "Now, open the console",
        "Run `kubectl get pods` until all are ready",
        "Wait until",
        "- check that the pod runs",
        "* check that the pod runs",
        "1. check that the pod runs",
        "2) check that the pod runs",
        "then wait until the pods are ready.",
        "copy the values shown above:",
        "    If this fails, stop here",
    ],
)
def test_prose_is_found(line: str) -> None:
    """A line of prose is reported with its line number."""
    assert rl.prose_lines(block("date", line)) == [(4, line.strip())]


@pytest.mark.parametrize(
    "lines",
    [
        ["# Then restart the server.", "kubectl get pods  # don't stop here", "", "date"],
        ["set -x NAME value", "cd ..", "git add .", "Rscript analysis.R", "R CMD check ."],
        ["echo then wait until it is done.", "printf and so on it goes."],
        ["FOO=bar make all", "[[ -n $x ]] && echo yes", "- "],
        ["cat <<EOF >f", "Then restart the server", "EOF", "date"],
        ["cat <<-'EOF'", "- a list item", "\tEOF", "date"],
        ["printf '%s' 'one", "Then restart the server", "' >f"],
        ['echo "a \\" b', "Then restart the server", '"'],
        ["echo it\\'s fine", "date"],
        ["gh pr create \\", "- not a list", "date"],
        ["cat <<<word", "date"],
    ],
)
def test_commands_pass(lines: list[str]) -> None:
    """Commands, comments, here-documents, multi-line strings and continuations pass."""
    assert rl.prose_lines(block(*lines)) == []


@pytest.mark.parametrize(
    "lines",
    [
        ["cat <<EOF", "text", "EOF"],
        ["echo 'a", "b'"],
        ["echo a \\", "  b"],
        ["cat <<<word"],
        ["echo hi # don't"],
    ],
)
def test_prose_after_a_multi_line_command_is_found(lines: list[str]) -> None:
    """The scan resumes where a here-document, string or continuation ends."""
    assert [n for n, _ in rl.prose_lines(block(*lines, "Then stop here"))] == [3 + len(lines)]


@pytest.mark.parametrize("info", ["", "text", "console", "yaml"])
def test_other_blocks_are_ignored(info: str) -> None:
    """Only blocks tagged with a shell are command blocks."""
    assert rl.prose_lines(block("Then restart the server", info=info)) == []


@pytest.mark.parametrize("info", ["sh", "bash", "zsh", "fish", "shell", "Bash", 'sh title="x"'])
def test_shell_blocks_are_checked(info: str) -> None:
    """Every shell tag counts, in any case and with attributes."""
    assert len(rl.prose_lines(block("Then restart the server", info=info))) == 1


def test_fences_nest_and_indent() -> None:
    """A fence closes only with its own character and length; indented fences count."""
    outer = "````markdown\n```sh\nThen restart the server\n```\n````\n"
    assert rl.prose_lines(outer) == []
    text = "1. Step\n\n   ~~~bash\n   ```\n   Then stop here\n   ~~~\n\nThen go on\n"
    assert rl.prose_lines(text) == [(5, "Then stop here")]


def test_state_does_not_leak_between_blocks() -> None:
    """An unclosed string or here-document ends with its block."""
    text = block("echo 'open") + block("cat <<EOF") + block("Then stop here")
    assert len(rl.prose_lines(text)) == 1


def test_unclosed_block_is_checked() -> None:
    """A block without a closing fence runs to the end of the file."""
    assert rl.prose_lines("```sh\nThen stop here\n") == [(2, "Then stop here")]


def test_main_reports_and_exits(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Findings go to stdout with path and line; exit 1 with findings, 0 without."""
    bad, good = tmp_path / "bad.md", tmp_path / "good.md"
    bad.write_text(block("Then stop here"), encoding="utf-8")
    good.write_text(block("date"), encoding="utf-8")
    assert rl.main([str(good)]) == 0
    assert capsys.readouterr().out == ""
    assert rl.main([str(good), str(bad)]) == 1
    assert capsys.readouterr().out.startswith(f"{bad}:3: prose in a command block: Then stop here")


def test_main_unreadable_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A file that can't be read is exit 2, and the others are still checked."""
    bad, binary = tmp_path / "bad.md", tmp_path / "binary.md"
    bad.write_text(block("Then stop here"), encoding="utf-8")
    binary.write_bytes(b"\xff\xfe")
    assert rl.main([str(tmp_path / "missing.md"), str(binary), str(bad)]) == 2
    out, err = capsys.readouterr()
    assert "missing.md" in err
    assert "binary.md" in err
    assert "bad.md:3" in out


def test_main_needs_a_file() -> None:
    """No file is a usage error, never a silent pass."""
    with pytest.raises(SystemExit) as error:
        rl.main([])
    assert error.value.code == 2


def test_entry_point(tmp_path: Path) -> None:
    """The bin/ entry point runs the module and passes the exit status on."""
    bad = tmp_path / "bad.md"
    bad.write_text(block("Then stop here"), encoding="utf-8")
    done = subprocess.run([str(ROOT / "bin" / "runbook-lint"), str(bad)], check=False)
    assert done.returncode == 1


def test_kit_markdown_is_clean() -> None:
    """The kit's own command blocks hold no prose."""
    tracked = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "*.md"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split("\0")
    assert rl.main([str(ROOT / name) for name in tracked if name]) == 0
