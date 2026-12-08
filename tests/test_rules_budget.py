"""Character budgets of the rule files that every session loads.

Users import ``rules/global.md`` into every Claude Code session, so its size costs tokens in
every session and counts towards Claude Code's limit for instruction files. The budget keeps it
small: procedures that only one workflow needs belong in the skill, agent or docs page that runs
them, with a one-line pointer in the rules (see ``docs/rules.md``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

#: Character budgets of files that every session loads, relative to the repository root.
BUDGETS: dict[str, int] = {
    "rules/global.md": 26_000,
}


def over_budget(path: Path, budget: int, label: str) -> str | None:
    """Check a file against its character budget.

    Args:
        path: The file.
        budget: The most characters it may have.
        label: The file's name in the message.

    Returns:
        A message saying what to do if the file has more characters than its budget, else None.
    """
    size = len(path.read_text(encoding="utf-8"))
    if size <= budget:
        return None
    return (
        f"{label}: {size} characters, over its budget of {budget}. Every session loads it: "
        "move procedures that only one workflow needs into the skill, agent or docs page that "
        "runs them and leave a one-line pointer (docs/rules.md lists where they live), rather "
        "than raising the budget"
    )


@pytest.mark.parametrize(("name", "budget"), sorted(BUDGETS.items()))
def test_rule_files_within_budget(name: str, budget: int) -> None:
    """Each budgeted rule file stays within its character budget."""
    message = over_budget(ROOT / name, budget, name)
    assert message is None, message


def test_over_budget_counts_characters_not_bytes(tmp_path: Path) -> None:
    """Multi-byte characters count once, so a file at its budget passes."""
    path = tmp_path / "rules.md"
    path.write_text("é" * 10, encoding="utf-8")
    assert over_budget(path, 10, "rules.md") is None


def test_over_budget_message(tmp_path: Path) -> None:
    """A file over its budget gets a message with its size and what to do."""
    path = tmp_path / "rules.md"
    path.write_text("x" * 11, encoding="utf-8")
    message = over_budget(path, 10, "rules.md")
    assert message is not None
    assert message.startswith("rules.md: 11 characters, over its budget of 10.")
    assert "move procedures" in message
