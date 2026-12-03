"""Tests of the ExitPlanMode guard hook (``hooks/exit_plan_guard.py``)."""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

import exit_plan_guard as guard

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "hooks" / "exit_plan_guard.py"
CORPUS = ROOT / "tests" / "corpus" / "exit_plan_guard.jsonl"
HELDOUT = ROOT / "tests" / "corpus" / "exit_plan_guard_heldout.jsonl"
OFFER = "Plan the import. I could also send you the two papers as context."


def user(content: object, **flags: object) -> dict[str, Any]:
    """Build a user transcript entry.

    Args:
        content: The message content (a string or blocks).
        **flags: Extra entry fields, e.g. ``isMeta``.

    Returns:
        The entry.
    """
    return {"type": "user", "message": {"role": "user", "content": content}, **flags}


def exit_call(call_id: str) -> dict[str, Any]:
    """Build an assistant entry that calls ExitPlanMode.

    Args:
        call_id: The tool use id.

    Returns:
        The entry.
    """
    block = {"type": "tool_use", "id": call_id, "name": "ExitPlanMode", "input": {"plan": "x"}}
    return {"type": "assistant", "message": {"role": "assistant", "content": [block]}}


def result(call_id: str) -> dict[str, Any]:
    """Build a user entry with a tool result.

    Args:
        call_id: The tool use id the result answers.

    Returns:
        The entry.
    """
    block = {"type": "tool_result", "tool_use_id": call_id, "content": "denied"}
    return user([block])


def write_transcript(path: Path, entries: Sequence[object], extra: str = "") -> Path:
    """Write a transcript file.

    Args:
        path: Where to write it.
        entries: The entries, one JSON line each.
        extra: Raw text appended after the entries.

    Returns:
        The path.
    """
    lines = [json.dumps(entry) for entry in entries]
    path.write_text("\n".join(lines) + "\n" + extra, encoding="utf-8")
    return path


def event(transcript: object, tool: str = "ExitPlanMode") -> dict[str, Any]:
    """Build a PreToolUse event.

    Args:
        transcript: The transcript path value.
        tool: The tool name.

    Returns:
        The hook input.
    """
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": {"plan": "x"},
        "transcript_path": transcript,
    }


def run(argv: list[str], payload: str = "") -> tuple[int, str, str]:
    """Run ``main``.

    Args:
        argv: The arguments.
        payload: The text on stdin.

    Returns:
        The exit status, stdout and stderr.
    """
    stdout, stderr = io.StringIO(), io.StringIO()
    status = guard.main(argv, io.StringIO(payload), stdout, stderr)
    return status, stdout.getvalue(), stderr.getvalue()


@pytest.mark.parametrize("path", [CORPUS, HELDOUT], ids=["corpus", "heldout"])
def test_corpus_sizes(path: Path) -> None:
    """Each corpus has at least ten holds and ten passes.

    Args:
        path: The corpus file.
    """
    labels = [entry["label"] for entry in guard.load_corpus(path)]
    assert labels.count("hold") >= 10
    assert labels.count("pass") >= 10
    assert set(labels) == {"hold", "pass"}


@pytest.mark.parametrize(
    "entry",
    guard.load_corpus(CORPUS) + guard.load_corpus(HELDOUT),
    ids=lambda entry: entry["id"],
)
def test_corpus(entry: dict[str, Any]) -> None:
    """Every corpus entry is classified as labelled.

    Args:
        entry: A corpus entry.
    """
    prompt = guard.Prompt(entry["prompt"], bool(entry.get("attachment")))
    assert (guard.open_item(prompt) is not None) == (entry["label"] == "hold")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (OFFER, "an offer"),
        ("Want me to share the schema?", "an offer"),
        ("Here are the results.", "an offer"),
        ("Why did you drop it?", "a question"),
        ("Do you mind writing it shorter?", None),
        ("Did you check it? Cover that in the plan.", None),
        ("Plan it with `I can send you` as the label.", None),
        ("Plan it.\n\n```\nI can send you the logs\n```", None),
        ("Plan it.\n\n```\nI can send you the logs", None),
        (
            "Plan the form for \N{LEFT DOUBLE QUOTATION MARK}Can I share?"
            "\N{RIGHT DOUBLE QUOTATION MARK}",
            None,
        ),
        ("I can\N{RIGHT SINGLE QUOTATION MARK}t send the data. Plan with mocks.", None),
        ("Python 3.10 or 3.12? Do you have a preference.", None),
        ("What's your take on Python 3.10?", "a question"),
        ("Also, are the builds flaky?", "a question"),
        ("Here are the results?", None),
        ("", None),
    ],
)
def test_open_item(text: str, expected: str | None) -> None:
    """Edge cases of the classification.

    Args:
        text: The prompt.
        expected: The expected result.
    """
    assert guard.open_item(guard.Prompt(text)) == expected


def test_here_is_with_attachment() -> None:
    """An announced attachment that is there is no open offer."""
    assert guard.open_item(guard.Prompt("Here are the results.", attachment=True)) is None


def test_measure_counts() -> None:
    """``measure`` counts all four outcomes and lists wrong entries."""
    entries: list[dict[str, Any]] = [
        {"id": "a", "label": "hold", "prompt": OFFER},
        {"id": "b", "label": "hold", "prompt": "Plan it."},
        {"id": "c", "label": "pass", "prompt": "Why?"},
        {"id": "d", "label": "pass", "prompt": "Plan it.", "attachment": True},
    ]
    assert guard.measure(entries) == {
        "tp": 1,
        "fp": 1,
        "fn": 1,
        "tn": 1,
        "precision": 0.5,
        "recall": 0.5,
        "wrong": ["b", "c"],
    }


def test_measure_empty() -> None:
    """Precision and recall are None when undefined."""
    result = guard.measure([])
    assert result["precision"] is None
    assert result["recall"] is None


def test_holds_on_open_offer(tmp_path: Path) -> None:
    """An offer in the last prompt holds the first ExitPlanMode call of the turn.

    Args:
        tmp_path: pytest's temporary directory.
    """
    path = write_transcript(
        tmp_path / "t.jsonl",
        [user("Older prompt."), user(OFFER), exit_call("call-1")],
        extra="not json\n[1, 2]\n",
    )
    status, out, err = run([], json.dumps(event(str(path))))
    assert (status, err) == (0, "")
    output = json.loads(out)["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny"
    assert "an offer" in output["permissionDecisionReason"]


def test_passes_after_earlier_attempt(tmp_path: Path) -> None:
    """A second ExitPlanMode call in the same turn goes ahead.

    Args:
        tmp_path: pytest's temporary directory.
    """
    entries = [user(OFFER), exit_call("call-1"), result("call-1"), exit_call("call-2")]
    path = write_transcript(tmp_path / "t.jsonl", entries)
    assert run([], json.dumps(event(str(path)))) == (0, "", "")


def test_sidechain_attempts_ignored(tmp_path: Path) -> None:
    """ExitPlanMode attempts in sidechains don't count for the turn.

    Args:
        tmp_path: pytest's temporary directory.
    """
    side = exit_call("call-1")
    side["isSidechain"] = True
    entries = [user(OFFER), side, result("call-1"), {"type": "assistant", "message": "x"}]
    path = write_transcript(tmp_path / "t.jsonl", entries)
    assert guard.evaluate(event(str(path))) is not None


def test_skips_non_prompts(tmp_path: Path) -> None:
    """Tool results, meta, harness and malformed entries are no prompts.

    Args:
        tmp_path: pytest's temporary directory.
    """
    entries: list[object] = [
        user(OFFER),
        user("<system-reminder>Do you want me to share it?</system-reminder>"),
        user("I can send you the logs.", isMeta=True),
        user(None),
        user([]),
        user(["not a block"]),
        {"type": "user", "message": "not an object"},
        {"type": "assistant", "message": {"content": "text"}},
        result("call-0"),
    ]
    path = write_transcript(tmp_path / "t.jsonl", entries)
    assert guard.evaluate(event(str(path))) is not None


def test_other_blocks_and_ids(tmp_path: Path) -> None:
    """Other block types are ignored, and calls or results without ids never match.

    Args:
        tmp_path: pytest's temporary directory.
    """
    prompt = user([{"type": "thinking", "thinking": "x"}, {"type": "text", "text": OFFER}])
    reply = {"type": "assistant", "message": {"content": [{"type": "text", "text": "Yes."}]}}
    no_id = exit_call("call-1")
    del no_id["message"]["content"][0]["id"]
    orphan = user([{"type": "tool_result", "content": "denied"}])
    path = write_transcript(tmp_path / "t.jsonl", [prompt, reply, no_id, orphan])
    assert guard.evaluate(event(str(path))) is not None


def test_attachment_only_prompt(tmp_path: Path) -> None:
    """A prompt with only an image is the last prompt, so an older offer doesn't count.

    Args:
        tmp_path: pytest's temporary directory.
    """
    image = {"type": "image", "source": {"type": "base64", "data": ""}}
    path = write_transcript(tmp_path / "t.jsonl", [user(OFFER), user([image])])
    assert guard.evaluate(event(str(path))) is None


def test_attachment_block(tmp_path: Path) -> None:
    """An image block in the prompt counts as attached material.

    Args:
        tmp_path: pytest's temporary directory.
    """
    content = [
        {"type": "text", "text": "Here are the screenshots."},
        {"type": "image", "source": {"type": "base64", "data": ""}},
    ]
    path = write_transcript(tmp_path / "t.jsonl", [user(content)])
    assert guard.evaluate(event(str(path))) is None
    path = write_transcript(tmp_path / "t.jsonl", [user(content[:1])])
    assert guard.evaluate(event(str(path))) is not None


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"tool_name": "Bash", "transcript_path": "x"},
        {"tool_name": "ExitPlanMode"},
        {"tool_name": "ExitPlanMode", "transcript_path": ""},
    ],
)
def test_passes_on_other_input(payload: object) -> None:
    """Other tools and inputs without a transcript go ahead.

    Args:
        payload: The hook input.
    """
    assert guard.evaluate(payload) is None


def test_passes_without_prompt_or_file(tmp_path: Path) -> None:
    """A missing transcript or one without prompts lets the call through.

    Args:
        tmp_path: pytest's temporary directory.
    """
    assert guard.evaluate(event(str(tmp_path / "missing.jsonl"))) is None
    path = write_transcript(tmp_path / "t.jsonl", [exit_call("call-1")])
    assert guard.evaluate(event(str(path))) is None


def test_passes_on_plain_request(tmp_path: Path) -> None:
    """A plain request lets the call through.

    Args:
        tmp_path: pytest's temporary directory.
    """
    path = write_transcript(tmp_path / "t.jsonl", [user("Plan the import.")])
    assert guard.evaluate(event(str(path))) is None


def test_main_fails_open_on_bad_json() -> None:
    """Invalid input lets the call through and says why on stderr."""
    status, out, err = run([], "{not json")
    assert (status, out) == (0, "")
    assert "let the call through" in err


@pytest.mark.parametrize("argv", [["corpus"], ["other", "x"]])
def test_main_usage(argv: list[str]) -> None:
    """Wrong arguments print the usage.

    Args:
        argv: The arguments.
    """
    status, _, err = run(argv)
    assert status == 64
    assert "usage" in err


def test_main_corpus(tmp_path: Path) -> None:
    """``corpus`` prints the measurement and fails on misclassified entries.

    Args:
        tmp_path: pytest's temporary directory.
    """
    status, out, _ = run(["corpus", str(CORPUS)])
    assert status == 0
    assert '"wrong": []' in out
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps({"id": "x", "label": "hold", "prompt": "Plan it."}) + "\n\n")
    status, out, _ = run(["corpus", str(CORPUS), str(bad)])
    assert status == 1
    assert '"wrong": ["x"]' in out


def test_script_runs(tmp_path: Path) -> None:
    """The script runs as Claude Code calls it and prints a deny decision.

    Args:
        tmp_path: pytest's temporary directory.
    """
    path = write_transcript(tmp_path / "t.jsonl", [user(OFFER)])
    completed = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(event(str(path))),
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    decision = json.loads(completed.stdout)["hookSpecificOutput"]["permissionDecision"]
    assert decision == "deny"


def test_corpus_ids_unique() -> None:
    """Corpus ids are unique across both files, so test ids and reports stay unambiguous."""
    ids = [entry["id"] for path in (CORPUS, HELDOUT) for entry in guard.load_corpus(path)]
    assert len(ids) == len(set(ids))


def test_prompt_beyond_tail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A prompt further back than the tail that is read lets the call through.

    Args:
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(guard, "TAIL_LINES", 2)
    entries = [user(OFFER), exit_call("call-1"), exit_call("call-2")]
    path = write_transcript(tmp_path / "t.jsonl", entries)
    assert guard.evaluate(event(str(path))) is None


def test_hooks_json() -> None:
    """hooks.json runs the guard, which exists, on ExitPlanMode only."""
    config = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    (entry,) = [
        e for e in config["hooks"]["PreToolUse"] if "exit_plan_guard.py" in e["hooks"][0]["command"]
    ]
    matcher = re.compile(f"^(?:{entry['matcher']})$")
    assert matcher.match(guard.GUARDED_TOOL)
    assert not matcher.match("Bash")
    command = entry["hooks"][0]["command"]
    assert '"${CLAUDE_PLUGIN_ROOT}/hooks/exit_plan_guard.py"' in command
    assert SCRIPT.is_file()


@pytest.mark.parametrize(
    ("latest", "held"),
    [
        (
            "<command-message>plan</command-message>\n<command-name>/plan</command-name>\n"
            "<command-args>import the atlas</command-args>",
            False,
        ),
        (
            "<command-name>/plan</command-name>\n"
            "<command-args>Want me to share the schema?</command-args>",
            True,
        ),
        ("<command-name>/clear</command-name>", False),
        ("<task-notification>agent done</task-notification>", False),
    ],
)
def test_turn_boundaries(tmp_path: Path, latest: str, held: bool) -> None:
    """Typed commands and task notifications start a turn, so an older offer doesn't count.

    Args:
        tmp_path: pytest's temporary directory.
        latest: The text of the newest user entry.
        held: Whether the call is held.
    """
    entries = [user(OFFER), user(latest), user("expanded skill text", isMeta=True)]
    path = write_transcript(tmp_path / "t.jsonl", entries)
    assert (guard.evaluate(event(str(path))) is not None) is held


def test_reads_only_the_tail_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the last bytes are read; the cut first line is dropped.

    Args:
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's monkeypatch fixture.
    """
    entries = [user("Plan it."), user(OFFER)]
    path = write_transcript(tmp_path / "t.jsonl", entries)
    monkeypatch.setattr(guard, "TAIL_BYTES", len(json.dumps(entries[1])) + 5)
    assert [entry["message"]["content"] for entry in guard.read_entries(path)] == [OFFER]


def test_long_prompts_checked_at_both_ends() -> None:
    """Long prompts are checked at their start and end only."""
    filler = "log line. " * 10_000
    assert guard.open_item(guard.Prompt(filler + OFFER)) == "an offer"
    assert guard.open_item(guard.Prompt(OFFER + filler)) == "an offer"
    middle = filler[: guard.MAX_CHARS] + OFFER + filler[: guard.MAX_CHARS]
    assert guard.open_item(guard.Prompt(middle)) is None
