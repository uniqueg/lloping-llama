#!/usr/bin/env python3
"""Hook that refuses new agents once the weekly quota reaches a cutoff, and its ``quota-limit``.

Sessions that start agents near the end of the weekly quota can run it to 100 %, so that the
user can't even send a last message. This hook enforces a cutoff instead of leaving it to a rule:

- ``PreToolUse`` on ``Agent``, ``Task``, ``Workflow`` and ``SendMessage``: at or above the
  cutoff, new agents and workflows are denied with a reason. The cutoff is 98 % by default, or
  the exact number set for the session with ``quota-limit set <n> [--soft]``. A soft limit lets
  running agents finish; a hard one (the default) also tells the session to wind down now.
  ``SendMessage`` is never refused (the session needs it to stop its agents); at a hard cutoff
  it carries a reminder not to hand out new work.
- ``PostToolUse`` (every tool) and ``UserPromptSubmit``: one line of context when the session,
  or one of its subagents, crosses the cutoff; again only after a new crossing.

The weekly percentage comes from the status line (``bin/claude-statusline``), which writes each
session's reading with a timestamp to ``quota-<profile>/<session id>.json`` in its status
directory (``$CLAUDE_STATUS_DIR``, default ``/tmp/claude-<uid>/statusline``); the profile is the
name of ``$CLAUDE_CONFIG_DIR``, and the highest current reading counts. Session
limits live in ``quota-limits/<session id>.json`` and notice states in
``quota-notices/<session id>[.<agent id>].json`` next to it; ``quota-limit`` writes there from
Claude's sandbox, so no command of this hook needs a permission prompt.

The hook never answers "ask" or "allow" and fails open: a missing, stale (older than 15 minutes)
or broken reading lets the call go ahead with a one-line warning, and so does any error, because
a broken guard must not stop a session from working. ``LLOPING_LLAMA_QUOTA_GUARD=off`` turns it
off. Only the Python standard library is used.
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

#: The cutoff without a session limit, in percent of the weekly quota; a hard limit.
DEFAULT_CUTOFF = 98.0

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
NOT_CURRENT = "the last weekly quota reading is not current (status line not refreshed)"

#: What a session does at a hard cutoff.
WIND_DOWN = (
    "Wind down now: start no new work, tell running agents to save their work and stop, save "
    "the session's state (the wind-down skill) and leave the rest of the quota for the user's "
    "last messages."
)

USAGE = (
    "usage: quota-limit set <percent> [--soft] [--session ID]\n"
    "       quota-limit clear [--session ID]\n"
    "       quota-limit show [--session ID]\n"
    "The session defaults to $CLAUDE_CODE_SESSION_ID."
)


class Limit(NamedTuple):
    """The cutoff that applies to a session.

    Attributes:
        cutoff: The weekly percentage at and above which new agents are refused.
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


DEFAULT_LIMIT = Limit(DEFAULT_CUTOFF, soft=False, session=False)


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


def _reading(path: Path, now: float) -> tuple[float | None, str | None]:
    """Read one session's quota reading.

    Args:
        path: The reading's file.
        now: The current time (seconds since the epoch).

    Returns:
        The percentage and None, or None and a one-line reason why the reading doesn't count.
    """
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return None, f"the weekly quota reading {path} is unreadable"
    if not isinstance(data, dict):
        return None, f"the weekly quota reading {path} is unreadable"
    percent = _number(data.get("used_percentage"))
    updated = _number(data.get("updated_at"))
    resets = data.get("resets_at")
    bad_reset = resets is not None and _number(resets) is None
    if percent is None or percent < 0 or updated is None or bad_reset:
        return None, f"the weekly quota reading {path} is unreadable"
    age = now - updated
    if age > STALE_AFTER or age < -CLOCK_SKEW:
        return None, NOT_CURRENT
    if resets is not None and float(resets) <= now:
        return None, "the weekly window has reset since the last quota reading"
    return percent, None


def read_quota(env: Mapping[str, str], now: float) -> tuple[float | None, str | None]:
    """Read the profile's current weekly percentage.

    Each session's status line writes its own reading to ``quota-<profile>/<session>.json``.
    Within a weekly window the usage only rises, so the highest current reading counts: an idle
    session that keeps rewriting an old, lower reading can't hide a busy one's.

    Args:
        env: The environment.
        now: The current time (seconds since the epoch).

    Returns:
        The percentage and None, or None and a one-line reason why there is no current reading.
    """
    folder = status_dir(env)
    readings = folder / f"quota-{profile_name(env)}"
    for path in (folder, readings):
        if dir_state(path) == "unsafe":
            return None, f"the status directory {path} is unsafe, so the weekly quota is unknown"
    try:
        entries = list(os.scandir(readings))
    except OSError:
        entries = []
    best: float | None = None
    warning = f"no reading of the weekly quota yet ({readings} has none)"
    for entry in entries:
        if not entry.name.endswith(".json"):
            continue
        try:
            if now - entry.stat(follow_symlinks=False).st_mtime > STALE_AFTER:
                # Cheap skip of old sessions' files, before they are opened
                warning = NOT_CURRENT
                continue
        except OSError:
            continue
        percent, problem = _reading(Path(entry.path), now)
        if percent is None:
            warning = problem or warning
        else:
            best = percent if best is None else max(best, percent)
    return (best, None) if best is not None else (None, warning)


def read_limit(env: Mapping[str, str], session: object) -> Limit:
    """Return the limit that applies to a session.

    Args:
        env: The environment.
        session: The session id.

    Returns:
        The session's limit, or the default if none is set or its file is broken.
    """
    folder = status_dir(env)
    if not valid_id(session) or dir_state(folder) != "ok":
        return DEFAULT_LIMIT
    try:
        data = read_json(folder / "quota-limits" / f"{session}.json")
    except (OSError, ValueError):
        return DEFAULT_LIMIT
    if not isinstance(data, dict):
        return DEFAULT_LIMIT
    cutoff = _number(data.get("cutoff"))
    soft = data.get("soft", False)
    if cutoff is None or not 0 < cutoff <= 100 or not isinstance(soft, bool):
        return DEFAULT_LIMIT
    return Limit(cutoff, soft, session=True)


def refusal(percent: float, limit: Limit) -> str:
    """Build the reason for a refused agent.

    Args:
        percent: The weekly percentage.
        limit: The limit reached.

    Returns:
        The reason.
    """
    head = (
        f"Refused (lloping-llama quota_guard): the weekly quota is at {fmt(percent)} %, at or "
        f"above the {limit.mode} cutoff of {fmt(limit.cutoff)} % ({limit.source})."
    )
    tail = "Change the limit only if the user asks you to (`quota-limit set <n>`)."
    if limit.soft:
        return f"{head} No new agents or workflows; running agents may finish. {tail}"
    return f"{head} No new agents or workflows. {WIND_DOWN} {tail}"


def notice(percent: float, limit: Limit) -> str:
    """Build the notice for a session that crossed its cutoff.

    Args:
        percent: The weekly percentage.
        limit: The limit crossed.

    Returns:
        The notice.
    """
    head = (
        f"{PREFIX}the weekly quota is at {fmt(percent)} %, at or above the {limit.mode} cutoff "
        f"of {fmt(limit.cutoff)} % ({limit.source}). New agents and workflows are refused from "
        "now on"
    )
    if limit.soft:
        return f"{head}; running agents may finish."
    return f"{head}. {WIND_DOWN}"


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
    percent, warning = read_quota(env, now)
    if percent is None:
        return _output(
            "PreToolUse",
            additionalContext=f"{PREFIX}{warning}; this call is not checked against the cutoff.",
        )
    limit = read_limit(env, event.get("session_id"))
    if percent < limit.cutoff or (tool in MESSAGE_TOOLS and limit.soft):
        return None
    if tool in MESSAGE_TOOLS:
        return _output(
            "PreToolUse",
            additionalContext=(
                f"{PREFIX}the weekly quota is at {fmt(percent)} %, at or above the hard cutoff "
                f"of {fmt(limit.cutoff)} % ({limit.source}): use messages to agents only to "
                "tell them to save their work and stop, never to give them new work."
            ),
        )
    return _output(
        "PreToolUse",
        permissionDecision="deny",
        permissionDecisionReason=refusal(percent, limit),
    )


def _notice(event: dict[str, Any], env: Mapping[str, str], now: float) -> dict[str, Any] | None:
    """Decide on a PostToolUse or UserPromptSubmit event: notice once per crossing.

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
    percent, _ = read_quota(env, now)
    if percent is None:
        return None
    limit = read_limit(env, session)
    state = "below" if percent < limit.cutoff else f"above-{limit.mode}"
    agent = event.get("agent_id")
    key = f"{session}.{agent}" if valid_id(agent) else str(session)
    folder = status_dir(env) / "quota-notices"
    path = folder / f"{key}.json"
    try:
        data = read_json(path)
        previous = data.get("state", "below") if isinstance(data, dict) else "below"
    except (OSError, ValueError):
        previous = "below"
    if state == previous:
        return None
    try:
        ensure_dir(folder)
        write_json(path, {"state": state, "percent": percent, "updated_at": now})
    except OSError:
        pass  # the notice still goes out; it may repeat
    if state == "below":
        return None
    return _output(str(event["hook_event_name"]), additionalContext=notice(percent, limit))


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
        Always 0: the hook decides through its output and fails open.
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


def _parse(argv: list[str], env: Mapping[str, str]) -> tuple[str, float | None, bool, str]:
    """Parse the arguments of ``quota-limit``.

    Args:
        argv: The arguments.
        env: The environment.

    Returns:
        The command, the percentage (``set`` only), the soft flag and the session id.

    Raises:
        ValueError: On wrong usage, with the message to print.
    """
    if not argv or argv[0] not in ("set", "clear", "show"):
        raise ValueError(USAGE)
    command, rest = argv[0], list(argv[1:])
    soft, value = False, None
    session = env.get("CLAUDE_CODE_SESSION_ID", "")
    while rest:
        arg = rest.pop(0)
        if arg == "--soft" and command == "set":
            soft = True
        elif arg == "--session" and rest:
            session = rest.pop(0)
        elif arg.startswith("--session="):
            session = arg.split("=", 1)[1]
        elif command == "set" and value is None and not arg.startswith("-"):
            value = arg
        else:
            raise ValueError(USAGE)
    percent = None
    if command == "set":
        try:
            percent = float(value or "")
        except ValueError:
            raise ValueError(f"quota-limit: not a percentage: {value!r}\n{USAGE}") from None
        if not math.isfinite(percent) or not 0 < percent <= 100:
            raise ValueError(
                f"quota-limit: the percentage must be above 0 and at most 100\n{USAGE}"
            )
    if not valid_id(session):
        raise ValueError(
            "quota-limit: no valid session id: pass --session ID or run it from a Claude Code "
            f"session (CLAUDE_CODE_SESSION_ID)\n{USAGE}"
        )
    return command, percent, soft, session


def cli(
    argv: list[str],
    stdout: TextIO,
    stderr: TextIO,
    env: Mapping[str, str] | None = None,
    now: float | None = None,
) -> int:
    """Run ``quota-limit``: set, clear or show the session's cutoff.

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
        command, percent, soft, session = _parse(argv, env)
    except ValueError as error:
        print(error, file=stderr)
        return 2
    folder = status_dir(env)
    path = folder / "quota-limits" / f"{session}.json"
    default = f"the default cutoff of {fmt(DEFAULT_CUTOFF)} % (hard) applies"
    try:
        if command == "set":
            ensure_dir(folder)
            ensure_dir(path.parent)
            write_json(path, {"cutoff": percent, "soft": soft, "set_at": now})
            limit = read_limit(env, session)
            effect = (
                "running agents may finish" if limit.soft else "the session is told to wind down"
            )
            print(
                f"Weekly quota cutoff for session {session}: {fmt(limit.cutoff)} % "
                f"({limit.mode}). From then on new agents are refused and {effect}.",
                file=stdout,
            )
        elif command == "clear":
            if dir_state(folder) == "unsafe":
                raise OSError(f"{folder} is unsafe (a link, not a directory or not yours)")
            try:
                path.unlink()
            except FileNotFoundError:
                print(f"Session {session}: no limit was set; {default}.", file=stdout)
            else:
                print(f"Session {session}: limit cleared; {default}.", file=stdout)
        else:
            limit = read_limit(env, session)
            percent, warning = read_quota(env, now)
            print(f"Cutoff: {fmt(limit.cutoff)} % ({limit.mode}, {limit.source})", file=stdout)
            if percent is None:
                print(f"Weekly quota: unknown ({warning})", file=stdout)
            else:
                print(f"Weekly quota: {fmt(percent)} %", file=stdout)
    except OSError as error:
        print(f"quota-limit: {error}", file=stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised by the subprocess test
    sys.exit(main(sys.stdin, sys.stdout, sys.stderr))
