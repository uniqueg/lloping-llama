#!/usr/bin/env python3
"""PreToolUse hook that holds ExitPlanMode while the user's last message waits for a reply.

Plan mode asks Claude to end every turn with AskUserQuestion or ExitPlanMode. When the user's
last message asks Claude a question, or offers material ("I can send you the papers", "want me
to share the schema?", "here are the logs" with nothing attached), that rule can win over the
turn the user opened: Claude says "yes, please" and puts the plan up for approval in the same
turn, before the material has arrived.

Claude Code runs this hook before every ExitPlanMode call (see ``hooks.json``) and passes the
call as JSON on stdin, with the session's ``transcript_path``. The hook reads the last real user
prompt from the transcript and denies the call, with a short reason, when that prompt holds an
open question or offer. It holds the call only once per turn: if an earlier ExitPlanMode call of
the same turn already got a result (for example this hook's denial), the call goes ahead, so a
false hold costs one extra tool call, not a turn.

The checks are deliberately narrow (false holds interrupt the user's flow); the labelled corpus
in ``tests/corpus/`` measures them: ``python3 hooks/exit_plan_guard.py corpus <file>...``.

The hook fails open: unreadable transcripts, unexpected input shapes and errors let the call go
ahead, because a broken guard must not lock a session in plan mode. Only the Python standard
library is used.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

#: The tool this hook guards; other tools pass unchecked.
GUARDED_TOOL = "ExitPlanMode"

#: Only the last lines of a transcript are read (transcripts grow large).
TAIL_LINES = 5000

#: Only the last bytes of a transcript are read, so huge transcripts stay fast.
TAIL_BYTES = 8 * 1024 * 1024

#: Text that starts a harness message in a user entry (not a prompt).
HARNESS_TAGS = (
    "<task-notification",
    "<command-",
    "<local-command",
    "<system-reminder",
    "<bash-",
    "<user-prompt-submit-hook",
)

#: Harness messages that start a turn of their own: a slash command or skill the user typed,
#: and a background task's notification. They end the previous prompt's turn.
TURN_TAGS = ("<command-name>", "<command-message>", "<task-notification")

_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)

#: Entry flags of entries that are no prompts: sidechains, meta entries, compaction summaries.
SKIP_FLAGS = ("isSidechain", "isMeta", "isCompactSummary", "isVisibleInTranscriptOnly")

#: Content block types that carry material the user attached.
ATTACHMENT_TYPES = ("image", "document")

#: Verbs that hand material over; "give", "get" and "show" count only with "you" after them.
_VERBS = (
    r"(?:send|share|provide|paste|upload|forward|attach|dig\s+up|look\s+(?:\w+\s+)?up|"
    r"pull\s+(?:\w+\s+)?up|(?:give|get|show)\s+you)"
)
_THINGS = r"(?:the|a|an|some|any|my|our|it|them|that|this|those|these|more)"

#: Offers anywhere in the message: "I can send you ...", "I'm happy to share ...".
OFFER_STATEMENTS = (
    re.compile(
        rf"\bI(?:'m|\s+am|'d\s+be|\s+would\s+be)?\s+(?:can|could|happy\s+to|glad\s+to)\s+"
        rf"(?:also\s+|easily\s+|quickly\s+)?{_VERBS}\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bif\s+you\s+(?:want|need|like)\s+(?:it|them|that|those|one)\b(?=\s*(?:[.,;:!?)]|$))",
        re.IGNORECASE,
    ),
    re.compile(r"\blet\s+me\s+know\s+if\s+you\s+(?:want|need)\b", re.IGNORECASE),
)

#: Words right before an "I can ..." that make it a description, not an offer: "so that I can
#: export", "a page where I can upload", "as a user, I can share", "the error says I can post".
SUBORDINATE = re.compile(
    r"(?:\b(?:so|that|where|when|whenever|once|until|unless|whether|says|said|say|means|"
    r"user|admin|customer|role)|\bas\s+an?\s+\w+)[\s,]*$",
    re.IGNORECASE,
)

#: Words that make an "I can ..." sentence a report of the current state, not an offer: "I can
#: upload a PNG but the preview stays blank".
STATE = re.compile(
    r"\b(?:but|however|currently|now|anymore|any\s+more|not|no\s+longer)\b|n't\b",
    re.IGNORECASE,
)

#: Prompts longer than this are checked at both ends only (pasted logs can be huge).
MAX_CHARS = 40_000

#: A token that attaches or points at material: an @-mention, a URL or a path.
MATERIAL = re.compile(r"(?:^|\s)@\S|\b[a-z][a-z0-9+.-]*://|\S/\S", re.IGNORECASE)

#: Offers inside a question: "want me to ...?", "do you need the ...?", "want it?".
OFFER_QUESTIONS = (
    re.compile(r"\bwant\s+me\s+to\b", re.IGNORECASE),
    re.compile(rf"\b(?:do|would)\s+you\s+(?:want|need|like)\s+(?:me\s+to\b|{_THINGS}\b)", re.I),
    re.compile(rf"^(?:want|need)\s+{_THINGS}\b", re.IGNORECASE),
    re.compile(r"\b(?:want|need)\s+(?:it|them|that|those|one)\s*$", re.IGNORECASE),
)

#: Questions that ask Claude for a reply, by their opening words.
QUESTION_OPENERS = re.compile(
    r"^(?:why|(?:do|does|did|is|are|was|were|have|has|had)\b|"
    r"(?:don|doesn|didn|isn|aren|wasn|weren|haven|hasn|wouldn|shouldn|couldn|won)'t\b|"
    r"(?:should|shall)\s+I\b|any\s+(?:thoughts|objections|concerns|ideas|questions)\b)",
    re.IGNORECASE,
)

#: Questions that ask for Claude's view, wherever the words stand.
QUESTION_MARKERS = re.compile(
    r"\b(?:you\s+think|your\s+(?:view|take|opinion)|would\s+you\s+(?:prefer|rather|recommend|"
    r"suggest)|do\s+you\s+(?:prefer|recommend|suggest))\b",
    re.IGNORECASE,
)

#: Question openers that are requests or permission checks, not questions.
QUESTION_EXCEPTIONS = re.compile(r"^do\s+you\s+mind\b", re.IGNORECASE)

#: Wording that sends the message's questions into the plan itself.
INTO_PLAN = re.compile(
    r"\b(?:(?:in|into)\s+(?:the|your)\s+plan|update\s+the\s+plan|cover\s+(?:that|this|it)|"
    r"replan)\b",
    re.IGNORECASE,
)

#: "Here are the results." as the message's last sentence: material announced, none given.
HERE_IS = re.compile(
    rf"^here(?:'s|\s+is|\s+are)\s+{_THINGS}\b[^:]*$",
    re.IGNORECASE,
)

_FENCED = re.compile(r"^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[ \t]*$|\Z)", re.M | re.S)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_BLOCKQUOTE = re.compile(r"^ {0,3}>.*$", re.MULTILINE)
_QUOTED = re.compile(
    r"\"[^\"\n]*\"|\N{LEFT DOUBLE QUOTATION MARK}"
    r"[^\n\N{LEFT DOUBLE QUOTATION MARK}\N{RIGHT DOUBLE QUOTATION MARK}]*"
    r"\N{RIGHT DOUBLE QUOTATION MARK}"
)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|\n")
_LEAD = re.compile(
    r"^(?:(?:and|but|also|so|ok|okay|then|btw|by\s+the\s+way|first|plus)\b[\s,:;]*)+",
    re.IGNORECASE,
)
_CLAUSE_BREAK = re.compile(r"[:;\N{EM DASH}]")
#: A clause that introduces someone else's words: "a dialog that asks: ...".
_REPORTED = re.compile(
    r"\b(?:asks|says|prompts|reads|shows)(?:\s+(?!you\b|me\b)\w+)?\s*$", re.IGNORECASE
)


@dataclass(frozen=True)
class Prompt:
    """The user's last prompt.

    Attributes:
        text: The prompt's text.
        attachment: Whether the prompt carries attached material (images, documents).
    """

    text: str
    attachment: bool = False


def clean(text: str) -> str:
    """Remove what isn't the user's own words: code, block quotes and quoted speech.

    Args:
        text: The prompt's text.

    Returns:
        The text without fenced code blocks, inline code, block quotes and double-quoted
        passages, with typographic apostrophes made plain.
    """
    if len(text) > MAX_CHARS:
        half = MAX_CHARS // 2
        text = f"{text[:half]}\n{text[-half:]}"
    text = text.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")
    for pattern in (_FENCED, _INLINE_CODE, _BLOCKQUOTE, _QUOTED):
        text = pattern.sub(" ", text)
    return text


def sentences(text: str) -> list[str]:
    """Split cleaned text into sentences.

    Args:
        text: Cleaned prompt text.

    Returns:
        The sentences, stripped, with their end punctuation; empty ones dropped.
    """
    return [part.strip() for part in _SENTENCE_BREAK.split(text) if part.strip()]


def _core(question: str) -> str | None:
    """Return the part of a question sentence that carries the question.

    Takes the clause after the last colon, semicolon or dash, and drops leading fillers such as
    "Also," or "Ok, but". A clause after "asks:" or "says:" quotes someone else's words.

    Args:
        question: A sentence that ends with a question mark.

    Returns:
        The question clause without its question mark, or None if it is reported speech.
    """
    clauses = _CLAUSE_BREAK.split(question)
    if len(clauses) > 1 and _REPORTED.search(clauses[-2]):
        return None
    clause = clauses[-1].strip().rstrip("?").strip()
    return _LEAD.sub("", clause).strip()


def _offers(sentence: str) -> bool:
    """Tell whether a sentence offers material in a statement.

    Args:
        sentence: One sentence of cleaned prompt text.

    Returns:
        True if an offer pattern matches outside a description such as "so that I can".
    """
    if STATE.search(sentence):
        return False
    for pattern in OFFER_STATEMENTS:
        for match in pattern.finditer(sentence):
            if not SUBORDINATE.search(sentence[: match.start()]):
                return True
    return False


def open_item(prompt: Prompt) -> str | None:
    """Find a question or offer in the prompt that waits for Claude's reply.

    Args:
        prompt: The user's last prompt.

    Returns:
        What is open (``"an offer"`` or ``"a question"``), or None.
    """
    text = clean(prompt.text)
    parts = sentences(text)
    if any(_offers(part) for part in parts):
        return "an offer"
    cores = (_core(part) for part in parts if part.endswith("?"))
    questions = [core for core in cores if core is not None]
    for question in questions:
        if any(pattern.search(question) for pattern in OFFER_QUESTIONS):
            return "an offer"
    if parts and not prompt.attachment:
        last = parts[-1].rstrip(".!").strip()
        if HERE_IS.match(last) and not parts[-1].endswith("?") and not MATERIAL.search(last):
            return "an offer"
    if INTO_PLAN.search(text):
        return None
    for question in questions:
        if QUESTION_EXCEPTIONS.match(question):
            continue
        if QUESTION_OPENERS.match(question) or QUESTION_MARKERS.search(question):
            return "a question"
    return None


def _content_text(content: object) -> tuple[str | None, bool]:
    """Return the text of a user entry's content and whether it has attachments.

    Args:
        content: ``message.content`` of a transcript entry.

    Returns:
        The joined text blocks (None for tool results or content without text) and whether
        image or document blocks are attached.
    """
    if isinstance(content, str):
        return content, False
    if not isinstance(content, list):
        return None, False
    parts: list[str] = []
    attachment = False
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "tool_result":
            return None, False
        if kind in ATTACHMENT_TYPES:
            attachment = True
        elif kind == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
    if not parts:
        # An attachment without text is still a prompt (with empty text)
        return ("" if attachment else None), attachment
    return "\n".join(parts), attachment


def _prompt_of(entry: dict[str, Any]) -> Prompt | None:
    """Return the prompt an entry holds, if it is a real user prompt.

    Args:
        entry: A transcript entry.

    Returns:
        The prompt, or None for tool results, meta, sidechain and harness entries.
    """
    if entry.get("type") != "user" or any(entry.get(flag) for flag in SKIP_FLAGS):
        return None
    message = entry.get("message")
    if not isinstance(message, dict):
        return None
    text, attachment = _content_text(message.get("content"))
    if text is None:
        return None
    head = text.lstrip()
    if head.startswith(TURN_TAGS):
        # A typed command counts with its arguments; a notification with no text at all
        args = _COMMAND_ARGS.search(text) if "<command-name>" in text else None
        return Prompt(args.group(1) if args else "", attachment)
    if head.startswith(HARNESS_TAGS):
        return None
    return Prompt(text, attachment)


def _blocks(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the content blocks of an entry's message.

    Args:
        entry: A transcript entry.

    Returns:
        The blocks that are objects (empty for string content).
    """
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def read_entries(path: Path) -> list[dict[str, Any]]:
    """Parse the last lines of a transcript, skipping broken ones.

    Args:
        path: The transcript file.

    Returns:
        The entries that are JSON objects, oldest first.

    Raises:
        OSError: If the file can't be read.
    """
    with path.open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, size - TAIL_BYTES))
        if size > TAIL_BYTES:
            handle.readline()  # drop the partial first line
        lines = deque(
            (line.decode("utf-8", errors="replace") for line in handle), maxlen=TAIL_LINES
        )
    entries: list[dict[str, Any]] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def last_turn(entries: list[dict[str, Any]]) -> tuple[Prompt, bool] | None:
    """Find the last prompt and whether ExitPlanMode was already tried after it.

    Args:
        entries: Transcript entries, oldest first.

    Returns:
        The prompt and True if an ExitPlanMode call of this turn already has a result; None if
        no prompt is found.
    """
    for index in range(len(entries) - 1, -1, -1):
        prompt = _prompt_of(entries[index])
        if prompt is not None:
            break
    else:
        return None
    calls: set[object] = set()
    results: set[object] = set()
    for entry in entries[index + 1 :]:
        if entry.get("isSidechain"):
            continue
        for block in _blocks(entry):
            kind = block.get("type")
            if kind == "tool_use" and block.get("name") == GUARDED_TOOL:
                calls.add(block.get("id"))
            elif kind == "tool_result":
                results.add(block.get("tool_use_id"))
    calls.discard(None)
    return prompt, bool(calls & results)


def evaluate(event: object) -> str | None:
    """Decide on one hook event.

    Args:
        event: The decoded hook input.

    Returns:
        The reason to hold the call, or None if it may go ahead.
    """
    if not isinstance(event, dict) or event.get("tool_name") != GUARDED_TOOL:
        return None
    path = event.get("transcript_path")
    if not isinstance(path, str) or not path:
        return None
    try:
        turn = last_turn(read_entries(Path(path).expanduser()))
    except OSError:
        return None
    if turn is None or turn[1]:
        return None
    found = open_item(turn[0])
    if found is None:
        return None
    return (
        f"Plan held (lloping-llama exit_plan_guard): the user's last message holds {found} "
        "that waits for your reply. Answer the question, or accept or decline the offer, in "
        "plain text and end your turn without ExitPlanMode, so the user can reply or send the "
        "material. Call ExitPlanMode again right away instead if your text in this turn already "
        "answers it and nothing you need is still on its way, or if the message holds no "
        "question or offer for you (it describes a feature or quotes someone); this hook "
        "holds the plan only once per turn."
    )


def hold(reason: str) -> dict[str, Any]:
    """Build the hook output that denies the ExitPlanMode call.

    Args:
        reason: Why the call is held.

    Returns:
        The PreToolUse hook output.
    """
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def load_corpus(path: Path) -> list[dict[str, Any]]:
    """Load a labelled corpus file.

    Each line is a JSON object with ``id``, ``label`` (``hold`` or ``pass``), ``prompt`` and
    optional ``attachment`` (bool) and ``note``.

    Args:
        path: The corpus file (JSONL).

    Returns:
        The entries.
    """
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def measure(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Classify a labelled corpus and count the outcomes.

    Args:
        entries: Corpus entries.

    Returns:
        Counts (``tp``, ``fp``, ``fn``, ``tn``), ``precision`` and ``recall`` (None when
        undefined) and the ``wrong`` entries' ids.
    """
    counts = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    wrong: list[str] = []
    for entry in entries:
        held = open_item(Prompt(entry["prompt"], bool(entry.get("attachment")))) is not None
        expected = entry["label"] == "hold"
        key = ("t" if held == expected else "f") + ("p" if held else "n")
        counts[key] += 1
        if held != expected:
            wrong.append(entry["id"])
    held_total = counts["tp"] + counts["fp"]
    hold_total = counts["tp"] + counts["fn"]
    return {
        **counts,
        "precision": counts["tp"] / held_total if held_total else None,
        "recall": counts["tp"] / hold_total if hold_total else None,
        "wrong": wrong,
    }


def main(argv: list[str], stdin: TextIO, stdout: TextIO, stderr: TextIO) -> int:
    """Run the hook, or measure corpus files with ``corpus <file>...``.

    Args:
        argv: The command line arguments after the script name.
        stdin: The hook input stream.
        stdout: Where the decision or the measurement goes.
        stderr: Where errors go.

    Returns:
        The exit status: 0, or 1 if a corpus entry is misclassified, or 64 on wrong usage.
    """
    if argv:
        if argv[0] != "corpus" or len(argv) < 2:
            print("usage: exit_plan_guard.py [corpus FILE...]", file=stderr)
            return 64
        status = 0
        for name in argv[1:]:
            result = measure(load_corpus(Path(name)))
            print(f"{name}: {json.dumps(result)}", file=stdout)
            status = 1 if result["wrong"] else status
        return status
    try:
        reason = evaluate(json.load(stdin))
        if reason is not None:
            json.dump(hold(reason), stdout)
    except Exception as error:  # noqa: BLE001 - fail open: never lock a session in plan mode
        print(f"exit_plan_guard: let the call through after an error: {error!r}", file=stderr)
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised by the subprocess test
    sys.exit(main(sys.argv[1:], sys.stdin, sys.stdout, sys.stderr))
