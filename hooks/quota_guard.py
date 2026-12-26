#!/usr/bin/env python3
"""Hook that refuses new agents once a quota reaches its cutoff, and its ``quota-limit``.

Sessions that start agents near the end of a quota can run it to 100 %, so that the user can't
even send a last message, or every session of the profile stops mid-work. This hook enforces a
cutoff for each limit instead of leaving it to a rule:

- ``PreToolUse`` on ``Agent``, ``Task``, ``Workflow`` and ``SendMessage``: at or above a cutoff,
  new agents and workflows are denied with a reason. The cutoffs are 98 % of the weekly quota
  and 95 % of the 5-hour quota by default, or the exact numbers set for the session with
  ``quota-limit set [<n>] [--five-hour <n>] [--soft]``. Each limit is checked on its own. A soft
  limit lets running agents finish; a hard one (the default) also tells the session to wind
  down now: for the week at the weekly cutoff, until the window resets at the 5-hour one.
  ``SendMessage`` is never refused (the session needs it to stop its agents); at a hard cutoff
  it carries a reminder not to hand out new work.
- ``PostToolUse`` (every tool) and ``UserPromptSubmit``: one line of context when the session,
  or one of its subagents, crosses a cutoff; again only after a new crossing of that limit.
- ``SessionStart``: one line of context with the current weekly and 5-hour readings (used
  percentage, reset time) and the command that shows them (``quota-limit show``), or that no
  reading exists yet, or how old a stale one is. Any error gives no line.

The percentages come from the status line (``bin/claude-statusline``), which writes each
session's reading with a timestamp to ``quota-<profile>/<session id>.json`` (weekly) and
``quota5h-<profile>/<session id>.json`` (5-hour, where the account has that limit) in its status
directory (``$CLAUDE_STATUS_DIR``, default ``/tmp/claude-<uid>/statusline``); the profile is the
name of ``$CLAUDE_CONFIG_DIR``, and the highest current reading of each limit counts. Session
limits live in ``quota-limits/<session id>.json`` and notice states in
``quota-notices/<session id>[.<agent id>].json`` next to it; ``quota-limit`` writes there from
Claude's sandbox, so no command of this hook needs a permission prompt.

The hook never answers "ask" or "allow" and fails open: a missing, stale (older than 15 minutes)
or broken weekly reading lets the call go ahead with a one-line warning, and so does any error,
because a broken guard must not stop a session from working. A missing or out-of-date 5-hour
reading is normal (accounts without that limit) and passes silently; a broken one warns.
``LLOPING_LLAMA_QUOTA_GUARD=off`` turns the guard off. Only the Python standard library is used.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import stat
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple, TextIO

#: The weekly cutoff without a session limit, in percent; a hard limit.
DEFAULT_CUTOFF = 98.0

#: The 5-hour cutoff without a session limit, in percent; a hard limit.
DEFAULT_FIVE_HOUR_CUTOFF = 95.0

#: Readings older than this many seconds are stale: the call goes ahead with a warning.
STALE_AFTER = 15 * 60

#: Readings this many seconds ahead of the clock count as stale too.
CLOCK_SKEW = 60

#: Tools that start agents or workflows: refused at or above any cutoff.
AGENT_TOOLS = frozenset({"Agent", "Task", "Workflow"})

#: Tools never refused (the session needs them to tell its agents to stop), but reminded at a
#: hard cutoff not to hand out new work.
MESSAGE_TOOLS = frozenset({"SendMessage"})

#: Session and agent ids that may name a file.
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

#: Characters that may stay in a profile name; others become ``_``.
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")

#: Values of ``LLOPING_LLAMA_QUOTA_GUARD`` that turn the guard off.
OFF = frozenset({"off", "0", "false", "no"})

#: State files are tiny; more than this is not read.
MAX_BYTES = 64 * 1024

PREFIX = "lloping-llama quota_guard: "

#: Why a reading that is too old (or ahead of the clock) doesn't count.
NOT_CURRENT = "the last {label} quota reading is not current (status line not refreshed)"

#: What a session does at a hard cutoff.
WIND_DOWN = (
    "Wind down now: start no new work, tell running agents to save their work and stop, save "
    "the session's state (the wind-down skill) and leave the rest of the quota for the user's "
    "last messages."
)

#: What a session does at a hard 5-hour cutoff; ``{reset}`` says when the window resets.
PAUSE = (
    "Wind down until the 5-hour window resets{reset}: start no new work, tell running agents to "
    "save their work and stop, and save the session's state; resume after the reset instead of "
    "cleaning up for the week."
)

USAGE = (
    "usage: quota-limit set [<percent>] [--five-hour <percent>] [--soft] [--session ID]\n"
    "       quota-limit clear [--session ID]\n"
    "       quota-limit show [--session ID]\n"
    "<percent> is the weekly cutoff, --five-hour the 5-hour one (at least one of them); --soft\n"
    "applies to the cutoffs given. The session defaults to $CLAUDE_CODE_SESSION_ID."
)


class Quota(NamedTuple):
    """One usage limit that the guard checks.

    Attributes:
        key: The limit's key in limit and notice files.
        label: Its name in messages, e.g. ``weekly``.
        folder: The prefix of its readings' folder in the status directory.
        default: The cutoff without a session limit, in percent (a hard limit).
        optional: True if a missing or out-of-date reading is normal and passes silently.
    """

    key: str
    label: str
    folder: str
    default: float
    optional: bool


WEEKLY = Quota("weekly", "weekly", "quota", DEFAULT_CUTOFF, optional=False)
FIVE_HOUR = Quota("five_hour", "5-hour", "quota5h", DEFAULT_FIVE_HOUR_CUTOFF, optional=True)

#: The limits checked, in the order of their messages.
QUOTAS = (WEEKLY, FIVE_HOUR)


class Usage(NamedTuple):
    """The current reading of one limit.

    Attributes:
        percent: The highest current percentage, or None if there is none.
        resets_at: When that reading's window resets (seconds since the epoch), or None.
        warning: A one-line reason why there is no current reading, or None if that is normal.
        seen_at: The file time of the newest reading of the limit (current or not), or None if
            there is none.
        missing: True if the limit has no reading at all and that is not normal (the weekly
            limit without readings, in a safe status directory).
        window_reset: True if the window has reset since the last current reading.
    """

    percent: float | None
    resets_at: float | None
    warning: str | None
    seen_at: float | None = None
    missing: bool = False
    window_reset: bool = False


class Limit(NamedTuple):
    """The cutoff of one limit that applies to a session.

    Attributes:
        cutoff: The percentage at and above which new agents are refused.
        soft: True if running agents may finish; False if the session must wind down.
        session: True if set for the session with ``quota-limit``; False for the default.
    """

    cutoff: float
    soft: bool
    session: bool

    @property
    def mode(self) -> str:
        """Return ``soft`` or ``hard``."""
        return "soft" if self.soft else "hard"

    @property
    def source(self) -> str:
        """Return where the limit comes from, for messages."""
        return "set for this session" if self.session else "the kit's default"


class Crossing(NamedTuple):
    """A limit at or above its cutoff.

    Attributes:
        quota: The limit.
        percent: Its current percentage.
        limit: The cutoff reached.
        resets_at: When its window resets, or None if unknown.
    """

    quota: Quota
    percent: float
    limit: Limit
    resets_at: float | None


def fmt(value: float) -> str:
    """Format a percentage without trailing zeros.

    Args:
        value: The percentage.

    Returns:
        The number as text, e.g. ``98`` or ``97.5``.
    """
    return f"{value:g}"


def status_dir(env: Mapping[str, str]) -> Path:
    """Return the status line's directory.

    Args:
        env: The environment.

    Returns:
        ``$CLAUDE_STATUS_DIR``, or ``/tmp/claude-<uid>/statusline``.
    """
    return Path(env.get("CLAUDE_STATUS_DIR") or f"/tmp/claude-{os.getuid()}/statusline")  # noqa: S108


def profile_name(env: Mapping[str, str]) -> str:
    """Return the profile's name, as ``bin/claude-statusline`` derives it.

    Args:
        env: The environment.

    Returns:
        The name of ``$CLAUDE_CONFIG_DIR`` without trailing slashes and leading dots, with
        characters other than letters, digits, ``.``, ``_`` and ``-`` replaced by ``_``;
        ``default`` if that leaves nothing.
    """
    name = env.get("CLAUDE_CONFIG_DIR", "").rstrip("/").rsplit("/", 1)[-1].lstrip(".")
    return _UNSAFE_NAME.sub("_", name) or "default"


def valid_id(value: object) -> bool:
    """Tell whether a session or agent id may name a file.

    Args:
        value: The id.

    Returns:
        True for 1 to 64 letters, digits, ``_`` and ``-``.
    """
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def dir_state(path: Path) -> str:
    """Check that a directory is safe to read and write state in.

    Args:
        path: The directory.

    Returns:
        ``ok``; ``missing``; or ``unsafe`` for a link, a non-directory or one owned by someone else.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "missing"
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        return "unsafe"
    return "ok"


def read_json(path: Path) -> object:
    """Read a small JSON file.

    Args:
        path: The file.

    Returns:
        The decoded value.

    Raises:
        OSError: If the file can't be read.
        ValueError: If it isn't JSON.
    """
    with path.open("rb") as handle:
        return json.loads(handle.read(MAX_BYTES))


def write_json(path: Path, data: object) -> None:
    """Write a JSON file atomically, readable by the owner only.

    Args:
        path: The file.
        data: The value to write.

    Raises:
        OSError: If the file can't be written; no temporary file is left behind.
    """
    import tempfile  # only when writing: keeps the hook's start fast

    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def ensure_dir(path: Path) -> None:
    """Create a private directory if it is missing.

    Args:
        path: The directory.

    Raises:
        OSError: If it can't be created, or exists but is unsafe.
    """
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if dir_state(path) != "ok":
        raise OSError(f"{path} is unsafe (a link, not a directory or not yours)")


def _number(value: object) -> float | None:
    """Return a finite JSON number as a float.

    Args:
        value: A decoded JSON value.

    Returns:
        The number, or None for other values (booleans included).
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


class Reading(NamedTuple):
    """One session's reading of a limit, or why it doesn't count.

    Attributes:
        percent: The percentage, or None if the reading doesn't count.
        resets_at: When its window resets, or None.
        problem: Why it doesn't count (one line), or None.
        broken: True if it is unreadable; False if it is only out of date.
        reset: True if its window has reset since the reading.
    """

    percent: float | None
    resets_at: float | None = None
    problem: str | None = None
    broken: bool = False
    reset: bool = False


def _reading(path: Path, now: float, quota: Quota) -> Reading:
    """Read one session's reading of a limit.

    Args:
        path: The reading's file.
        now: The current time (seconds since the epoch).
        quota: The limit.

    Returns:
        The reading.
    """
    broken = Reading(None, None, f"the {quota.label} quota reading {path} is unreadable", True)
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return broken
    if not isinstance(data, dict):
        return broken
    percent = _number(data.get("used_percentage"))
    updated = _number(data.get("updated_at"))
    resets = data.get("resets_at")
    reset_at = _number(resets)
    if (
        percent is None
        or percent < 0
        or updated is None
        or (resets is not None and reset_at is None)
    ):
        return broken
    age = now - updated
    if age > STALE_AFTER or age < -CLOCK_SKEW:
        return Reading(None, problem=NOT_CURRENT.format(label=quota.label))
    if reset_at is not None and reset_at <= now:
        return Reading(
            None,
            problem=f"the {quota.label} window has reset since the last quota reading",
            reset=True,
        )
    return Reading(percent, reset_at)


def readings_dir(env: Mapping[str, str], quota: Quota) -> Path:
    """Return the profile's folder of readings of one limit.

    Args:
        env: The environment.
        quota: The limit.

    Returns:
        ``<status dir>/<folder>-<profile>``.
    """
    return status_dir(env) / f"{quota.folder}-{profile_name(env)}"


def read_usage(env: Mapping[str, str], now: float, quota: Quota) -> Usage:
    """Read the profile's current percentage of one limit.

    Each session's status line writes its own reading to ``<folder>-<profile>/<session>.json``.
    Within a window the usage only rises, so the highest current reading counts: an idle session
    that keeps rewriting an old, lower reading can't hide a busy one's.

    Args:
        env: The environment.
        now: The current time (seconds since the epoch).
        quota: The limit.

    Returns:
        The usage. Without a current reading, its warning says why; for an optional limit it is
        None when the reading is only missing or out of date.
    """
    folder = status_dir(env)
    readings = readings_dir(env, quota)
    for path in (folder, readings):
        if dir_state(path) == "unsafe":
            return Usage(
                None,
                None,
                f"the status directory {path} is unsafe, so the {quota.label} quota is unknown",
            )
    try:
        entries = list(os.scandir(readings))
    except OSError:
        entries = []
    found: list[Reading] = []
    problems: list[Reading] = []
    seen: float | None = None
    for entry in entries:
        if not entry.name.endswith(".json"):
            continue
        try:
            mtime = entry.stat(follow_symlinks=False).st_mtime
            seen = mtime if seen is None else max(seen, mtime)
            if now - mtime > STALE_AFTER:
                # Cheap skip of old sessions' files, before they are opened
                problems.append(Reading(None, problem=NOT_CURRENT.format(label=quota.label)))
                continue
        except OSError:
            continue
        reading = _reading(Path(entry.path), now, quota)
        (problems if reading.percent is None else found).append(reading)
    if found:
        best = max(found, key=lambda reading: reading.percent or 0.0)
        return Usage(best.percent, best.resets_at, None, seen)
    # Why there is no current reading: a broken reading outweighs out-of-date ones, which are
    # normal for an optional limit
    for reading in problems:
        if reading.broken:
            return Usage(None, None, reading.problem, seen)
    reset = any(reading.reset for reading in problems)
    if quota.optional:
        return Usage(None, None, None, seen, window_reset=reset)
    if problems:
        return Usage(None, None, problems[-1].problem, seen, window_reset=reset)
    return Usage(
        None, None, f"no reading of the {quota.label} quota yet ({readings} has none)", seen, True
    )


def _limit_file(env: Mapping[str, str], session: object) -> dict[str, Any]:
    """Read a session's limit file.

    Args:
        env: The environment.
        session: The session id.

    Returns:
        Its content, or an empty dict if there is none or it is broken.
    """
    folder = status_dir(env)
    if not valid_id(session) or dir_state(folder) != "ok":
        return {}
    try:
        data = read_json(folder / "quota-limits" / f"{session}.json")
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_limit(env: Mapping[str, str], session: object, quota: Quota = WEEKLY) -> Limit:
    """Return the cutoff of one limit that applies to a session.

    The weekly cutoff is stored at the top of the session's limit file (``cutoff``, ``soft``),
    the 5-hour one under ``five_hour``.

    Args:
        env: The environment.
        session: The session id.
        quota: The limit (default: the weekly one).

    Returns:
        The session's limit, or the default if none is set or its entry is broken.
    """
    default = Limit(quota.default, soft=False, session=False)
    data = _limit_file(env, session)
    entry = data if quota is WEEKLY else data.get(quota.key)
    if not isinstance(entry, dict):
        return default
    cutoff = _number(entry.get("cutoff"))
    soft = entry.get("soft", False)
    if cutoff is None or not 0 < cutoff <= 100 or not isinstance(soft, bool):
        return default
    return Limit(cutoff, soft, session=True)


def until(resets_at: float, now: float) -> str:
    """Say how long until a reset, rounded up to whole minutes.

    Args:
        resets_at: The reset time (seconds since the epoch).
        now: The current time.

    Returns:
        E.g. ``in 1 h 5 min``, ``in 45 min`` or ``now``.
    """
    minutes = max(0, math.ceil((resets_at - now) / 60))
    if minutes == 0:
        return "now"
    hours, minutes = divmod(minutes, 60)
    parts = ([f"{hours} h"] if hours else []) + ([f"{minutes} min"] if minutes else [])
    return "in " + " ".join(parts)


def reset_text(resets_at: float | None, now: float) -> str:
    """Say when a window resets, for messages.

    Args:
        resets_at: The reset time, or None if unknown.
        now: The current time.

    Returns:
        E.g. `` at 14:30 (in 1 h 5 min)``, or an empty string if unknown.
    """
    if resets_at is None:
        return ""
    try:
        clock = time.strftime("%H:%M", time.localtime(resets_at))
    except (OverflowError, OSError, ValueError):  # beyond the platform's clock
        return f" ({until(resets_at, now)})"
    return f" at {clock} ({until(resets_at, now)})"


def duration(seconds: float) -> str:
    """Say how long a span is, rounded down to whole minutes, in at most two units.

    Args:
        seconds: The span.

    Returns:
        E.g. ``2 d 1 h``, ``3 h 5 min``, ``1 h`` or ``16 min``.
    """
    minutes = max(0, math.floor(seconds / 60))
    days, rest = divmod(minutes, 1440)
    hours, minutes = divmod(rest, 60)
    if days:
        return f"{days} d" + (f" {hours} h" if hours else "")
    if hours:
        return f"{hours} h" + (f" {minutes} min" if minutes else "")
    return f"{minutes} min"


def usage_text(usage: Usage, now: float) -> str:
    """Describe one limit's reading, for ``quota-limit show`` and the session start line.

    Args:
        usage: The reading.
        now: The current time.

    Returns:
        E.g. ``61 %, resets at 14:30 (in 1 h 5 min)``, ``stale (the last reading is 2 h old)``,
        ``reset since the last reading (a new window has started)``, ``unknown (<why>)`` or
        ``no current reading (no such limit, or not read yet)``.
    """
    if usage.percent is not None:
        reset = reset_text(usage.resets_at, now)
        return f"{fmt(usage.percent)} %" + (f", resets{reset}" if reset else "")
    if usage.seen_at is not None and now - usage.seen_at > STALE_AFTER:
        return f"stale (the last reading is {duration(now - usage.seen_at)} old)"
    if usage.window_reset:
        return "reset since the last reading (a new window has started)"
    if usage.warning is not None:
        return f"unknown ({usage.warning})"
    return "no current reading (no such limit, or not read yet)"


def start_line(env: Mapping[str, str], now: float) -> str:
    """Build the line of context at session start.

    Args:
        env: The environment.
        now: The current time.

    Returns:
        The current readings of every limit and the command that shows them, or that there is no
        reading yet.
    """
    usages = [(quota, read_usage(env, now, quota)) for quota in QUOTAS]
    show = "`quota-limit show` prints the current readings and cutoffs (how much quota is left)"
    if all(
        usage.percent is None and usage.seen_at is None and (usage.warning is None or usage.missing)
        for _, usage in usages
    ):
        return (
            f"{PREFIX}no quota reading yet: the status line (claude-statusline) saves one when it "
            f"first refreshes; then {show}."
        )
    parts = "; ".join(f"{quota.label} {usage_text(usage, now)}" for quota, usage in usages)
    return f"{PREFIX}quota at session start: {parts}. {show}."


def crossings(
    env: Mapping[str, str], session: object, now: float
) -> tuple[list[Crossing], str | None]:
    """Find the limits at or above their cutoffs.

    Args:
        env: The environment.
        session: The session id.
        now: The current time.

    Returns:
        The crossed limits, and the warnings of limits without a current reading (joined into
        one line), or None.
    """
    crossed: list[Crossing] = []
    warnings: list[str] = []
    for quota in QUOTAS:
        usage = read_usage(env, now, quota)
        if usage.percent is None:
            if usage.warning:
                warnings.append(usage.warning)
            continue
        limit = read_limit(env, session, quota)
        if usage.percent >= limit.cutoff:
            crossed.append(Crossing(quota, usage.percent, limit, usage.resets_at))
    return crossed, "; ".join(warnings) or None


def describe(crossing: Crossing, now: float) -> str:
    """Describe a crossed limit.

    Args:
        crossing: The crossed limit.
        now: The current time.

    Returns:
        E.g. ``the weekly quota is at 98.5 %, at or above the hard cutoff of 98 % (the kit's
        default)``, with the reset time for the 5-hour limit.
    """
    limit = crossing.limit
    text = (
        f"the {crossing.quota.label} quota is at {fmt(crossing.percent)} %, at or above the "
        f"{limit.mode} cutoff of {fmt(limit.cutoff)} % ({limit.source})"
    )
    if crossing.quota is not WEEKLY and crossing.resets_at is not None:
        text += f"; the {crossing.quota.label} window resets{reset_text(crossing.resets_at, now)}"
    return text


def advice(crossed: list[Crossing], now: float) -> str:
    """Say what the session does at its crossed limits.

    Args:
        crossed: The crossed limits (at least one).
        now: The current time.

    Returns:
        Running agents may finish (all soft), wind down for the week (weekly hard) or wind
        down until the 5-hour window resets; with the separator to put before it.
    """
    hard = [crossing for crossing in crossed if not crossing.limit.soft]
    if not hard:
        return "; running agents may finish."
    if any(crossing.quota is WEEKLY for crossing in hard):
        return f". {WIND_DOWN}"
    return ". " + PAUSE.format(reset=reset_text(hard[0].resets_at, now))


def refusal(crossed: list[Crossing], now: float) -> str:
    """Build the reason for a refused agent.

    Args:
        crossed: The crossed limits (at least one).
        now: The current time.

    Returns:
        The reason.
    """
    what = "; ".join(describe(crossing, now) for crossing in crossed)
    tail = (
        "Change a limit only if the user asks you to (`quota-limit set <n>` for the weekly one, "
        "`quota-limit set --five-hour <n>` for the 5-hour one)."
    )
    return (
        f"Refused (lloping-llama quota_guard): {what}. No new agents or workflows"
        f"{advice(crossed, now)} {tail}"
    )


def notice(new: list[Crossing], current: list[Crossing], now: float) -> str:
    """Build the notice for a session that crossed cutoffs.

    Args:
        new: The newly crossed limits (at least one), which the notice describes.
        current: All limits at or above their cutoff now (``new`` included), which set the
            advice: a hard weekly cutoff crossed earlier still means winding down for the week.
        now: The current time.

    Returns:
        The notice.
    """
    what = "; ".join(describe(crossing, now) for crossing in new)
    return f"{PREFIX}{what}. New agents and workflows are refused from now on{advice(current, now)}"


def _output(event_name: str, **fields: str) -> dict[str, Any]:
    """Build a hook output.

    Args:
        event_name: The hook event.
        fields: The ``hookSpecificOutput`` fields.

    Returns:
        The output.
    """
    return {"hookSpecificOutput": {"hookEventName": event_name, **fields}}


def _pre(event: dict[str, Any], env: Mapping[str, str], now: float) -> dict[str, Any] | None:
    """Decide on a PreToolUse event.

    Args:
        event: The hook input.
        env: The environment.
        now: The current time.

    Returns:
        A denial, a warning, or None to let the call go on as usual.
    """
    tool = event.get("tool_name")
    if tool not in AGENT_TOOLS and tool not in MESSAGE_TOOLS:
        return None
    crossed, warning = crossings(env, event.get("session_id"), now)
    if not crossed or (tool in MESSAGE_TOOLS and all(c.limit.soft for c in crossed)):
        if warning is None:
            return None
        return _output(
            "PreToolUse",
            additionalContext=f"{PREFIX}{warning}; this call is not checked against that cutoff.",
        )
    if tool in MESSAGE_TOOLS:
        hard = "; ".join(describe(c, now) for c in crossed if not c.limit.soft)
        return _output(
            "PreToolUse",
            additionalContext=(
                f"{PREFIX}{hard}: use messages to agents only to tell them to save their work "
                "and stop, never to give them new work."
            ),
        )
    return _output(
        "PreToolUse",
        permissionDecision="deny",
        permissionDecisionReason=refusal(crossed, now),
    )


def _state_key(quota: Quota) -> str:
    """Return the key of a limit's state in a notice file.

    Args:
        quota: The limit.

    Returns:
        ``state`` for the weekly limit (the key from before the 5-hour limit), else its key.
    """
    return "state" if quota is WEEKLY else quota.key


def _window_key(quota: Quota) -> str:
    """Return the key of a limit's window (its reset time) in a notice file.

    Args:
        quota: The limit (not the weekly one, whose window isn't stored).

    Returns:
        E.g. ``five_hour_resets_at``.
    """
    return f"{quota.key}_resets_at"


def same_window(stored: float | None, current: float | None) -> bool:
    """Tell whether two reset times belong to the same window.

    A new 5-hour window starts only after the old one reset, so its reset time is hours
    later; reset times within the clock skew count as the same window.

    Args:
        stored: The reset time stored with the notice state, or None if unknown.
        current: The current reading's reset time, or None if unknown.

    Returns:
        False only if both are known and differ by more than the clock skew.
    """
    return stored is None or current is None or abs(current - stored) <= CLOCK_SKEW


def _notice(event: dict[str, Any], env: Mapping[str, str], now: float) -> dict[str, Any] | None:
    """Decide on a PostToolUse or UserPromptSubmit event: notice once per crossing of a limit.

    The notice state keeps one state per limit: ``state`` for the weekly one (as before the
    5-hour limit), ``five_hour`` for the 5-hour one, with ``five_hour_resets_at``, the reset
    time of its last reading: a reading above the cutoff in another window is a new crossing,
    even without a reading below in between. A limit without a current reading keeps its
    previous state. The notice describes the new crossings; its advice follows all limits
    above their cutoff.

    Args:
        event: The hook input.
        env: The environment.
        now: The current time.

    Returns:
        The notice, or None.
    """
    session = event.get("session_id")
    if not valid_id(session):
        return None
    agent = event.get("agent_id")
    key = f"{session}.{agent}" if valid_id(agent) else str(session)
    folder = status_dir(env) / "quota-notices"
    path = folder / f"{key}.json"
    try:
        data = read_json(path)
    except (OSError, ValueError):
        data = {}
    previous = data if isinstance(data, dict) else {}
    record: dict[str, Any] = {}
    for quota in QUOTAS:
        state = previous.get(_state_key(quota))
        record[_state_key(quota)] = state if isinstance(state, str) else "below"
        if quota is not WEEKLY:
            record[_window_key(quota)] = _number(previous.get(_window_key(quota)))
    before = dict(record)
    new: list[Crossing] = []
    current: list[Crossing] = []
    for quota in QUOTAS:
        usage = read_usage(env, now, quota)
        if usage.percent is None:
            continue
        limit = read_limit(env, session, quota)
        above = usage.percent >= limit.cutoff
        state = f"above-{limit.mode}" if above else "below"
        crossed = state != record[_state_key(quota)]
        record[_state_key(quota)] = state
        if quota is not WEEKLY and usage.resets_at is not None:
            crossed = crossed or not same_window(record[_window_key(quota)], usage.resets_at)
            record[_window_key(quota)] = usage.resets_at
        if above:
            crossing = Crossing(quota, usage.percent, limit, usage.resets_at)
            current.append(crossing)
            if crossed:
                new.append(crossing)
    if record == before:
        return None
    try:
        ensure_dir(folder)
        write_json(path, {**record, "updated_at": now})
    except OSError:
        pass  # the notice still goes out; it may repeat
    if not new:
        return None
    return _output(str(event["hook_event_name"]), additionalContext=notice(new, current, now))


def evaluate(event: object, env: Mapping[str, str], now: float) -> dict[str, Any] | None:
    """Decide on one hook event.

    Args:
        event: The decoded hook input.
        env: The environment.
        now: The current time.

    Returns:
        The hook output, or None for no output.
    """
    if not isinstance(event, dict) or env.get("LLOPING_LLAMA_QUOTA_GUARD", "").lower() in OFF:
        return None
    name = event.get("hook_event_name")
    if name == "PreToolUse":
        return _pre(event, env, now)
    if name in ("PostToolUse", "UserPromptSubmit"):
        return _notice(event, env, now)
    if name == "SessionStart":
        return _output("SessionStart", additionalContext=start_line(env, now))
    return None


def main(
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
    env: Mapping[str, str] | None = None,
    now: float | None = None,
) -> int:
    """Run the hook on one event.

    Args:
        stdin: The hook input stream.
        stdout: Where the hook output goes.
        stderr: Where errors go.
        env: The environment (default: ``os.environ``).
        now: The current time (default: the clock).

    Returns:
        Always 0: the hook decides through its output and fails open; at session start an error
        gives no output.
    """
    event: object = None
    try:
        try:
            event = json.load(stdin)
        except ValueError:
            return 0
        result = evaluate(
            event, os.environ if env is None else env, time.time() if now is None else now
        )
        if result is not None:
            json.dump(result, stdout)
    except Exception as error:  # noqa: BLE001 - fail open: a broken guard must not stop work
        print(f"quota_guard: let the call through after an error: {error!r}", file=stderr)
        name = event.get("hook_event_name") if isinstance(event, dict) else None
        if name in ("PreToolUse", "PostToolUse", "UserPromptSubmit"):
            text = f"{PREFIX}an error in the guard let this call through unchecked: {error!r}"
            json.dump(_output(str(name), additionalContext=text), stdout)
    return 0


class Args(NamedTuple):
    """The parsed arguments of ``quota-limit``.

    Attributes:
        command: ``set``, ``clear`` or ``show``.
        weekly: The weekly cutoff to set, or None.
        five_hour: The 5-hour cutoff to set, or None.
        soft: True if the cutoffs set are soft.
        session: The session id.
    """

    command: str
    weekly: float | None
    five_hour: float | None
    soft: bool
    session: str


def _percent(value: str) -> float:
    """Parse a cutoff.

    Args:
        value: The argument.

    Returns:
        The percentage.

    Raises:
        ValueError: If it isn't a number above 0 and at most 100, with the message to print.
    """
    try:
        percent = float(value)
    except ValueError:
        raise ValueError(f"quota-limit: not a percentage: {value!r}\n{USAGE}") from None
    if not math.isfinite(percent) or not 0 < percent <= 100:
        raise ValueError(f"quota-limit: the percentage must be above 0 and at most 100\n{USAGE}")
    return percent


def _parse(argv: list[str], env: Mapping[str, str]) -> Args:
    """Parse the arguments of ``quota-limit``.

    Args:
        argv: The arguments.
        env: The environment.

    Returns:
        The arguments.

    Raises:
        ValueError: On wrong usage, with the message to print.
    """
    if not argv or argv[0] not in ("set", "clear", "show"):
        raise ValueError(USAGE)
    command, rest = argv[0], list(argv[1:])
    soft = False
    weekly: str | None = None
    five_hour: str | None = None
    session = env.get("CLAUDE_CODE_SESSION_ID", "")
    while rest:
        arg = rest.pop(0)
        if arg == "--soft" and command == "set":
            soft = True
        elif arg == "--session" and rest:
            session = rest.pop(0)
        elif arg.startswith("--session="):
            session = arg.split("=", 1)[1]
        elif arg == "--five-hour" and command == "set" and five_hour is None and rest:
            five_hour = rest.pop(0)
        elif arg.startswith("--five-hour=") and command == "set" and five_hour is None:
            five_hour = arg.split("=", 1)[1]
        elif command == "set" and weekly is None and not arg.startswith("-"):
            weekly = arg
        else:
            raise ValueError(USAGE)
    if command == "set" and weekly is None and five_hour is None:
        raise ValueError(USAGE)
    if not valid_id(session):
        raise ValueError(
            "quota-limit: no valid session id: pass --session ID or run it from a Claude Code "
            f"session (CLAUDE_CODE_SESSION_ID)\n{USAGE}"
        )
    return Args(
        command,
        None if weekly is None else _percent(weekly),
        None if five_hour is None else _percent(five_hour),
        soft,
        session,
    )


def _set(env: Mapping[str, str], args: Args, now: float, stdout: TextIO) -> None:
    """Store the cutoffs of ``quota-limit set``, keeping those it doesn't name.

    Args:
        env: The environment.
        args: The parsed arguments.
        now: The current time.
        stdout: Where the result goes.

    Raises:
        OSError: If the state can't be written.
    """
    folder = status_dir(env)
    path = folder / "quota-limits" / f"{args.session}.json"
    ensure_dir(folder)
    ensure_dir(path.parent)
    data = _limit_file(env, args.session)
    if args.weekly is not None:
        data.update(cutoff=args.weekly, soft=args.soft)
    if args.five_hour is not None:
        data[FIVE_HOUR.key] = {"cutoff": args.five_hour, "soft": args.soft}
    data["set_at"] = now
    write_json(path, data)
    for quota, value in ((WEEKLY, args.weekly), (FIVE_HOUR, args.five_hour)):
        if value is None:
            continue
        limit = read_limit(env, args.session, quota)
        effect = "running agents may finish" if limit.soft else "the session is told to wind down"
        print(
            f"{quota.label.capitalize()} quota cutoff for session {args.session}: "
            f"{fmt(limit.cutoff)} % ({limit.mode}). From then on new agents are refused and "
            f"{effect}.",
            file=stdout,
        )


def _show(env: Mapping[str, str], session: str, now: float, stdout: TextIO) -> None:
    """Print the session's cutoffs and the current readings.

    Args:
        env: The environment.
        session: The session id.
        now: The current time.
        stdout: Where the result goes.
    """
    for quota in QUOTAS:
        limit = read_limit(env, session, quota)
        name = quota.label.capitalize()
        usage = read_usage(env, now, quota)
        print(f"{name} cutoff: {fmt(limit.cutoff)} % ({limit.mode}, {limit.source})", file=stdout)
        print(f"{name} quota: {usage_text(usage, now)}", file=stdout)


def cli(
    argv: list[str],
    stdout: TextIO,
    stderr: TextIO,
    env: Mapping[str, str] | None = None,
    now: float | None = None,
) -> int:
    """Run ``quota-limit``: set, clear or show the session's cutoffs.

    Args:
        argv: The arguments after the command name.
        stdout: Where results go.
        stderr: Where errors go.
        env: The environment (default: ``os.environ``).
        now: The current time (default: the clock).

    Returns:
        0 on success, 1 if the state can't be written, 2 on wrong usage.
    """
    env = os.environ if env is None else env
    now = time.time() if now is None else now
    if argv[:1] in (["-h"], ["--help"]):
        print(USAGE, file=stdout)
        return 0
    try:
        args = _parse(argv, env)
    except ValueError as error:
        print(error, file=stderr)
        return 2
    folder = status_dir(env)
    path = folder / "quota-limits" / f"{args.session}.json"
    default = (
        f"the default cutoffs of {fmt(WEEKLY.default)} % (weekly) and "
        f"{fmt(FIVE_HOUR.default)} % (5-hour), both hard, apply"
    )
    try:
        if args.command == "set":
            _set(env, args, now, stdout)
        elif args.command == "clear":
            if dir_state(folder) == "unsafe":
                raise OSError(f"{folder} is unsafe (a link, not a directory or not yours)")
            try:
                path.unlink()
            except FileNotFoundError:
                print(f"Session {args.session}: no limit was set; {default}.", file=stdout)
            else:
                print(f"Session {args.session}: limits cleared; {default}.", file=stdout)
        else:
            _show(env, args.session, now, stdout)
    except OSError as error:
        print(f"quota-limit: {error}", file=stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised by the subprocess test
    sys.exit(main(sys.stdin, sys.stdout, sys.stderr))
