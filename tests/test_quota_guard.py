"""Tests of the weekly quota guard (``hooks/quota_guard.py``) and its ``bin/quota-limit`` command.

Every test uses its own status directory (``CLAUDE_STATUS_DIR`` under ``tmp_path``) and a fixed
clock, so no test reads or writes the real status line state.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

import quota_guard as guard

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "hooks" / "quota_guard.py"
ENTRY = ROOT / "bin" / "quota-limit"
STATUSLINE = ROOT / "bin" / "claude-statusline"
HOOKS_JSON = ROOT / "hooks" / "hooks.json"

NOW = 1_800_000_000.0
SESSION = "0b96642f-24aa-4b79-92bc-8a42d443b3f9"
OTHER = "1531c47c-ed87-4331-a0c7-b502f82bd75a"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """Return an environment with its own status directory and profile.

    Args:
        tmp_path: The test's temporary directory.

    Returns:
        The environment.
    """
    return {
        "CLAUDE_STATUS_DIR": str(tmp_path / "status"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / ".claude-work"),
    }


def status(env: dict[str, str]) -> Path:
    """Return the status directory of an environment, created like the status line does.

    Args:
        env: The environment.

    Returns:
        The directory.
    """
    path = Path(env["CLAUDE_STATUS_DIR"])
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def reading(
    env: dict[str, str],
    percent: object,
    age: float = 60,
    resets_in: float | None = 86_400,
    session: str = SESSION,
    **extra: object,
) -> Path:
    """Write a session's quota reading as the status line does, with a matching file time.

    Args:
        env: The environment.
        percent: The weekly percentage.
        age: Seconds since the reading.
        resets_in: Seconds until the weekly window resets (None: field left out).
        session: The session whose status line writes it.
        extra: Fields that replace or add to the written ones.

    Returns:
        The file.
    """
    data: dict[str, object] = {"used_percentage": percent, "updated_at": NOW - age}
    if resets_in is not None:
        data["resets_at"] = NOW + resets_in
    data.update(extra)
    folder = readings(env)
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / f"{session}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    os.utime(path, (NOW - age, NOW - age))
    return path


def overwrite(path: Path, text: str) -> None:
    """Replace a reading's content, keeping its file time.

    Args:
        path: The reading.
        text: The new content.
    """
    path.write_text(text, encoding="utf-8")
    os.utime(path, (NOW, NOW))


def readings(env: dict[str, str]) -> Path:
    """Return the profile's folder of readings (the status directory is created).

    Args:
        env: The environment.

    Returns:
        The folder.
    """
    return status(env) / f"quota-{guard.profile_name(env)}"


def event(
    name: str = "PreToolUse",
    tool: str = "Agent",
    session: object = SESSION,
    **extra: object,
) -> dict[str, Any]:
    """Build a hook event.

    Args:
        name: The hook event name.
        tool: The tool name (tool events only).
        session: The session id.
        extra: More fields.

    Returns:
        The hook input.
    """
    data: dict[str, Any] = {"session_id": session, "hook_event_name": name, **extra}
    if name != "UserPromptSubmit":
        data["tool_name"] = tool
    return data


def hook(payload: object, env: dict[str, str], now: float = NOW) -> tuple[int, Any, str]:
    """Run the hook's ``main`` on one event.

    Args:
        payload: The decoded event, or a string to pass as it is.
        env: The environment.
        now: The clock.

    Returns:
        The exit status, the decoded output (None if empty) and stderr.
    """
    text = payload if isinstance(payload, str) else json.dumps(payload)
    stdout, stderr = io.StringIO(), io.StringIO()
    code = guard.main(io.StringIO(text), stdout, stderr, env, now)
    out = stdout.getvalue()
    return code, json.loads(out) if out else None, stderr.getvalue()


def cli(args: list[str], env: dict[str, str], now: float = NOW) -> tuple[int, str, str]:
    """Run the ``quota-limit`` command.

    Args:
        args: The arguments.
        env: The environment.
        now: The clock.

    Returns:
        The exit status, stdout and stderr.
    """
    stdout, stderr = io.StringIO(), io.StringIO()
    code = guard.cli(args, stdout, stderr, env, now)
    return code, stdout.getvalue(), stderr.getvalue()


def decision(out: dict[str, Any] | None) -> str | None:
    """Return the permission decision of a hook output.

    Args:
        out: The decoded hook output, or None.

    Returns:
        The decision, or None.
    """
    if out is None:
        return None
    value = out["hookSpecificOutput"].get("permissionDecision")
    return value if isinstance(value, str) else None


def context(out: dict[str, Any] | None) -> str | None:
    """Return the additional context of a hook output.

    Args:
        out: The decoded hook output, or None.

    Returns:
        The context, or None.
    """
    if out is None:
        return None
    value = out["hookSpecificOutput"].get("additionalContext")
    return value if isinstance(value, str) else None


# Paths and names


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (None, "default"),
        ("", "default"),
        ("/home/a/.claude", "claude"),
        ("/home/a/.claude-work/", "claude-work"),
        ("/home/a/.claude-work//", "claude-work"),
        ("/home/a/my profile!", "my_profile_"),
        ("/home/a/...", "default"),
        ("/", "default"),
        ("relative.dir", "relative.dir"),
    ],
)
def test_profile_name(config: str | None, expected: str) -> None:
    """The profile is the config directory's name without leading dots, in safe characters."""
    env = {} if config is None else {"CLAUDE_CONFIG_DIR": config}
    assert guard.profile_name(env) == expected


def test_status_dir_default_and_override() -> None:
    """The status directory is the status line's: ``CLAUDE_STATUS_DIR`` or the default."""
    assert guard.status_dir({"CLAUDE_STATUS_DIR": "/x/y"}) == Path("/x/y")
    assert guard.status_dir({}) == Path(f"/tmp/claude-{os.getuid()}/statusline")  # noqa: S108
    assert guard.status_dir({"CLAUDE_STATUS_DIR": ""}) == guard.status_dir({})


# Reading the quota


def test_read_quota_fresh(env: dict[str, str]) -> None:
    """A fresh reading gives the percentage and no warning."""
    reading(env, 42.5)
    assert guard.read_quota(env, NOW) == (42.5, None)


def test_read_quota_without_reset_time(env: dict[str, str]) -> None:
    """A reading without a reset time still counts."""
    reading(env, 50, resets_in=None)
    assert guard.read_quota(env, NOW) == (50.0, None)


@pytest.mark.parametrize(
    ("setup", "needle"),
    [
        ("missing", "no reading"),
        ("stale", "not current"),
        ("reset", "reset"),
        ("future", "not current"),
        ("not-json", "unreadable"),
        ("list", "unreadable"),
        ("string-percent", "unreadable"),
        ("bool-percent", "unreadable"),
        ("nan-percent", "unreadable"),
        ("negative", "unreadable"),
        ("no-time", "unreadable"),
        ("bad-reset", "unreadable"),
        ("directory", "unreadable"),
        ("symlinked-dir", "unsafe"),
        ("symlinked-readings", "unsafe"),
        ("dir-is-file", "unsafe"),
    ],
)
def test_read_quota_unusable(env: dict[str, str], setup: str, needle: str) -> None:
    """Missing, stale, broken or unsafe state gives a warning instead of a percentage."""
    if setup == "missing":
        status(env)
    elif setup == "stale":
        reading(env, 99, age=guard.STALE_AFTER + 1)
    elif setup == "reset":
        reading(env, 99, resets_in=-1)
    elif setup == "future":
        reading(env, 99, age=-guard.CLOCK_SKEW - 1)
    elif setup == "not-json":
        overwrite(reading(env, 99), "{")
    elif setup == "list":
        overwrite(reading(env, 99), "[]")
    elif setup == "string-percent":
        reading(env, "99")
    elif setup == "bool-percent":
        reading(env, True)
    elif setup == "nan-percent":
        overwrite(reading(env, 99), f'{{"used_percentage": NaN, "updated_at": {NOW}}}')
    elif setup == "negative":
        reading(env, -1)
    elif setup == "no-time":
        reading(env, 99, updated_at=None)
    elif setup == "bad-reset":
        reading(env, 99, resets_at="soon")
    elif setup == "directory":
        reading(env, 99).unlink()
        (readings(env) / f"{SESSION}.json").mkdir()
        os.utime(readings(env) / f"{SESSION}.json", (NOW, NOW))
    elif setup == "symlinked-dir":
        real = Path(env["CLAUDE_STATUS_DIR"] + "-real")
        real.mkdir(mode=0o700)
        os.symlink(real, env["CLAUDE_STATUS_DIR"])
        reading(env, 99)
    elif setup == "symlinked-readings":
        real = Path(env["CLAUDE_STATUS_DIR"] + "-real")
        real.mkdir(mode=0o700)
        os.symlink(real, readings(env))
        reading(env, 99)
    elif setup == "dir-is-file":
        Path(env["CLAUDE_STATUS_DIR"]).write_text("", encoding="utf-8")
    percent, warning = guard.read_quota(env, NOW)
    assert percent is None
    assert warning is not None
    assert needle in warning
    assert "\n" not in warning


def test_read_quota_other_owner(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A status directory owned by someone else is not trusted."""
    reading(env, 99)
    other = os.getuid() + 1
    monkeypatch.setattr(os, "getuid", lambda: other)
    percent, warning = guard.read_quota(env, NOW)
    assert percent is None
    assert warning is not None
    assert "unsafe" in warning


# Limits


def test_limit_default(env: dict[str, str]) -> None:
    """Without an override the cutoff is the default, as a hard limit."""
    assert guard.read_limit(env, SESSION) == guard.Limit(guard.DEFAULT_CUTOFF, False, False)
    assert guard.DEFAULT_CUTOFF == 98


def test_limit_set_and_clear(env: dict[str, str]) -> None:
    """``quota-limit set`` stores an exact cutoff for one session; ``clear`` removes it."""
    code, out, err = cli(["set", "96", "--session", SESSION], env)
    assert (code, err) == (0, "")
    assert "96 %" in out
    assert "hard" in out
    assert guard.read_limit(env, SESSION) == guard.Limit(96.0, False, True)
    assert guard.read_limit(env, OTHER) == guard.Limit(98.0, False, False)
    mode = (status(env) / "quota-limits" / f"{SESSION}.json").stat().st_mode
    assert mode & 0o077 == 0
    code, out, _ = cli(["set", "97.5", "--soft", "--session", SESSION], env)
    assert code == 0
    assert "soft" in out
    assert guard.read_limit(env, SESSION) == guard.Limit(97.5, True, True)
    code, out, _ = cli(["clear", "--session", SESSION], env)
    assert code == 0
    assert "98 %" in out
    assert guard.read_limit(env, SESSION) == guard.Limit(98.0, False, False)
    code, out, _ = cli(["clear", "--session", SESSION], env)
    assert code == 0
    assert "no limit was set" in out


def test_limit_session_from_environment(env: dict[str, str]) -> None:
    """The session comes from ``CLAUDE_CODE_SESSION_ID`` when ``--session`` is not given."""
    env["CLAUDE_CODE_SESSION_ID"] = SESSION
    assert cli(["set", "95"], env)[0] == 0
    assert guard.read_limit(env, SESSION).cutoff == 95


@pytest.mark.parametrize(
    "content",
    [
        "{",
        "[]",
        '{"cutoff": "96"}',
        '{"cutoff": true}',
        '{"cutoff": 0}',
        '{"cutoff": 101}',
        '{"cutoff": 96, "soft": "yes"}',
    ],
)
def test_limit_broken_file(env: dict[str, str], content: str) -> None:
    """A broken limit file falls back to the default."""
    folder = status(env) / "quota-limits"
    folder.mkdir()
    (folder / f"{SESSION}.json").write_text(content, encoding="utf-8")
    assert guard.read_limit(env, SESSION) == guard.Limit(98.0, False, False)


@pytest.mark.parametrize("session", [None, "", "../x", "a/b", "x" * 65, 5])
def test_limit_invalid_session(env: dict[str, str], session: object) -> None:
    """An invalid session id never names a file: the default applies."""
    assert guard.read_limit(env, session) == guard.Limit(98.0, False, False)


# PreToolUse: refusing new agents


@pytest.mark.parametrize("tool", ["Agent", "Task", "Workflow"])
def test_pre_below_cutoff_allows_silently(env: dict[str, str], tool: str) -> None:
    """Below the cutoff the hook prints nothing: the call goes on as usual."""
    reading(env, 97.99)
    assert hook(event(tool=tool), env) == (0, None, "")


@pytest.mark.parametrize("tool", ["Agent", "Task", "Workflow"])
@pytest.mark.parametrize("percent", [98, 98.0, 99.4, 100])
def test_pre_default_hard_cutoff(env: dict[str, str], tool: str, percent: float) -> None:
    """At or above 98 % new agents and workflows are refused, and the session told to wind down."""
    reading(env, percent)
    code, out, _ = hook(event(tool=tool), env)
    assert code == 0
    assert decision(out) == "deny"
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "98 %" in reason
    assert "wind down" in reason.lower()
    assert "default" in reason


def test_pre_session_override_lower(env: dict[str, str]) -> None:
    """A session limit below the default refuses at exactly that number, no margin added."""
    cli(["set", "96", "--session", SESSION], env)
    reading(env, 95.99)
    assert hook(event(), env)[1] is None
    reading(env, 96)
    out = hook(event(), env)[1]
    assert decision(out) == "deny"
    assert "96 %" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "this session" in out["hookSpecificOutput"]["permissionDecisionReason"]
    # Other sessions keep the default
    assert hook(event(session=OTHER), env)[1] is None


def test_pre_session_override_higher(env: dict[str, str]) -> None:
    """A session limit above the default lets agents start up to that number."""
    cli(["set", "99.5", "--session", SESSION], env)
    reading(env, 99)
    assert hook(event(), env)[1] is None
    assert decision(hook(event(session=OTHER), env)[1]) == "deny"


def test_pre_soft_limit(env: dict[str, str]) -> None:
    """A soft limit refuses new agents but lets running ones finish."""
    cli(["set", "90", "--soft", "--session", SESSION], env)
    reading(env, 91)
    out = hook(event(), env)[1]
    assert decision(out) == "deny"
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "soft" in reason
    assert "running agents may finish" in reason
    assert "wind down" not in reason.lower()
    # Messages to running agents go on under a soft limit
    assert hook(event(tool="SendMessage"), env)[1] is None


def test_pre_send_message_never_refused(env: dict[str, str]) -> None:
    """SendMessage is never denied: a reminder at a hard cutoff, a warning without a reading."""
    reading(env, 99)
    out = hook(event(tool="SendMessage"), env)[1]
    assert decision(out) is None
    reminder = context(out)
    assert reminder is not None
    assert "save their work and stop" in reminder
    reading(env, 50)
    assert hook(event(tool="SendMessage"), env)[1] is None
    reading(env, 99).unlink()
    out = hook(event(tool="SendMessage"), env)[1]
    assert decision(out) is None
    assert context(out) is not None


def test_read_quota_highest_current_reading(env: dict[str, str]) -> None:
    """With several sessions of one profile the highest current reading counts."""
    reading(env, 98.5, session=SESSION)
    reading(env, 60, session=OTHER, age=1)
    assert guard.read_quota(env, NOW) == (98.5, None)
    assert decision(hook(event(session=OTHER), env)[1]) == "deny"
    # Old sessions' files and files from before the reset don't count; broken ones are skipped
    reading(env, 99.9, session="old", age=guard.STALE_AFTER + 1)
    reading(env, 99.8, session="before-reset", resets_in=-1)
    (readings(env) / "broken.json").write_text("{", encoding="utf-8")
    os.utime(readings(env) / "broken.json", (NOW, NOW))
    (readings(env) / "notes.txt").write_text("", encoding="utf-8")
    assert guard.read_quota(env, NOW) == (98.5, None)


def test_read_quota_vanishing_file(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A file that disappears while the folder is listed is skipped."""
    path = reading(env, 50)
    real_scandir = os.scandir

    def scandir(folder: Path) -> list[os.DirEntry[str]]:
        entries = list(real_scandir(folder))
        path.unlink()
        return entries

    monkeypatch.setattr(os, "scandir", scandir)
    percent, warning = guard.read_quota(env, NOW)
    assert percent is None
    assert warning is not None
    assert "no reading" in warning


@pytest.mark.parametrize("setup", ["missing", "stale"])
def test_pre_missing_or_stale_allows_with_warning(env: dict[str, str], setup: str) -> None:
    """Without a current reading the call goes ahead, with a one-line warning in context."""
    if setup == "missing":
        status(env)
    else:
        reading(env, 99.9, age=guard.STALE_AFTER + 1)
    code, out, _ = hook(event(), env)
    assert code == 0
    assert decision(out) is None
    warning = context(out)
    assert warning is not None
    assert "\n" not in warning
    assert "quota" in warning


def test_pre_unguarded_tool(env: dict[str, str]) -> None:
    """Other tools pass unchecked, also above the cutoff."""
    reading(env, 99.9)
    assert hook(event(tool="Bash"), env)[1] is None
    assert hook(event(tool="Bash"), {**env, "CLAUDE_STATUS_DIR": "/nonexistent"})[1] is None


def test_pre_never_asks_or_allows(env: dict[str, str]) -> None:
    """The hook never answers ``ask`` or ``allow``: no new prompts, no skipped prompts."""
    outputs = []
    for percent in (10, 98, 99.9):
        reading(env, percent)
        for tool in ("Agent", "Workflow", "SendMessage", "Bash"):
            outputs.append(hook(event(tool=tool), env)[1])
    reading(env, 1).unlink()
    outputs.append(hook(event(), env)[1])
    assert {decision(out) for out in outputs} <= {None, "deny"}


# Notices once per crossing


@pytest.mark.parametrize("name", ["PostToolUse", "UserPromptSubmit"])
def test_notice_once_per_crossing(env: dict[str, str], name: str) -> None:
    """Crossing the cutoff adds one notice; it comes again only after a new crossing."""
    reading(env, 97)
    assert hook(event(name), env)[1] is None
    assert not (status(env) / "quota-notices").exists()
    reading(env, 98.2)
    out = hook(event(name), env)[1]
    assert out["hookSpecificOutput"]["hookEventName"] == name
    notice = context(out)
    assert notice is not None
    assert "98.2 %" in notice
    assert "wind down" in notice.lower()
    assert hook(event(name), env)[1] is None
    reading(env, 99)
    assert hook(event(name), env)[1] is None
    # Below again (e.g. a new weekly window), then a new crossing
    reading(env, 3)
    assert hook(event(name), env)[1] is None
    reading(env, 98)
    assert context(hook(event(name), env)[1]) is not None


def test_notice_soft_then_hard(env: dict[str, str]) -> None:
    """A change of the limit's mode while above it is a new crossing."""
    cli(["set", "90", "--soft", "--session", SESSION], env)
    reading(env, 92)
    notice = context(hook(event("PostToolUse"), env)[1])
    assert notice is not None
    assert "running agents may finish" in notice
    assert hook(event("PostToolUse"), env)[1] is None
    cli(["set", "90", "--session", SESSION], env)
    notice = context(hook(event("PostToolUse"), env)[1])
    assert notice is not None
    assert "wind down" in notice.lower()


def test_notice_per_agent(env: dict[str, str]) -> None:
    """The main session and each subagent get their own notice."""
    reading(env, 99)
    assert context(hook(event("PostToolUse"), env)[1]) is not None
    sub = event("PostToolUse", agent_id="a1b2c3")
    assert context(hook(sub, env)[1]) is not None
    assert hook(sub, env)[1] is None
    assert hook(event("PostToolUse"), env)[1] is None
    # An unusable agent id falls back to the session's notice
    assert hook(event("PostToolUse", agent_id="../x"), env)[1] is None


@pytest.mark.parametrize("setup", ["missing", "stale", "bad-session", "broken-state"])
def test_notice_quiet_without_data(env: dict[str, str], setup: str) -> None:
    """No reading, no session or broken notice state: no notice, nothing blocked."""
    ev = event("PostToolUse")
    if setup == "missing":
        status(env)
    elif setup == "stale":
        reading(env, 99, age=guard.STALE_AFTER + 1)
    elif setup == "bad-session":
        reading(env, 99)
        ev["session_id"] = "../../etc"
    else:
        reading(env, 99)
        folder = status(env) / "quota-notices"
        folder.mkdir()
        (folder / f"{SESSION}.json").mkdir()
    code, out, _ = hook(ev, env)
    assert code == 0
    if setup == "broken-state":
        # An unwritable state still gives the notice; it may repeat
        assert context(out) is not None
    else:
        assert out is None


def test_notice_unreadable_state_counts_as_below(env: dict[str, str]) -> None:
    """A notice state that can't be parsed counts as below: the notice comes (again)."""
    reading(env, 99)
    folder = status(env) / "quota-notices"
    folder.mkdir()
    (folder / f"{SESSION}.json").write_text("{", encoding="utf-8")
    assert context(hook(event("PostToolUse"), env)[1]) is not None
    assert hook(event("PostToolUse"), env)[1] is None


# Robustness of main


@pytest.mark.parametrize("payload", ["", "{", "[]", '"x"', '{"hook_event_name": "Stop"}'])
def test_main_ignores_unexpected_input(env: dict[str, str], payload: str) -> None:
    """Unexpected input lets everything through without output."""
    code, out, _ = hook(payload, env)
    assert code == 0
    assert out is None


def test_main_fails_open(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """An error inside the hook lets the call through and is reported on stderr."""

    def boom(*_args: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(guard, "evaluate", boom)
    code, out, err = hook(event(), env)
    assert code == 0
    assert decision(out) is None
    assert "boom" in (context(out) or "")
    assert "boom" in err
    code, out, _ = hook(event("Stop"), env)
    assert (code, out) == (0, None)


@pytest.mark.parametrize("value", ["off", "OFF", "0", "false", "no"])
def test_guard_turned_off(env: dict[str, str], value: str) -> None:
    """``LLOPING_LLAMA_QUOTA_GUARD=off`` turns the guard off."""
    reading(env, 99.9)
    env["LLOPING_LLAMA_QUOTA_GUARD"] = value
    assert hook(event(), env)[1] is None
    assert hook(event("PostToolUse"), env)[1] is None
    env["LLOPING_LLAMA_QUOTA_GUARD"] = "on"
    assert decision(hook(event(), env)[1]) == "deny"


def test_main_uses_real_environment_and_clock(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without injected values ``main`` reads ``os.environ`` and the clock."""
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    reading(env, 99, age=NOW - time.time() + 5)
    stdout = io.StringIO()
    assert guard.main(io.StringIO(json.dumps(event())), stdout, io.StringIO()) == 0
    assert decision(json.loads(stdout.getvalue())) == "deny"
    out = io.StringIO()
    assert guard.cli(["show", "--session", SESSION], out, io.StringIO()) == 0
    assert "99 %" in out.getvalue()


# The quota-limit command


def test_cli_show(env: dict[str, str]) -> None:
    """``show`` prints the session's cutoff and the current reading."""
    code, out, _ = cli(["show", "--session", SESSION], env)
    assert code == 0
    assert "98 % (hard, the kit's default)" in out
    assert "no reading" in out
    reading(env, 42.25, age=120)
    cli(["set", "95", "--soft", "--session", SESSION], env)
    code, out, _ = cli(["show", "--session", SESSION], env)
    assert code == 0
    assert "95 % (soft, set for this session)" in out
    assert "42.25 %" in out


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["set"],
        ["set", "abc", "--session", SESSION],
        ["set", "0", "--session", SESSION],
        ["set", "100.5", "--session", SESSION],
        ["set", "nan", "--session", SESSION],
        ["set", "96", "--session", "../x"],
        ["set", "96"],
        ["frobnicate"],
        ["clear", "--soft", "--session", SESSION],
        ["set", "96", "97", "--session", SESSION],
        ["show", "--session"],
    ],
)
def test_cli_usage_errors(env: dict[str, str], args: list[str]) -> None:
    """Wrong usage exits with 2 and writes nothing."""
    code, _, err = cli(args, env)
    assert code == 2
    assert err
    assert not (Path(env["CLAUDE_STATUS_DIR"]) / "quota-limits").exists()


def test_cli_help_and_session_forms(env: dict[str, str]) -> None:
    """``-h`` prints the usage; ``--session=ID`` works like ``--session ID``."""
    for flag in ("-h", "--help"):
        code, out, _ = cli([flag], env)
        assert code == 0
        assert out.startswith("usage: quota-limit")
    assert cli(["set", "93", f"--session={SESSION}"], env)[0] == 0
    assert guard.read_limit(env, SESSION).cutoff == 93


def test_cli_unsafe_directory(env: dict[str, str], tmp_path: Path) -> None:
    """The command refuses to write into a symlinked status directory."""
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    os.symlink(real, env["CLAUDE_STATUS_DIR"])
    code, _, err = cli(["set", "96", "--session", SESSION], env)
    assert code == 1
    assert "unsafe" in err
    assert not (real / "quota-limits").exists()
    code, _, err = cli(["clear", "--session", SESSION], env)
    assert code == 1


def test_cli_creates_private_directory(env: dict[str, str]) -> None:
    """A missing status directory is created, private to the user."""
    assert cli(["set", "96", "--session", SESSION], env)[0] == 0
    assert Path(env["CLAUDE_STATUS_DIR"]).stat().st_mode & 0o077 == 0


def test_cli_write_error(env: dict[str, str]) -> None:
    """A write that fails is reported with exit status 1."""
    (status(env) / "quota-limits").write_text("", encoding="utf-8")
    code, _, err = cli(["set", "96", "--session", SESSION], env)
    assert code == 1
    assert "quota-limit:" in err


def test_write_json_cleans_up_on_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed atomic write leaves no temporary file behind."""

    def fail(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        guard.write_json(tmp_path / "x.json", {"a": 1})
    assert list(tmp_path.iterdir()) == []


# Entry points and registration


def test_entry_points(env: dict[str, str]) -> None:
    """``bin/quota-limit`` and the hook script run as commands."""
    full = {**os.environ, **env, "CLAUDE_CODE_SESSION_ID": SESSION}
    done = subprocess.run(
        [sys.executable, str(ENTRY), "set", "97"],
        env=full,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "97 %" in done.stdout
    reading(env, 97, age=0, updated_at=time.time())
    done = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(event()),
        env=full,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert decision(json.loads(done.stdout)) == "deny"


def test_hooks_json_registration() -> None:
    """The plugin registers the guard for agents, after every tool and on every prompt."""
    config = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))["hooks"]

    def commands(name: str) -> list[tuple[str | None, str]]:
        return [
            (group.get("matcher"), item["command"])
            for group in config.get(name, [])
            for item in group["hooks"]
            if "quota_guard.py" in item["command"]
        ]

    pre = commands("PreToolUse")
    assert len(pre) == 1
    matcher = pre[0][0]
    assert matcher is not None
    for tool in ("Agent", "Task", "Workflow", "SendMessage"):
        assert re.fullmatch(matcher, tool)
    for tool in ("TaskStop", "TaskCreate", "Bash", "AgentX"):
        assert not re.fullmatch(matcher, tool)
    post = commands("PostToolUse")
    assert len(post) == 1
    assert post[0][0] == "*"
    assert len(commands("UserPromptSubmit")) == 1
    for name in ("PreToolUse", "PostToolUse", "UserPromptSubmit"):
        for _, command in commands(name):
            assert command.endswith("|| true")


# The status line writes the reading


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is needed by the status line")
@pytest.mark.parametrize(
    "config", [None, "/home/a/.claude-work/", "/home/a/my profile!", "/", "/home/a/..."]
)
def test_statusline_writes_reading(tmp_path: Path, config: str | None) -> None:
    """The status line writes the weekly percentage where the guard reads it."""
    env = {"CLAUDE_STATUS_DIR": str(tmp_path / "status")}
    if config is not None:
        env["CLAUDE_CONFIG_DIR"] = config
    full = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"} | env
    payload = {
        "session_id": SESSION,
        "model": {"display_name": "Opus"},
        "rate_limits": {"seven_day": {"used_percentage": 97.5, "resets_at": 4_000_000_000}},
    }
    subprocess.run(
        ["bash", str(STATUSLINE)],
        input=json.dumps(payload),
        env=full,
        capture_output=True,
        text=True,
        check=True,
    )
    percent, warning = guard.read_quota(env, time.time())
    assert (percent, warning) == (97.5, None)
    path = tmp_path / "status" / f"quota-{guard.profile_name(env)}" / f"{SESSION}.json"
    assert json.loads(path.read_text(encoding="utf-8"))["session_id"] == SESSION
    # Without a weekly reading the file is left as it is
    payload["rate_limits"] = {"five_hour": {"used_percentage": 5}}
    subprocess.run(
        ["bash", str(STATUSLINE)],
        input=json.dumps(payload),
        env=full,
        capture_output=True,
        text=True,
        check=True,
    )
    assert guard.read_quota(env, time.time())[0] == 97.5
