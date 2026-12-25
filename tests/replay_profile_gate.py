#!/usr/bin/env python3
r"""Replay recorded git commands through two versions of the profile gate and the text rules.

A check by hand before a change of the gate or of the permission rules goes
live (#159): it reads the Bash commands that mention ``git`` from Claude Code
transcripts (``<config dir>/projects/**/*.jsonl``) in a date range, and
decides each one twice:

- before: the old gate, plus the ``ask`` and ``deny`` Bash rules for git of a
  settings file (matched as ``claude_rules`` models Claude Code's
  matching, with here-document bodies taken out);
- after: the new gate, plus the rules that ``--keep`` names.

With ``--all-commands``, it reads every Bash command instead, for checks of
the gate that look at other commands too (the guards of #170: ``rm``,
cluster tools, ``gh`` body files); text rules still count only for git.
Each command keeps whether a subagent ran it (``agentId`` in the
transcript), as the hook input's ``agent_id`` says.

It prints the counts of asks and denies before and after, and every command
whose decision changed, grouped by direction (looser: deny to ask or to no
objection, ask to no objection; stricter: the other way). Commands are
printed with likely secrets redacted and cut short; nothing is sent anywhere.

The gates run in worker processes with a stub ``gh`` first in ``PATH`` (so
branch protection falls back to the gate's built-in list) and a state folder
of their own; git runs for real, read only, in each command's recorded folder
where it still exists.

Usage::

    python tests/replay_profile_gate.py \\
        --old-gate /path/to/old/hooks --new-gate hooks \\
        --settings ~/overlay/me/claude-profiles.json --settings-key settings \\
        --profiles ~/overlay/profiles.yaml --since 2026-11-29 \\
        --transcripts ~/.claude/projects ~/.claude-work/projects
"""

from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_rules import bash_matches, subcommands

GIT_WORD = re.compile(r"\bgit\b")
# Strings that look like secrets: tokens of GitHub, GitLab, Slack, AWS,
# OpenAI-style keys, bearer and basic credentials, and long opaque strings
SECRETS = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,}"
    r"|(?i:bearer)\s+\S+|://[^/\s:@]+:[^/\s@]+@"
    r"|(?i:token|password|passwd|secret|api[_-]?key)=\S+|\b[A-Za-z0-9+_-]{40,}={0,2})"
)
VERDICT_ORDER = {None: 0, "ask": 1, "deny": 2}


def redact(command: str, limit: int = 240) -> str:
    """Redact likely secrets and shorten a command for the report.

    Args:
        command: The command line.
        limit: The maximum length.

    Returns:
        One line, secrets replaced with ``<redacted>``.
    """
    line = SECRETS.sub("<redacted>", command).replace("\n", " ⏎ ")
    return line if len(line) <= limit else line[: limit - 1] + "…"


def transcript_commands(
    roots: Iterable[str], since: str, until: str, every: bool = False
) -> Iterator[dict[str, str]]:
    """Read the Bash commands that mention git from transcripts.

    Args:
        roots: Folders with ``*.jsonl`` transcripts (searched recursively).
        since: The first day (``YYYY-MM-DD``).
        until: The last day.
        every: Read every Bash command, not only those that mention git.

    Yields:
        ``{"command", "cwd", "day", "agent"}`` per tool call, each call
        once; ``agent`` is the subagent's ID, empty in a main session.
    """
    seen: set[str] = set()
    for root in roots:
        for name in glob.glob(
            os.path.join(os.path.expanduser(root), "**", "*.jsonl"), recursive=True
        ):
            with open(name, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"Bash"' not in line or not (every or "git" in line):
                        continue
                    yield from _calls(line, since, until, seen, every)


def _calls(
    line: str, since: str, until: str, seen: set[str], every: bool = False
) -> Iterator[dict[str, str]]:
    """Read the git Bash calls of one transcript line.

    Args:
        line: A JSON line.
        since: The first day.
        until: The last day.
        seen: Tool call IDs already read (updated).
        every: Read every Bash call, not only those that mention git.

    Yields:
        The calls in the date range.
    """
    try:
        entry = json.loads(line)
    except ValueError:
        return
    day = str(entry.get("timestamp", ""))[:10]
    message = entry.get("message")
    if not since <= day <= until or not isinstance(message, dict):
        return
    content = message.get("content")
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, dict) or item.get("type") != "tool_use":
            continue
        command = (item.get("input") or {}).get("command")
        key = str(item.get("id"))
        if item.get("name") != "Bash" or not isinstance(command, str) or key in seen:
            continue
        if every or GIT_WORD.search(command):
            seen.add(key)
            agent = str(entry.get("agentId") or "")
            cwd = str(entry.get("cwd") or "")
            yield {"command": command, "cwd": cwd, "day": day, "agent": agent}


def settings_rules(path: Path, key: str) -> dict[str, list[str]]:
    """Read the git Bash rules of a settings file.

    Args:
        path: A JSON file.
        key: Dotted path to the object that holds ``permissions`` (empty for
            the top level).

    Returns:
        ``{"ask": [...], "deny": [...]}``: the patterns inside ``Bash(...)``
        that start with ``git``.
    """
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    for part in filter(None, key.split(".")):
        data = data[part]
    permissions = data.get("permissions", {})
    return {
        kind: [r[5:-1] for r in permissions.get(kind, []) if r.startswith("Bash(git")]
        for kind in ("ask", "deny")
    }


def rule_verdict(
    text: str, rules: dict[str, list[str]], keep: frozenset[str] | None
) -> tuple[str | None, str]:
    """Decide a command by the text rules alone.

    Args:
        text: The command without here-document bodies.
        rules: The rules by kind.
        keep: Only these patterns count; None for all.

    Returns:
        ``deny``, ``ask`` or None, and the rules that matched.
    """
    subs = subcommands(text)
    for kind in ("deny", "ask"):
        patterns = [p for p in rules[kind] if keep is None or p in keep]
        hits = sorted({p for p in patterns for s in subs if bash_matches(p, s)})
        if hits:
            return kind, "rule " + ", ".join(f"`{h}`" for h in hits)
    return None, ""


def combine(gate: dict[str, Any], rule: tuple[str | None, str]) -> tuple[str | None, str]:
    """Combine the gate's and the text rules' verdicts: the stricter one counts.

    Args:
        gate: The gate's decision (``verdict``, ``reason``).
        rule: The rules' verdict and source.

    Returns:
        The verdict and where it comes from.
    """
    if VERDICT_ORDER[rule[0]] > VERDICT_ORDER[gate["verdict"]]:
        return rule
    return gate["verdict"], gate["reason"]


def worker(gate: str, profiles: str) -> None:
    """Decide the commands on standard input with one gate version.

    Args:
        gate: The gate's ``hooks`` folder.
        profiles: The profiles file.
    """
    sys.path.insert(0, gate)
    import profile_gate as pg

    out = []
    for item in json.load(sys.stdin):
        os.environ["CLAUDE_PROJECT_DIR"] = item["cwd"]
        # The hook as Claude Code calls it, so that every check of the
        # version counts (main asks on any failure, too)
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": item["command"]},
            "cwd": item["cwd"],
            "session_id": "",
            "agent_id": item.get("agent", ""),
        }
        answer = pg.main(json.dumps(payload), {pg.CONFIG_ENV: profiles})
        spec = json.loads(answer)["hookSpecificOutput"] if answer else {}
        verdict = spec.get("permissionDecision")
        reason = spec.get("permissionDecisionReason", "")
        text = pg.split_heredocs(item["command"])[0]
        out.append({"verdict": verdict, "reason": reason, "text": text})
    json.dump(out, sys.stdout)


def run_gate(
    gate: Path, profiles: Path, items: list[dict[str, str]], env: dict[str, str]
) -> list[dict[str, Any]]:
    """Run one gate version over the commands in a worker process.

    Args:
        gate: The gate's ``hooks`` folder.
        profiles: The profiles file.
        items: The commands.
        env: The worker's environment.

    Returns:
        The worker's decisions, in order.
    """
    result = subprocess.run(
        [sys.executable, __file__, "--worker", str(gate), "--profiles", str(profiles)],
        input=json.dumps(items),
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    decisions: list[dict[str, Any]] = json.loads(result.stdout)
    return decisions


def worker_env(state: Path, write_roots: str) -> dict[str, str]:
    """Build the workers' environment: a stub gh and a state folder of their own.

    Args:
        state: A temporary folder.
        write_roots: The value for ``PROFILE_GATE_WRITE_ROOTS``.

    Returns:
        The environment.
    """
    stub = state / "bin"
    stub.mkdir(parents=True, exist_ok=True)
    gh = stub / "gh"
    gh.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    gh.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{stub}{os.pathsep}{env.get('PATH', '')}"
    env["LLOPING_LLAMA_STATE_DIR"] = str(state / "gate-state")
    env["PROFILE_GATE_WRITE_ROOTS"] = write_roots
    env.pop("GH_REPO", None)
    return env


Decided = tuple[str | None, str]


def report(items: list[dict[str, str]], before: list[Decided], after: list[Decided]) -> str:
    """Write the report: counts and the commands whose decision changed.

    Args:
        items: The commands.
        before: The verdicts before, with where they come from.
        after: The verdicts after.

    Returns:
        The report text.
    """
    lines = [f"commands: {len(items)}"]
    for verdict in ("ask", "deny"):
        count_old = sum(v == verdict for v, _ in before)
        count_new = sum(v == verdict for v, _ in after)
        lines.append(f"{verdict}: before {count_old}, after {count_new}")
    groups: dict[str, list[str]] = collections.defaultdict(list)
    for item, (old, why_old), (new, why_new) in zip(items, before, after, strict=True):
        if old != new:
            way = "looser" if VERDICT_ORDER[new] < VERDICT_ORDER[old] else "stricter"
            why = redact(why_old if way == "looser" else why_new, 160)
            groups[f"{way}: {old} -> {new}"].append(f"{redact(item['command'])}\n      ({why})")
    kept: collections.Counter[str] = collections.Counter()
    for (old, why_old), (new, why_new) in zip(before, after, strict=True):
        if old == new and old and why_old.startswith("rule "):
            kept[f"{new}: {why_old} -> {redact(why_new, 100)}"] += 1
    if kept:
        lines.append("\nunchanged verdicts of the text rules, and the reason after")
        lines += [f"  {n}x {k}" for k, n in kept.most_common()]
    for name in sorted(groups):
        counted = collections.Counter(groups[name])
        lines.append(f"\n{name} ({len(groups[name])})")
        lines += [f"  {n}x {c}" if n > 1 else f"  {c}" for c, n in counted.most_common()]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the replay.

    Args:
        argv: The arguments (default: ``sys.argv[1:]``).

    Returns:
        The exit status.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--worker", help=argparse.SUPPRESS)
    parser.add_argument("--old-gate", type=Path, help="hooks folder of the gate before")
    parser.add_argument("--new-gate", type=Path, help="hooks folder of the gate after")
    parser.add_argument("--settings", type=Path, help="JSON file with the text rules")
    parser.add_argument("--settings-key", default="", help="dotted path to 'permissions'")
    parser.add_argument("--keep", action="append", default=[], help="a rule that stays after")
    parser.add_argument("--profiles", type=Path, required=True, help="profiles.yaml")
    parser.add_argument("--transcripts", nargs="+", default=[], help="transcript folders")
    parser.add_argument("--since", default="0000-00-00", help="first day, YYYY-MM-DD")
    parser.add_argument("--until", default="9999-99-99", help="last day, YYYY-MM-DD")
    parser.add_argument("--write-roots", default="", help="PROFILE_GATE_WRITE_ROOTS after")
    parser.add_argument(
        "--all-commands", action="store_true", help="every Bash command, not only git ones"
    )
    args = parser.parse_args(argv)
    if args.worker:
        worker(args.worker, str(args.profiles))
        return 0
    if not (args.old_gate and args.new_gate and args.settings):
        parser.error("--old-gate, --new-gate and --settings are required")
    items = list(transcript_commands(args.transcripts, args.since, args.until, args.all_commands))
    rules = settings_rules(args.settings, args.settings_key)
    keep = frozenset(args.keep)
    with tempfile.TemporaryDirectory() as tmp:
        old = run_gate(args.old_gate, args.profiles, items, worker_env(Path(tmp) / "a", ""))
        new_env = worker_env(Path(tmp) / "b", args.write_roots)
        new = run_gate(args.new_gate, args.profiles, items, new_env)
    before = [combine(o, rule_verdict(o["text"], rules, None)) for o in old]
    after = [combine(n, rule_verdict(n["text"], rules, keep)) for n in new]
    lines = [report(items, before, after), ""]
    for verdict in ("ask", "deny"):
        by_rules = sum(v == verdict and why.startswith("rule ") for v, why in before)
        by_gate = sum(
            n["verdict"] == verdict != o["verdict"] for o, n in zip(old, new, strict=True)
        )
        lines.append(f"{verdict}s by the text rules before: {by_rules}; new in the gate: {by_gate}")
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
