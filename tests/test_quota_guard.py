"""Tests of the quota guard (``hooks/quota_guard.py``) and its ``bin/quota-limit`` command.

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
    quota: guard.Quota = guard.WEEKLY,
    **extra: object,
) -> Path:
    """Write a session's quota reading as the status line does, with a matching file time.

    Args:
        env: The environment.
        percent: The used percentage.
        age: Seconds since the reading.
        resets_in: Seconds until the window resets (None: field left out).
        session: The session whose status line writes it.
        quota: The limit read (default: the weekly one).
        extra: Fields that replace or add to the written ones.

    Returns:
        The file.
    """
    data: dict[str, object] = {"used_percentage": percent, "updated_at": NOW - age}
    if resets_in is not None:
        data["resets_at"] = NOW + resets_in
    data.update(extra)
    folder = readings(env, quota)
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


def readings(env: dict[str, str], quota: guard.Quota = guard.WEEKLY) -> Path:
    """Return the profile's folder of readings of one limit (the status directory is created).

    Args:
        env: The environment.
        quota: The limit (default: the weekly one).

    Returns:
        The folder.
    """
    return status(env) / f"{quota.folder}-{guard.profile_name(env)}"


def weekly(env: dict[str, str], now: float) -> tuple[float | None, str | None]:
    """Read the weekly usage.

    Args:
        env: The environment.
        now: The clock.

    Returns:
        The percentage and the warning.
    """
    usage = guard.read_usage(env, now, guard.WEEKLY)
    return usage.percent, usage.warning


def five_hour(
    env: dict[str, str],
    percent: object,
    age: float = 60,
    resets_in: float | None = 3_900,
    session: str = SESSION,
) -> Path:
    """Write a session's 5-hour reading as the status line does.

    Args:
        env: The environment.
        percent: The used percentage.
        age: Seconds since the reading.
        resets_in: Seconds until the 5-hour window resets (None: field left out).
        session: The session whose status line writes it.

    Returns:
        The file.
    """
    return reading(env, percent, age, resets_in, session, quota=guard.FIVE_HOUR)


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
    assert weekly(env, NOW) == (42.5, None)


def test_read_quota_without_reset_time(env: dict[str, str]) -> None:
    """A reading without a reset time still counts."""
    reading(env, 50, resets_in=None)
    assert weekly(env, NOW) == (50.0, None)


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
    percent, warning = weekly(env, NOW)
    assert percent is None
    assert warning is not None
    assert needle in warning
    assert "\n" not in warning


def test_read_quota_other_owner(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A status directory owned by someone else is not trusted."""
    reading(env, 99)
    other = os.getuid() + 1
    monkeypatch.setattr(os, "getuid", lambda: other)
    percent, warning = weekly(env, NOW)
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
    assert weekly(env, NOW) == (98.5, None)
    assert decision(hook(event(session=OTHER), env)[1]) == "deny"
    # Old sessions' files and files from before the reset don't count; broken ones are skipped
    reading(env, 99.9, session="old", age=guard.STALE_AFTER + 1)
    reading(env, 99.8, session="before-reset", resets_in=-1)
    (readings(env) / "broken.json").write_text("{", encoding="utf-8")
    os.utime(readings(env) / "broken.json", (NOW, NOW))
    (readings(env) / "notes.txt").write_text("", encoding="utf-8")
    assert weekly(env, NOW) == (98.5, None)


def test_read_quota_vanishing_file(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A file that disappears while the folder is listed is skipped."""
    path = reading(env, 50)
    real_scandir = os.scandir

    def scandir(folder: Path) -> list[os.DirEntry[str]]:
        entries = list(real_scandir(folder))
        path.unlink()
        return entries

    monkeypatch.setattr(os, "scandir", scandir)
    percent, warning = weekly(env, NOW)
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


# The 5-hour limit


def clock(at: float) -> str:
    """Return a time of day as the guard prints it.

    Args:
        at: The time (seconds since the epoch).

    Returns:
        The local time as ``HH:MM``.
    """
    return time.strftime("%H:%M", time.localtime(at))


def test_five_hour_defaults(env: dict[str, str]) -> None:
    """The 5-hour cutoff is 95 %, hard; the weekly one stays 98 %, hard."""
    assert guard.FIVE_HOUR.default == 95
    assert guard.WEEKLY.default == 98
    assert guard.read_limit(env, SESSION, guard.FIVE_HOUR) == guard.Limit(95.0, False, False)
    assert guard.read_limit(env, SESSION) == guard.Limit(98.0, False, False)


def test_read_five_hour_reading(env: dict[str, str]) -> None:
    """The 5-hour reading has its own folder, with its percentage and reset time."""
    reading(env, 40)
    five_hour(env, 60.5)
    assert guard.read_usage(env, NOW, guard.FIVE_HOUR)[:3] == (60.5, NOW + 3_900, None)
    assert guard.read_usage(env, NOW, guard.WEEKLY)[:3] == (40.0, NOW + 86_400, None)
    assert weekly(env, NOW) == (40.0, None)


def test_reset_far_ahead_still_refuses(env: dict[str, str]) -> None:
    """A reset time beyond the platform's clock still refuses, without a time of day."""
    reading(env, 50)
    five_hour(env, 96, resets_in=1e20)
    out = hook(event(), env)[1]
    assert decision(out) == "deny"
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "resets (in " in reason
    assert cli(["show", "--session", SESSION], env)[0] == 0


@pytest.mark.parametrize("setup", ["missing", "stale", "reset", "future"])
def test_read_five_hour_absent_is_quiet(env: dict[str, str], setup: str) -> None:
    """A missing or out-of-date 5-hour reading is normal (no such limit): no warning."""
    if setup == "stale":
        five_hour(env, 99, age=guard.STALE_AFTER + 1)
    elif setup == "reset":
        five_hour(env, 99, resets_in=-1)
    elif setup == "future":
        five_hour(env, 99, age=-guard.CLOCK_SKEW - 1)
    else:
        status(env)
    assert guard.read_usage(env, NOW, guard.FIVE_HOUR)[:3] == (None, None, None)


@pytest.mark.parametrize("setup", ["not-json", "symlinked"])
def test_read_five_hour_broken_warns(env: dict[str, str], setup: str) -> None:
    """A broken or unsafe 5-hour reading gives a warning that names the limit."""
    if setup == "not-json":
        overwrite(five_hour(env, 99), "{")
        needle = "unreadable"
    else:
        real = Path(env["CLAUDE_STATUS_DIR"] + "-real")
        real.mkdir(mode=0o700)
        os.symlink(real, readings(env, guard.FIVE_HOUR))
        needle = "unsafe"
    usage = guard.read_usage(env, NOW, guard.FIVE_HOUR)
    assert usage.percent is None
    assert usage.warning is not None
    assert needle in usage.warning
    assert "5-hour" in usage.warning
    reading(env, 50)
    out = hook(event(), env)[1]
    assert decision(out) is None
    assert "5-hour" in (context(out) or "")


@pytest.mark.parametrize("order", [(SESSION, OTHER), (OTHER, SESSION)])
def test_read_broken_reading_outweighs_out_of_date(
    env: dict[str, str], order: tuple[str, str]
) -> None:
    """A broken 5-hour reading warns, whatever the order of an out-of-date one next to it."""
    broken, old = order
    overwrite(five_hour(env, 99, session=broken), "{")
    five_hour(env, 99, resets_in=-1, session=old)
    warning = guard.read_usage(env, NOW, guard.FIVE_HOUR).warning
    assert warning is not None
    assert "unreadable" in warning


@pytest.mark.parametrize("tool", ["Agent", "Task", "Workflow"])
def test_pre_five_hour_cutoff(env: dict[str, str], tool: str) -> None:
    """At 95 % of the 5-hour quota new agents are refused; the reason says when it resets."""
    reading(env, 50)
    five_hour(env, 94.99)
    assert hook(event(tool=tool), env) == (0, None, "")
    five_hour(env, 95)
    out = hook(event(tool=tool), env)[1]
    assert decision(out) == "deny"
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert "5-hour quota is at 95 %" in reason
    assert "hard cutoff of 95 %" in reason
    assert f"resets at {clock(NOW + 3_900)} (in 1 h 5 min)" in reason
    assert "resume" in reason
    assert "weekly quota" not in reason
    assert "--five-hour" in reason


def test_pre_five_hour_without_reset_time(env: dict[str, str]) -> None:
    """Without a reset time the reason still asks to resume after the reset."""
    reading(env, 50)
    five_hour(env, 99, resets_in=None)
    reason = hook(event(), env)[1]["hookSpecificOutput"]["permissionDecisionReason"]
    assert "5-hour quota is at 99 %" in reason
    assert "resets at" not in reason
    assert "resume" in reason


@pytest.mark.parametrize(("seconds", "text"), [(59, "in 1 min"), (3_600, "in 1 h"), (0, "now")])
def test_until(seconds: float, text: str) -> None:
    """The time to the reset is rounded up to whole minutes."""
    assert guard.until(NOW + seconds, NOW) == text


def test_pre_five_hour_only_reading(env: dict[str, str]) -> None:
    """Without a weekly reading the 5-hour cutoff still applies; below it, the usual warning."""
    five_hour(env, 96)
    assert decision(hook(event(), env)[1]) == "deny"
    five_hour(env, 20)
    out = hook(event(), env)[1]
    assert decision(out) is None
    assert "no reading of the weekly quota" in (context(out) or "")


def test_pre_five_hour_missing_is_silent(env: dict[str, str]) -> None:
    """Without a 5-hour reading (no such limit) only the weekly cutoff applies, silently."""
    reading(env, 50)
    assert hook(event(), env)[1] is None
    five_hour(env, 99, resets_in=-60)
    assert hook(event(), env)[1] is None


def test_pre_both_crossed(env: dict[str, str]) -> None:
    """Both limits crossed: the reason names both and the weekly wind-down wins."""
    reading(env, 99)
    five_hour(env, 97)
    reason = hook(event(), env)[1]["hookSpecificOutput"]["permissionDecisionReason"]
    assert "weekly quota is at 99 %" in reason
    assert "5-hour quota is at 97 %" in reason
    assert guard.WIND_DOWN in reason
    assert "resume" not in reason


def test_pre_five_hour_soft_weekly_hard(env: dict[str, str]) -> None:
    """Each limit keeps its own mode: a soft 5-hour limit doesn't soften the weekly one."""
    cli(["set", "--five-hour", "80", "--soft", "--session", SESSION], env)
    reading(env, 50)
    five_hour(env, 85)
    reason = hook(event(), env)[1]["hookSpecificOutput"]["permissionDecisionReason"]
    assert "soft cutoff of 80 % (set for this session)" in reason
    assert "running agents may finish" in reason
    assert "wind down" not in reason.lower()
    assert hook(event(tool="SendMessage"), env)[1] is None
    reading(env, 98.5)
    reason = hook(event(), env)[1]["hookSpecificOutput"]["permissionDecisionReason"]
    assert guard.WIND_DOWN in reason


def test_pre_five_hour_send_message(env: dict[str, str]) -> None:
    """At the hard 5-hour cutoff SendMessage goes ahead with the reminder."""
    reading(env, 50)
    five_hour(env, 96)
    out = hook(event(tool="SendMessage"), env)[1]
    assert decision(out) is None
    reminder = context(out) or ""
    assert "5-hour quota is at 96 %" in reminder
    assert "save their work and stop" in reminder


def test_notice_legacy_state_file(env: dict[str, str]) -> None:
    """A notice file from before the 5-hour limit keeps its weekly state: no repeat notice."""
    reading(env, 99)
    folder = status(env) / "quota-notices"
    folder.mkdir()
    (folder / f"{SESSION}.json").write_text(
        json.dumps({"state": "above-hard", "percent": 98.5, "updated_at": NOW - 60}),
        encoding="utf-8",
    )
    assert hook(event("PostToolUse"), env)[1] is None
    five_hour(env, 97)
    notice = context(hook(event("PostToolUse"), env)[1])
    assert notice is not None
    assert "weekly" not in notice.split(".")[0]


def test_notice_five_hour_crossing(env: dict[str, str]) -> None:
    """Each limit's crossing gets its own notice, once."""
    reading(env, 50)
    five_hour(env, 95.5)
    notice = context(hook(event("PostToolUse"), env)[1])
    assert notice is not None
    assert "5-hour quota is at 95.5 %" in notice
    assert f"resets at {clock(NOW + 3_900)}" in notice
    assert hook(event("PostToolUse"), env)[1] is None
    reading(env, 98)
    notice = context(hook(event("PostToolUse"), env)[1])
    assert notice is not None
    assert "weekly quota is at 98 %" in notice
    assert "5-hour" not in notice
    assert hook(event("PostToolUse"), env)[1] is None
    # A new 5-hour window, then a new crossing
    five_hour(env, 2)
    assert hook(event("PostToolUse"), env)[1] is None
    five_hour(env, 96)
    notice = context(hook(event("PostToolUse"), env)[1])
    assert notice is not None
    assert "5-hour quota is at 96 %" in notice


def test_notice_five_hour_after_weekly_hard_keeps_wind_down(env: dict[str, str]) -> None:
    """A 5-hour crossing after the hard weekly one keeps the weekly wind-down advice."""
    reading(env, 98.5)
    five_hour(env, 50)
    notice = context(hook(event("PostToolUse"), env)[1])
    assert notice is not None
    assert guard.WIND_DOWN in notice
    five_hour(env, 96)
    notice = context(hook(event("PostToolUse"), env)[1])
    assert notice is not None
    assert "5-hour quota is at 96 %" in notice
    assert "weekly quota" not in notice
    assert guard.WIND_DOWN in notice
    assert "resume after the reset" not in notice
    assert "instead of cleaning up for the week" not in notice


def test_notice_soft_five_hour_after_weekly_hard(env: dict[str, str]) -> None:
    """A soft 5-hour crossing doesn't let agents finish while the weekly cutoff is hard."""
    cli(["set", "--five-hour", "80", "--soft", "--session", SESSION], env)
    reading(env, 98.5)
    five_hour(env, 50)
    assert context(hook(event("PostToolUse"), env)[1]) is not None
    five_hour(env, 85)
    notice = context(hook(event("PostToolUse"), env)[1])
    assert notice is not None
    assert "soft cutoff of 80 %" in notice
    assert "running agents may finish" not in notice
    assert guard.WIND_DOWN in notice


def test_notice_five_hour_new_window(env: dict[str, str]) -> None:
    """A crossing in the next 5-hour window gets a notice without a reading below in between."""
    reading(env, 50)
    five_hour(env, 96)
    assert context(hook(event("PostToolUse"), env)[1]) is not None
    five_hour(env, 97, resets_in=3_930)  # same window, reset time a little off
    assert hook(event("PostToolUse"), env)[1] is None
    five_hour(env, 97, resets_in=3_900 + 18_000)
    notice = context(hook(event("PostToolUse"), env)[1])
    assert notice is not None
    assert "5-hour quota is at 97 %" in notice
    assert hook(event("PostToolUse"), env)[1] is None
    # A reading without a reset time counts as the same window
    five_hour(env, 98, resets_in=None)
    assert hook(event("PostToolUse"), env)[1] is None


def test_notice_five_hour_state_without_window(env: dict[str, str]) -> None:
    """A 5-hour state from an older hook (no window) is kept; its window is stored from now on."""
    reading(env, 50)
    five_hour(env, 97)
    folder = status(env) / "quota-notices"
    folder.mkdir()
    path = folder / f"{SESSION}.json"
    path.write_text(
        json.dumps({"state": "below", "five_hour": "above-hard", "updated_at": NOW - 60}),
        encoding="utf-8",
    )
    assert hook(event("PostToolUse"), env)[1] is None
    assert json.loads(path.read_text(encoding="utf-8"))["five_hour_resets_at"] == NOW + 3_900
    five_hour(env, 97, resets_in=3_900 + 18_000)
    assert "5-hour quota is at 97 %" in (context(hook(event("PostToolUse"), env)[1]) or "")


@pytest.mark.parametrize("stored", [None, ["broken"], {"state": "above-hard"}])
def test_notice_five_hour_unusable_state(env: dict[str, str], stored: object) -> None:
    """A missing or unusable 5-hour state counts as below: the notice comes."""
    reading(env, 50)
    five_hour(env, 97)
    folder = status(env) / "quota-notices"
    folder.mkdir()
    data: dict[str, object] = {"state": "below", "five_hour_resets_at": "soon"}
    if stored is not None:
        data["five_hour"] = stored
    (folder / f"{SESSION}.json").write_text(json.dumps(data), encoding="utf-8")
    assert "5-hour quota is at 97 %" in (context(hook(event("PostToolUse"), env)[1]) or "")


def test_cli_five_hour(env: dict[str, str]) -> None:
    """``set --five-hour`` sets the 5-hour cutoff; each ``set`` keeps what it doesn't name."""
    code, out, err = cli(["set", "--five-hour", "90", "--session", SESSION], env)
    assert (code, err) == (0, "")
    assert "5-hour quota cutoff" in out
    assert "90 %" in out
    assert guard.read_limit(env, SESSION, guard.FIVE_HOUR) == guard.Limit(90.0, False, True)
    assert guard.read_limit(env, SESSION) == guard.Limit(98.0, False, False)
    code, out, _ = cli(["set", "96", "--session", SESSION], env)
    assert code == 0
    assert "Weekly quota cutoff" in out
    assert guard.read_limit(env, SESSION) == guard.Limit(96.0, False, True)
    assert guard.read_limit(env, SESSION, guard.FIVE_HOUR) == guard.Limit(90.0, False, True)
    code, out, _ = cli(["set", "97", "--five-hour=92", "--soft", "--session", SESSION], env)
    assert code == 0
    assert guard.read_limit(env, SESSION) == guard.Limit(97.0, True, True)
    assert guard.read_limit(env, SESSION, guard.FIVE_HOUR) == guard.Limit(92.0, True, True)
    code, out, _ = cli(["clear", "--session", SESSION], env)
    assert code == 0
    assert "95 %" in out
    assert guard.read_limit(env, SESSION, guard.FIVE_HOUR) == guard.Limit(95.0, False, False)


def test_cli_set_keeps_unreadable_file_out(env: dict[str, str]) -> None:
    """A broken limit file is replaced, not merged."""
    folder = status(env) / "quota-limits"
    folder.mkdir()
    (folder / f"{SESSION}.json").write_text("[1]", encoding="utf-8")
    assert cli(["set", "--five-hour", "91", "--session", SESSION], env)[0] == 0
    assert guard.read_limit(env, SESSION, guard.FIVE_HOUR).cutoff == 91
    assert guard.read_limit(env, SESSION) == guard.Limit(98.0, False, False)


@pytest.mark.parametrize(
    "content",
    ['{"five_hour": 90}', '{"five_hour": {"cutoff": 120}}', '{"five_hour": {"soft": 1}}'],
)
def test_limit_five_hour_broken(env: dict[str, str], content: str) -> None:
    """A broken 5-hour entry falls back to the 5-hour default."""
    folder = status(env) / "quota-limits"
    folder.mkdir()
    (folder / f"{SESSION}.json").write_text(content, encoding="utf-8")
    assert guard.read_limit(env, SESSION, guard.FIVE_HOUR) == guard.Limit(95.0, False, False)


@pytest.mark.parametrize(
    "args",
    [
        ["set", "--session", SESSION],
        ["set", "--five-hour", "--session", SESSION],
        ["set", "--five-hour", "0", "--session", SESSION],
        ["set", "--five-hour", "x", "--session", SESSION],
        ["set", "--five-hour", "90", "--five-hour", "91", "--session", SESSION],
        ["clear", "--five-hour", "90", "--session", SESSION],
    ],
)
def test_cli_five_hour_usage_errors(env: dict[str, str], args: list[str]) -> None:
    """Wrong use of ``--five-hour`` exits with 2 and writes nothing."""
    code, _, err = cli(args, env)
    assert code == 2
    assert err
    assert not (Path(env["CLAUDE_STATUS_DIR"]) / "quota-limits").exists()


def test_cli_show_five_hour(env: dict[str, str]) -> None:
    """``show`` prints both cutoffs and both readings."""
    code, out, _ = cli(["show", "--session", SESSION], env)
    assert code == 0
    assert "5-hour cutoff: 95 % (hard, the kit's default)" in out
    assert "5-hour quota: no current reading" in out
    five_hour(env, 33)
    code, out, _ = cli(["show", "--session", SESSION], env)
    assert f"5-hour quota: 33 %, resets at {clock(NOW + 3_900)} (in 1 h 5 min)" in out
    overwrite(five_hour(env, 33), "{")
    code, out, _ = cli(["show", "--session", SESSION], env)
    assert "5-hour quota: unknown" in out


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
    start = commands("SessionStart")
    assert len(start) == 1
    assert start[0][0] is None
    for name in ("PreToolUse", "PostToolUse", "UserPromptSubmit", "SessionStart"):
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
    percent, warning = weekly(env, time.time())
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
    assert weekly(env, time.time())[0] == 97.5
    # The 5-hour reading goes to its own folder
    usage = guard.read_usage(env, time.time(), guard.FIVE_HOUR)
    assert (usage.percent, usage.resets_at, usage.warning) == (5.0, None, None)


# The quota line at session start


def start(env: dict[str, str], now: float = NOW) -> str | None:
    """Run the hook on a SessionStart event.

    Args:
        env: The environment.
        now: The clock.

    Returns:
        The line of context, or None without output.
    """
    code, out, _ = hook({"session_id": SESSION, "hook_event_name": "SessionStart"}, env, now)
    assert code == 0
    if out is not None:
        assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    return context(out)


def test_start_readings_present(env: dict[str, str]) -> None:
    """Both readings: one line with used percentages, reset times and the command."""
    reading(env, 61.5, resets_in=7_200)
    five_hour(env, 42)
    line = start(env)
    assert line is not None
    assert "\n" not in line
    assert f"weekly 61.5 %, resets at {clock(NOW + 7_200)} (in 2 h)" in line
    assert f"5-hour 42 %, resets at {clock(NOW + 3_900)} (in 1 h 5 min)" in line
    assert "`quota-limit show`" in line


def test_start_weekly_only(env: dict[str, str]) -> None:
    """Without a 5-hour reading the line says so and still shows the weekly one."""
    reading(env, 10, resets_in=None)
    line = start(env) or ""
    assert "weekly 10 %;" in line
    assert "5-hour no current reading" in line


def test_start_no_reading_yet(env: dict[str, str]) -> None:
    """Without any reading the line says that none exists yet and names the command."""
    line = start(env) or ""
    assert "no quota reading yet" in line
    assert "`quota-limit show`" in line
    status(env)
    assert "no quota reading yet" in (start(env) or "")


@pytest.mark.parametrize(
    ("age", "text"),
    [(16 * 60, "16 min"), (3 * 3_600 + 300, "3 h 5 min"), (2 * 86_400 + 3_600, "2 d 1 h")],
)
def test_start_stale_reading(env: dict[str, str], age: float, text: str) -> None:
    """A reading the status line hasn't refreshed is called stale, with its age."""
    reading(env, 50, age=age)
    line = start(env) or ""
    assert f"weekly stale (the last reading is {text} old)" in line
    assert "50 %" not in line


def test_start_newest_reading_sets_the_age(env: dict[str, str]) -> None:
    """With several stale readings, the age is that of the newest one."""
    reading(env, 50, age=7_200)
    reading(env, 60, age=1_200, session=OTHER)
    assert "the last reading is 20 min old" in (start(env) or "")


@pytest.mark.parametrize("content", ["{", "[]", '{"used_percentage": "x", "updated_at": 1}'])
def test_start_malformed_reading(env: dict[str, str], content: str) -> None:
    """A malformed reading makes the limit unknown, without failing the hook."""
    overwrite(reading(env, 50), content)
    line = start(env) or ""
    assert "weekly unknown (" in line
    assert "unreadable" in line


def test_start_unsafe_directory(env: dict[str, str], tmp_path: Path) -> None:
    """A status directory that is a link makes both limits unknown."""
    real = tmp_path / "real"
    real.mkdir()
    Path(env["CLAUDE_STATUS_DIR"]).symlink_to(real)
    line = start(env) or ""
    assert "weekly unknown (" in line
    assert "unsafe" in line


def test_start_error_gives_no_line(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Any error at session start gives no line and exit status 0."""

    def boom(*_args: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(guard, "read_usage", boom)
    assert start(env) is None


def test_start_guard_turned_off(env: dict[str, str]) -> None:
    """With the guard off there is no line."""
    reading(env, 50)
    env["LLOPING_LLAMA_QUOTA_GUARD"] = "off"
    assert start(env) is None


def test_start_hook_script(env: dict[str, str]) -> None:
    """The hook script prints the line at session start as a command."""
    reading(env, 12, age=0, updated_at=time.time())
    done = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps({"session_id": SESSION, "hook_event_name": "SessionStart"}),
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert "weekly 12 %" in (context(json.loads(done.stdout)) or "")


def test_cli_show_stale_reading(env: dict[str, str]) -> None:
    """``show`` gives the age of a stale reading, next to both cutoffs."""
    reading(env, 50, age=3_600)
    code, out, _ = cli(["show", "--session", SESSION], env)
    assert code == 0
    assert "Weekly cutoff: 98 %" in out
    assert "5-hour cutoff: 95 %" in out
    assert "Weekly quota: stale (the last reading is 1 h old)" in out


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(0, "0 min"), (59, "0 min"), (60, "1 min"), (3_600, "1 h"), (86_400 + 60, "1 d")],
)
def test_duration(seconds: float, text: str) -> None:
    """Ages are rounded down, in at most two units."""
    assert guard.duration(seconds) == text


@pytest.mark.parametrize("quota", [guard.WEEKLY, guard.FIVE_HOUR])
def test_start_window_reset(env: dict[str, str], quota: guard.Quota) -> None:
    """A fresh reading whose window has reset says so, not "no such limit"."""
    reading(env, 99, resets_in=-600, quota=quota)
    line = start(env) or ""
    text = f"{quota.label} reset since the last reading (a new window has started)"
    assert text in line
    assert f"{quota.label} no current reading" not in line
