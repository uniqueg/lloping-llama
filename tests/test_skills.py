"""The kit's skills: well-formed, listed in the docs, and generic.

Every folder in ``skills/`` with a ``SKILL.md`` is a skill. Each one must have front matter
whose ``name`` is the folder's name and a ``description``, be listed wherever the kit lists its
skills (so a new skill can't be forgotten in the docs), and name no personal paths: the kit is
public and generic, and what is yours (boards, project folders, hosts) belongs in the overlay,
which a skill refers to as "the overlay's ...".
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILLS = sorted(p.parent for p in (ROOT / "skills").glob("*/SKILL.md"))

#: Files that list every skill by name.
LISTINGS = ["skills/README.md", "docs/reference.md", "README.md"]

#: Personal paths a generic skill must not name: anything in a home folder except Claude
#: Code's own folder (``~/.claude/``) and the kit's notify config, absolute home paths
#: (Linux, macOS, Windows, root), session temp folders and claude.ai artifact links.
_PERSONAL = re.compile(
    r"(?:~|\$HOME|\$\{HOME\})/(?!\.claude/|\.config/claude-notify/)\S"
    r"|~[a-z][\w-]*/|/home/[a-z]|/Users/[A-Za-z]|/root/|[A-Za-z]:\\Users\\"
    r"|/tmp/claude-\d|claude\.ai/(?:public/)?artifacts?/"
)
#: A kit command named in a skill as ``bin/<name>``.
_BIN = re.compile(r"(?<![\w/.~-])bin/(?P<name>[a-z][\w-]*)")
#: Folders that hold no text to scan.
_SKIP = ("__pycache__",)


def front_matter(path: Path) -> dict[str, str]:
    """Read a SKILL.md's front matter.

    Args:
        path: The SKILL.md file.

    Returns:
        The parsed front matter, or an empty mapping if there is none.
    """
    text = path.read_text(encoding="utf-8")
    end = text.find("\n---\n", 4)
    if not text.startswith("---\n") or end < 0:
        return {}
    # Top-level "key: value" lines, as Claude Code reads them (descriptions may hold colons
    # that strict YAML rejects)
    return {
        m["key"]: m["value"].strip()
        for m in re.finditer(r"^(?P<key>[a-z][\w-]*):(?P<value>.*)$", text[4:end], re.MULTILINE)
    }


def personal_paths(text: str) -> list[str]:
    """List the personal paths in a text.

    Args:
        text: The text.

    Returns:
        The lines that name one, stripped.
    """
    return [line.strip() for line in text.splitlines() if _PERSONAL.search(line)]


def test_there_are_skills() -> None:
    """The glob finds the kit's skills."""
    assert len(SKILLS) >= 2


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.name)
def test_front_matter(skill: Path) -> None:
    """The front matter names the folder and describes when to use the skill."""
    data = front_matter(skill / "SKILL.md")
    assert data.get("name") == skill.name
    # A bare block marker (">" or "|") or empty quotes is no description
    assert data.get("description", "").strip(" >|\"'")


@pytest.mark.parametrize("listing", LISTINGS)
@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.name)
def test_listed(skill: Path, listing: str) -> None:
    """Every skill is named in every file that lists the skills."""
    text = (ROOT / listing).read_text(encoding="utf-8")
    assert re.search(rf"(?<![\w-]){re.escape(skill.name)}(?![\w-])", text), (
        f"{skill.name} is missing from {listing}"
    )


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.name)
def test_no_personal_paths(skill: Path) -> None:
    """A skill's files name no personal paths."""
    found = [
        f"{path.relative_to(ROOT)}: {line}"
        for path in sorted(skill.rglob("*"))
        if path.is_file() and not any(part in _SKIP for part in path.parts)
        for line in personal_paths(path.read_text(encoding="utf-8", errors="replace"))
    ]
    assert found == []


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.name)
def test_named_commands_exist(skill: Path) -> None:
    """Every ``bin/<name>`` a skill names is a file of the kit."""
    text = (skill / "SKILL.md").read_text(encoding="utf-8")
    missing = [m["name"] for m in _BIN.finditer(text) if not (ROOT / "bin" / m["name"]).is_file()]
    assert missing == []


@pytest.mark.parametrize(
    ("text", "hits"),
    [
        ("see ~/Work/shared/todo-store", 1),
        ("/home/alex/x and /Users/alex/y", 1),
        ("https://claude.ai/artifact/abc", 1),
        ("https://claude.ai/public/artifacts/abc", 1),
        ("~/.claude-personal/projects", 1),
        ("~/.config/gh-personal/hosts.yml", 1),
        ("~/.local/state/todo-results", 1),
        ("$HOME/Work/shared", 1),
        ("${HOME}/x", 1),
        ("~alex/notes", 1),
        ("/root/.kube", 1),
        ("/tmp/claude-1000/tasks", 1),  # noqa: S108 (a test string, not a file)
        ("C:\\Users\\alex", 1),
        ("~/.claude/CLAUDE.md and ~/.config/claude-notify/config", 0),
        ("the overlay's to-do board", 0),
        ("a ~ b, $HOME alone", 0),
    ],
)
def test_personal_path_pattern(text: str, hits: int) -> None:
    """The pattern flags home and artifact paths, but not tool configs."""
    assert len(personal_paths(text)) == hits


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("run `bin/claude-notify` or bin/agent-ledger", ["claude-notify", "agent-ledger"]),
        ("#!/usr/bin/env bash, ~/.local/bin/x, node_modules/.bin/y", []),
    ],
)
def test_bin_pattern(text: str, names: list[str]) -> None:
    """Only kit-relative ``bin/<name>`` mentions count as kit commands."""
    assert [m["name"] for m in _BIN.finditer(text)] == names


def test_front_matter_without_header(tmp_path: Path) -> None:
    """A file without front matter has none."""
    path = tmp_path / "SKILL.md"
    path.write_text("# No front matter\n", encoding="utf-8")
    assert front_matter(path) == {}
