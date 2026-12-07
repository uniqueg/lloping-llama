"""Tests of the PreCompact hook (``hooks/precompact_instructions.py``)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import precompact_instructions as hook

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "hooks" / "precompact_instructions.py"
HOOKS_JSON = ROOT / "hooks" / "hooks.json"


def event(trigger: str, custom: object = None) -> dict[str, Any]:
    """Build a PreCompact event.

    Args:
        trigger: ``manual`` or ``auto``.
        custom: The ``custom_instructions`` value.

    Returns:
        The hook input.
    """
    return {
        "session_id": "abc123",
        "transcript_path": "/nonexistent/transcript.jsonl",
        "cwd": "/nonexistent",
        "hook_event_name": "PreCompact",
        "trigger": trigger,
        "custom_instructions": custom,
    }


def run(payload: str, path: Path = hook.INSTRUCTIONS) -> tuple[int, str, str]:
    """Run ``main``.

    Args:
        payload: The text on stdin.
        path: The instructions file.

    Returns:
        The exit status, stdout and stderr.
    """
    stdout, stderr = io.StringIO(), io.StringIO()
    status = hook.main(io.StringIO(payload), stdout, stderr, path)
    return status, stdout.getvalue(), stderr.getvalue()


#: The headings the summary adds, one for each kind of state the instructions keep.
HEADINGS = (
    "Instructions in force",
    "Work in progress",
    "Agents",
    "Pull requests and branches",
    "Decisions and questions",
    "Next steps",
)


def test_instructions_file() -> None:
    """The shipped text names its headings and fits the cap with room to spare."""
    text = hook.INSTRUCTIONS.read_text(encoding="utf-8")
    assert text.startswith("# Summary instructions")
    assert len(text) + len(hook.CUSTOM_NOTE) + 2 < hook.LIMIT
    for heading in HEADINGS:
        assert f"**{heading}**" in text


def test_instructions_add_to_default() -> None:
    """The text adds to Claude Code's default summary instead of replacing it."""
    text = " ".join(hook.INSTRUCTIONS.read_text(encoding="utf-8").split()).lower()
    for needle in (
        "in addition to",
        "verbatim",
        "uncommitted",
        "only when a later one replaces it",
    ):
        assert needle in text


@pytest.mark.parametrize("trigger", ["manual", "auto"])
def test_prints_instructions(trigger: str) -> None:
    """Both triggers print the instructions, without the custom note.

    Args:
        trigger: The compaction trigger.
    """
    status, out, err = run(json.dumps(event(trigger)))
    assert status == 0
    assert err == ""
    assert out == hook.INSTRUCTIONS.read_text(encoding="utf-8").strip() + "\n"
    assert hook.CUSTOM_NOTE not in out


@pytest.mark.parametrize("custom", ["", "   ", 42, ["x"]])
def test_no_note_without_custom_text(custom: object) -> None:
    """Empty or non-string custom instructions add no note.

    Args:
        custom: The ``custom_instructions`` value.
    """
    _, out, _ = run(json.dumps(event("manual", custom)))
    assert hook.CUSTOM_NOTE not in out


def test_custom_instructions_add_note() -> None:
    """With ``/compact <text>``, the note says the user's text wins on conflicts."""
    _, out, _ = run(json.dumps(event("manual", "focus on the release")))
    base = hook.INSTRUCTIONS.read_text(encoding="utf-8").strip()
    assert out == f"{base}\n\n{hook.CUSTOM_NOTE}\n"
    # The user's text itself is not echoed: Claude Code passes it on its own
    assert "focus on the release" not in out


@pytest.mark.parametrize("payload", ["", "not json", "[1, 2]", "null"])
def test_bad_input_still_prints(payload: str) -> None:
    """Unreadable input still yields the standing instructions.

    Args:
        payload: The text on stdin.
    """
    status, out, _ = run(payload)
    assert status == 0
    assert out == hook.INSTRUCTIONS.read_text(encoding="utf-8").strip() + "\n"


class _BrokenStdin(io.StringIO):
    """A stdin that fails to read, like undecodable bytes."""

    def read(self, size: int | None = -1) -> str:
        """Fail.

        Args:
            size: Ignored.

        Raises:
            UnicodeDecodeError: Always.
        """
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")


def test_unreadable_stdin_still_prints() -> None:
    """Undecodable input still yields the standing instructions."""
    stdout, stderr = io.StringIO(), io.StringIO()
    status = hook.main(_BrokenStdin(), stdout, stderr)
    assert status == 0
    assert stdout.getvalue() == hook.INSTRUCTIONS.read_text(encoding="utf-8").strip() + "\n"


def test_missing_file_fails_open(tmp_path: Path) -> None:
    """A missing instructions file prints nothing and exits 0.

    Args:
        tmp_path: A temporary directory.
    """
    status, out, err = run(json.dumps(event("auto")), tmp_path / "missing.md")
    assert status == 0
    assert out == ""
    assert "precompact_instructions" in err


def test_empty_file_prints_nothing(tmp_path: Path) -> None:
    """An empty instructions file prints nothing, even with custom instructions.

    Args:
        tmp_path: A temporary directory.
    """
    path = tmp_path / "empty.md"
    path.write_text("  \n", encoding="utf-8")
    status, out, _ = run(json.dumps(event("manual", "x")), path)
    assert status == 0
    assert out == ""


def test_long_text_is_cut(tmp_path: Path) -> None:
    """Output never exceeds the cap, so Claude Code never cuts it.

    Args:
        tmp_path: A temporary directory.
    """
    path = tmp_path / "long.md"
    path.write_text("x" * (hook.LIMIT * 2), encoding="utf-8")
    _, out, _ = run(json.dumps(event("manual", "y")), path)
    assert len(out) <= hook.LIMIT


def test_output_is_not_json() -> None:
    """Stdout is plain text: a JSON object would be read as a hook decision."""
    _, out, _ = run(json.dumps(event("manual", "x")))
    assert out.startswith("# Summary instructions")
    with pytest.raises(json.JSONDecodeError):
        json.loads(out)


def test_registered_for_both_triggers() -> None:
    """``hooks.json`` runs the hook on manual and automatic compaction, never blocking.

    A missing script makes ``python3`` exit 2, which would block compaction: the command
    must turn every failure into exit 0.
    """
    config = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    entries = config["hooks"]["PreCompact"]
    assert len(entries) == 1
    assert set(entries[0]["matcher"].split("|")) == {"manual", "auto"}
    (command,) = entries[0]["hooks"]
    assert command["type"] == "command"
    assert "hooks/precompact_instructions.py" in command["command"]
    assert command["command"].endswith(" || true")
    assert command["timeout"] <= 10


def test_script_runs() -> None:
    """The script works as Claude Code calls it."""
    completed = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(event("auto")),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    assert completed.stdout == hook.INSTRUCTIONS.read_text(encoding="utf-8").strip() + "\n"
