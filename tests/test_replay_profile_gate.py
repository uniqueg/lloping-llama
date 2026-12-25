"""Tests of the replay tool ``tests/replay_profile_gate.py`` (#159).

The tool runs by hand before a change of the gate's git checks or of the
permission rules; these tests keep its parts and one end-to-end run working,
and pin the redaction that keeps secrets out of its reports.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import replay_profile_gate as rp

HOOKS = Path(__file__).resolve().parents[1] / "hooks"


@pytest.mark.parametrize(
    "secret",
    [
        "ghp_" + "a" * 36,
        "github_pat_" + "b" * 30,
        "glpat-" + "c" * 20,
        "xoxb-" + "1" * 20,
        "AKIA" + "D" * 16,
        "Bearer abc.def",
        "token=s3cr3t",
        "https://user:pass@example.org/x",
        "e" * 40,
    ],
)
def test_redact_hides_secrets(secret: str) -> None:
    """Token-shaped strings never reach the report."""
    assert secret not in rp.redact(f"git clone {secret} d")
    assert "<redacted>" in rp.redact(f"git clone {secret} d")


def test_redact_keeps_paths_and_shortens() -> None:
    """Paths stay readable, lines are joined and long commands cut."""
    assert rp.redact("git -C /home/a/b/c log\ngit status") == "git -C /home/a/b/c log ⏎ git status"
    assert rp.redact("x" * 10 + " " + "y" * 300, 20).endswith("…")


def test_settings_rules_and_rule_verdict(tmp_path: Path) -> None:
    """Only git Bash rules count; deny wins over ask; --keep narrows them."""
    settings = tmp_path / "s.json"
    settings.write_text(
        json.dumps(
            {
                "outer": {
                    "permissions": {
                        "deny": ["Bash(git -c *)", "Bash(rm *)"],
                        "ask": ["Bash(git* worktree add *)"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    rules = rp.settings_rules(settings, "outer")
    assert rules == {"ask": ["git* worktree add *"], "deny": ["git -c *"]}
    assert rp.rule_verdict("git -c a=b log", rules, None) == ("deny", "rule `git -c *`")
    assert rp.rule_verdict("git worktree add x", rules, None)[0] == "ask"
    assert rp.rule_verdict("git -c a=b log", rules, frozenset()) == (None, "")


def test_combine_takes_the_stricter() -> None:
    """The rules' verdict counts only where it is stricter than the gate's."""
    gate = {"verdict": "ask", "reason": "gate"}
    assert rp.combine(gate, ("deny", "rule x")) == ("deny", "rule x")
    assert rp.combine(gate, ("ask", "rule x")) == ("ask", "gate")
    assert rp.combine({"verdict": None, "reason": ""}, (None, "")) == (None, "")


def write_transcript(folder: Path) -> None:
    """Write a transcript with git calls in and out of the date range.

    Args:
        folder: The transcript folder.
    """
    folder.mkdir(parents=True)

    def call(day: str, key: str, command: str) -> str:
        return json.dumps(
            {
                "timestamp": f"{day}T10:00:00Z",
                "cwd": str(folder),
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "id": key,
                            "input": {"command": command},
                        }
                    ]
                },
            }
        )

    lines = [
        call("2026-12-01", "a", "git clone -qu evil url d"),
        call("2026-12-01", "a", "git clone -qu evil url d"),
        call("2026-12-01", "b", "git log -c --format=%H"),
        call("2026-12-01", "c", "ls -la"),
        call("2026-11-01", "d", "git status"),
        '{"broken json, "Bash" git',
        json.dumps({"timestamp": "2026-12-01", "message": "Bash git"}),
    ]
    (folder / "s.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_transcript_commands(tmp_path: Path) -> None:
    """Each git call in the range is read once."""
    write_transcript(tmp_path / "projects")
    items = list(rp.transcript_commands([str(tmp_path / "projects")], "2026-11-29", "2026-12-31"))
    assert [i["command"] for i in items] == ["git clone -qu evil url d", "git log -c --format=%H"]


def test_all_commands_and_agents(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """With --all-commands every Bash call counts, decided with its subagent's ID."""
    folder = tmp_path / "projects"
    folder.mkdir()
    calls = [
        ("a", "", "ls -la"),
        ("b", "", "kubectl get pods"),
        ("c", "agent-1", "kubectl get pods"),
        ("d", "agent-1", "rm -rf $TMPDIR/*"),
    ]
    lines = [
        json.dumps(
            {
                "timestamp": "2026-12-20T10:00:00Z",
                "cwd": str(folder),
                "agentId": agent or None,
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "Bash", "id": key, "input": {"command": c}}
                    ]
                },
            }
        )
        for key, agent, c in calls
    ]
    (folder / "s.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    items = list(rp.transcript_commands([str(folder)], "2026-12-01", "2026-12-31", every=True))
    assert [(i["command"], i["agent"]) for i in items] == [(c, a) for _, a, c in calls]
    assert not list(rp.transcript_commands([str(folder)], "2026-12-01", "2026-12-31"))
    settings = tmp_path / "s.json"
    settings.write_text(json.dumps({"permissions": {}}), encoding="utf-8")
    profiles = tmp_path / "profiles.yaml"
    profiles.write_text("version: 1\nunknown: ask\nrepositories: []\n", encoding="utf-8")
    args = ["--old-gate", str(HOOKS), "--new-gate", str(HOOKS), "--settings", str(settings)]
    args += ["--profiles", str(profiles), "--transcripts", str(folder), "--all-commands"]
    # Per command: the subagent's kubectl and the rm are denied, the main session's passes
    gate = [rp.worker_env(tmp_path / "w", "")]
    verdicts = [d["verdict"] for d in rp.run_gate(HOOKS, profiles, items, gate[0])]
    assert verdicts == [None, None, "deny", "deny"]
    assert rp.main(args) == 0
    assert "commands: 4\nask: before 0, after 0\ndeny: before 2, after 2" in capsys.readouterr().out


def test_report_groups_changes() -> None:
    """Counts, changed verdicts by direction, and rules that still hold."""
    items = [{"command": c} for c in ("a", "b", "c")]
    before: list[rp.Decided] = [("ask", "rule `x`"), ("deny", "rule `y`"), (None, "")]
    after: list[rp.Decided] = [(None, ""), ("deny", "gate y"), ("ask", "gate z")]
    text = rp.report(items, before, after)
    assert "ask: before 1, after 1" in text
    assert "looser: ask -> None (1)\n  a\n      (rule `x`)" in text
    assert "stricter: None -> ask (1)\n  c\n      (gate z)" in text
    assert "1x deny: rule `y` -> gate y" in text


def test_main_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A replay of one gate against itself keeps its verdicts and the kept rules'."""
    write_transcript(tmp_path / "projects")
    settings = tmp_path / "s.json"
    settings.write_text(
        json.dumps({"permissions": {"ask": ["Bash(git clone *-qu*)", "Bash(git log *)"]}}),
        encoding="utf-8",
    )
    profiles = tmp_path / "profiles.yaml"
    profiles.write_text(
        "version: 1\nunknown: ask\nrepositories:\n  - match: you/*\n    profile: owner-sole\n",
        encoding="utf-8",
    )
    args = ["--old-gate", str(HOOKS), "--new-gate", str(HOOKS), "--settings", str(settings)]
    args += ["--profiles", str(profiles), "--transcripts", str(tmp_path / "projects")]
    args += ["--since", "2026-11-29", "--keep", "git log *"]
    assert rp.main(args) == 0
    out = capsys.readouterr().out
    # The gate denies the clone either way; the kept rule still asks for the log
    assert "commands: 2\nask: before 1, after 1\ndeny: before 1, after 1" in out
    assert "1x ask: rule `git log *` -> rule `git log *`" in out
    assert "asks by the text rules before: 1; new in the gate: 0" in out


def test_main_needs_both_gates(tmp_path: Path) -> None:
    """Without the gates and the settings, the tool stops with a usage error."""
    with pytest.raises(SystemExit):
        rp.main(["--profiles", str(tmp_path / "p.yaml")])
