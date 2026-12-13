"""Pointers from the global rules to the kit files that hold their procedures.

``rules/global.md`` keeps one-line pointers such as the kit's `docs/rules.md` ("Board sweeps")
or the kit's implement-issue skill. A pointer whose file or heading is gone leaves a rule
unreachable, so every pointer must resolve: the path exists (relative to the repository root),
and the file has a Markdown heading with the quoted section name.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
RULES = ROOT / "rules" / "global.md"

#: A kit-relative path in backticks, optionally followed by a quoted section name in parentheses
#: (straight or typographic quotes).
_PATH_POINTER = re.compile(
    r"the kit's `(?P<path>[\w./-]+)`(?: \([\"\u201c](?P<section>[^\"\u201d]+)[\"\u201d]\))?"
)
#: A path pointer followed by a parenthesis or a "section" word in any form.
_ANY_SECTION = re.compile(r"the kit's `(?P<path>[\w./-]+)`,?\s*(?:section\s*)?\(")
#: A skill named in prose, with or without "the kit's"; skill names have a hyphen.
_SKILL_POINTER = re.compile(r"the (?:kit's )?(?P<skill>[a-z]+(?:-[a-z]+)+) skill")
#: A reviewer agent named in backticks.
_AGENT_NAME = re.compile(r"`(?P<agent>[a-z]+(?:-[a-z]+)*-reviewer)`")
_HEADING = re.compile(r"^#{1,6}\s+(?P<title>.+?)\s*#*\s*$", re.MULTILINE)


def path_pointers(text: str) -> list[tuple[str, str | None]]:
    """List the path pointers of a rules text.

    Args:
        text: The rules text.

    Returns:
        Each pointer's kit-relative path and its section name, or None without one, in order.
    """
    return [(m["path"], m["section"]) for m in _PATH_POINTER.finditer(text)]


def skill_pointers(text: str) -> list[str]:
    """List the skills a rules text points to.

    Args:
        text: The rules text.

    Returns:
        The skill names, without duplicates, in order of first mention.
    """
    return list(dict.fromkeys(m["skill"] for m in _SKILL_POINTER.finditer(text)))


def malformed_pointers(text: str) -> list[str]:
    """List path pointers that name a section in a form the parser doesn't read.

    Args:
        text: The rules text.

    Returns:
        The paths of pointers followed by a section that isn't parsed, in order.
    """
    parsed = {m.start() for m in _PATH_POINTER.finditer(text) if m["section"] is not None}
    return [m["path"] for m in _ANY_SECTION.finditer(text) if m.start() not in parsed]


def agent_names(text: str) -> list[str]:
    """List the reviewer agents a rules text names.

    Args:
        text: The rules text.

    Returns:
        The agent names, without duplicates, in order of first mention.
    """
    return list(dict.fromkeys(m["agent"] for m in _AGENT_NAME.finditer(text)))


def headings(text: str) -> set[str]:
    """Collect the Markdown heading titles of a text.

    Args:
        text: A Markdown text.

    Returns:
        The heading titles.
    """
    return {m["title"] for m in _HEADING.finditer(text)}


TEXT = RULES.read_text(encoding="utf-8")


def test_rules_have_pointers() -> None:
    """The rules point to kit files and skills, so the tests below check something."""
    assert path_pointers(TEXT)
    assert skill_pointers(TEXT)


@pytest.mark.parametrize(("path", "section"), path_pointers(TEXT))
def test_path_pointer_resolves(path: str, section: str | None) -> None:
    """Each path pointer names an existing kit file and, if given, one of its headings."""
    target = ROOT / path
    assert target.is_file(), f"rules/global.md points to missing {path}"
    if section is not None:
        assert section in headings(target.read_text(encoding="utf-8")), (
            f'rules/global.md points to "{section}" in {path}, which has no such heading'
        )


@pytest.mark.parametrize("skill", skill_pointers(TEXT))
def test_skill_pointer_resolves(skill: str) -> None:
    """Each skill pointer names a skill of the kit."""
    assert (ROOT / "skills" / skill / "SKILL.md").is_file(), (
        f"rules/global.md points to the missing {skill} skill"
    )


def test_pointer_parsing() -> None:
    """Paths with and without a section, skills and headings are parsed as written."""
    text = (
        "See the kit's `docs/a.md` (\"Part one\") and the kit's `b.md`; "
        "the kit's x-y skill, the kit's x-y skill again."
    )
    assert path_pointers(text) == [("docs/a.md", "Part one"), ("b.md", None)]
    assert skill_pointers(text) == ["x-y"]
    assert headings("# Title\n\ntext\n## Part one ##\n") == {"Title", "Part one"}


def test_pointer_parsing_other_forms() -> None:
    """Typographic quotes count as a section; other section forms are flagged."""
    text = (
        "the kit's `docs/a.md` (“Part one”), the kit's `b.md`, section (\"Nope\"), "
        "the implement-issue skill and the same skill."
    )
    assert path_pointers(text)[0] == ("docs/a.md", "Part one")
    assert malformed_pointers(text) == ["b.md"]
    assert skill_pointers(text) == ["implement-issue"]


def test_no_malformed_pointers() -> None:
    """Every section a pointer names is written in the parsed form, so it gets checked."""
    assert malformed_pointers(TEXT) == []


@pytest.mark.parametrize("agent", agent_names(TEXT))
def test_agent_names_resolve(agent: str) -> None:
    """Each reviewer agent the rules name is an agent of the kit."""
    assert (ROOT / "agents" / f"{agent}.md").is_file(), (
        f"rules/global.md names the missing {agent} agent"
    )
