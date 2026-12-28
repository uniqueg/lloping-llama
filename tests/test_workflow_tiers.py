"""The ``workflow`` setting is read where the workflow runs, and the template uses it as meant.

``rules/global.md`` ("Workflow tiers") says what ``workflow: light`` drops. The skills that follow
the coding workflow must read the setting, or they would run the dropped steps anyway.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent

#: Files that must name the setting: the rule, and the skills that follow the workflow.
READERS = [
    "rules/global.md",
    "skills/implement-issue/SKILL.md",
    "skills/software-engineer/SKILL.md",
]

#: Fields of an entry that name other people.
PEOPLE = {"maintainer", "co_owners", "owner"}


@pytest.mark.parametrize("name", READERS)
def test_setting_is_read(name: str) -> None:
    """The rule and the skills name the workflow tiers and the light setting."""
    text = (ROOT / name).read_text(encoding="utf-8").lower()
    assert "workflow tiers" in text
    assert "`workflow: light`" in text


def test_template_shows_light_for_a_sole_owner() -> None:
    """The overlay template has a light entry, only in owner-sole entries without other people."""
    path = ROOT / "templates" / "overlay" / "profiles.yaml"
    entries = yaml.safe_load(path.read_text(encoding="utf-8"))["repositories"]
    assert {e["workflow"] for e in entries if "workflow" in e} <= {"light", "standard"}
    light = [e for e in entries if e.get("workflow") == "light"]
    assert light
    for entry in light:
        assert entry["profile"] == "owner-sole"
        assert not PEOPLE & set(entry)
