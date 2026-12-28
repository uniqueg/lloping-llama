"""Tests of the wrapper script ``hooks/profile-gate`` and its entry in ``hooks.json`` (#193).

A stub ``python3`` first in ``PATH`` stands for an interpreter that fails, is
killed or prints half a decision: the wrapper must ask then, and never let
the command through.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

import profile_gate as pg

HOOKS = Path(pg.__file__).resolve().parent
WRAPPER = HOOKS / "profile-gate"
DELETE = "gh api -X DELETE repos/you/r"
WHOLE = json.dumps(
    {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": 'a "quoted" \\ reason\n\u00e9',
        }
    }
)


def run(
    command: str, config: Path | None, path: Path | None = None, **env: str
) -> subprocess.CompletedProcess[str]:
    """Run the wrapper as Claude Code does.

    Args:
        command: The Bash command to check.
        config: The profiles file, or None to leave the gate off.
        path: A folder to put first in ``PATH``.
        **env: More environment variables.

    Returns:
        The finished process.
    """
    environ = {k: v for k, v in os.environ.items() if k != pg.CONFIG_ENV} | env
    if config:
        environ[pg.CONFIG_ENV] = str(config)
    if path:
        environ["PATH"] = f"{path}{os.pathsep}/usr/bin{os.pathsep}/bin"
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/"}
    return subprocess.run(
        ["bash", str(WRAPPER)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=environ,
        check=False,
    )


def verdict(result: subprocess.CompletedProcess[str]) -> str | None:
    """Read the decision of a run.

    Args:
        result: The finished process.

    Returns:
        The verdict, or None for no output.
    """
    assert result.returncode == 0
    if not result.stdout:
        return None
    return str(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"])


def stub(folder: Path, script: str) -> Path:
    """Write a stub ``python3`` that has PyYAML and runs a script as the gate.

    Args:
        folder: The test's directory.
        script: Shell commands to run instead of the gate.

    Returns:
        The folder with the stub.
    """
    path = folder / "bin"
    path.mkdir()
    file = path / "python3"
    file.write_text(f'#!/bin/sh\n[ "$1" = -c ] && exit 0\n{script}\n')
    file.chmod(0o755)
    return path


def test_off_without_a_profiles_file() -> None:
    """Without ``LLOPING_LLAMA_PROFILES``, the wrapper checks nothing."""
    assert verdict(run(DELETE, None)) is None


@pytest.mark.parametrize(
    "script",
    [
        "exit 1",
        "kill -9 $$",
        "kill -SEGV $$",
        "echo Traceback",
        f"printf '%s' '{WHOLE[:-1]}'",
        f"printf '%s' '{WHOLE[:60]}'",
        f"printf '%s' '{WHOLE}{WHOLE}'",
        "printf '{}'",
    ],
)
def test_broken_gate_asks(tmp_path: Path, profiles_list: Path, script: str) -> None:
    """A gate that fails or prints anything but a whole decision asks."""
    result = run("ls", profiles_list, stub(tmp_path, script))
    assert verdict(result) == "ask"
    assert "failed to run" in result.stdout


def test_whole_output_is_passed_on(tmp_path: Path, profiles_list: Path) -> None:
    """A whole decision, escapes included, and no output are passed on unchanged."""
    (tmp_path / "out").write_text(WHOLE)
    result = run("ls", profiles_list, stub(tmp_path, f"cat {tmp_path}/out"))
    assert result.stdout == WHOLE
    (tmp_path / "out").write_text("")
    assert verdict(run("ls", profiles_list, tmp_path / "bin")) is None


def test_every_decision_counts_as_whole(tmp_path: Path, profiles_list: Path) -> None:
    """The wrapper's pattern fits what the gate prints, also for odd and long commands."""
    odd = f"gh api -X DELETE 'repos/you/\u00e9\"\\\t\x07{'x' * 5000}'"
    payload = {"tool_name": "Bash", "tool_input": {"command": odd}, "cwd": str(tmp_path)}
    answer = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(profiles_list)})
    (tmp_path / "out").write_text(answer)
    result = run("ls", profiles_list, stub(tmp_path, f"cat {tmp_path}/out"))
    assert result.stdout == answer
    assert verdict(result) == "deny"


def test_gate_stops_itself(tmp_path: Path, profiles_list: Path) -> None:
    """The gate exits with an error when its time is over, before the hook's timeout."""
    slow = tmp_path / "bin"
    slow.mkdir()
    # A slow git: resolving the push target calls it
    (slow / "git").write_text("#!/bin/sh\nexec sleep 4\n")
    (slow / "git").chmod(0o755)
    payload = {"tool_name": "Bash", "tool_input": {"command": "git push"}, "cwd": str(tmp_path)}
    env = {
        **os.environ,
        "PATH": f"{slow}{os.pathsep}{os.environ['PATH']}",
        pg.CONFIG_ENV: str(profiles_list),
        "PROFILE_GATE_SECONDS": "1",
    }
    started = time.monotonic()
    result = subprocess.run(
        [sys.executable, str(HOOKS / "profile_gate.py")],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert time.monotonic() - started < 4


def test_hook_entries() -> None:
    """The guards that must not fail open block on failure, with time to spare."""
    groups = json.loads((HOOKS / "hooks.json").read_text())["hooks"]["PreToolUse"]
    entries = [hook for group in groups for hook in group["hooks"]]
    blocking = [h["command"] for h in entries if h.get("onFailure") == "block"]
    assert len(blocking) == 2
    assert any("profile-gate" in c for c in blocking)
    assert any("slack_send_guard.py" in c for c in blocking)
    gate = next(h for h in entries if "profile-gate" in h["command"])
    limit = re.search(r"^limit=(\d+)$", WRAPPER.read_text(), re.MULTILINE)
    assert limit
    assert pg.GH_BUDGET < int(limit[1]) <= gate["timeout"] - 15
