"""Tests that the ``workflow`` field of ``profiles.yaml`` changes no verdict.

``workflow: light | standard`` is for agents (``rules/global.md``, "Workflow
tiers"): it says how much process a pull request needs, never what may be
pushed or merged. Whatever its value, the gate answers as without it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import profile_gate as pg

Result = tuple[str, str] | None

#: Repository, and its entry without ``workflow`` (YAML flow mappings).
ENTRIES = {
    "you/sole": "profile: owner-sole",
    "you/guarded": "profile: owner-sole, merge_asks: {who: alice, paths: [hooks/]}",
    "example-org/blessed": "profile: owner-blessed-maintainer, maintainer: alice",
    "example-org/shared": "profile: owner-shared, co_owners: [bob]",
    "other-org/maintained": "profile: maintainer, owner: carol",
    "other-org/allowed": "profile: maintainer, owner: carol, allowed_actions: [merge]",
    "other-org/dev": "profile: developer, owner: carol",
    "upstream-org/tool": "profile: contributor",
}

#: Commands the gate judges by profile, and one it denies in every profile.
COMMANDS = (
    "gh pr merge 7 --squash --repo {repo}",
    "git push git@github.com:{repo}.git HEAD:feature",
    "git push git@github.com:{repo}.git HEAD:main",
    "git push --force git@github.com:{repo}.git HEAD:feature",
    "gh api -X PUT repos/{repo}/pulls/7/merge",
)

#: The two values, then wrong ones, which agents read as ``standard``.
VALUES = ("light", "standard", "Light", "none", "null", "true", "[light]", "{merge: allow}")


@pytest.fixture(autouse=True)
def guarded_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let every PR touch a guarded path, without calling gh.

    Args:
        monkeypatch: Pytest's monkeypatch.
    """
    monkeypatch.setattr(pg, "pr_files", lambda repo, pr: ["hooks/gate.py"])


def write_profiles(path: Path, form: str, workflow: str | None) -> Path:
    """Write a profiles file with the entries of this module.

    Args:
        path: Where to write it.
        form: ``repositories`` (a list) or ``repos`` (a mapping).
        workflow: The ``workflow`` value of every entry, or None to leave it out.

    Returns:
        The path.
    """
    extra = "" if workflow is None else f", workflow: {workflow}"
    lines = [
        f"  - {{match: {repo}, {entry}{extra}}}"
        if form == "repositories"
        else f"  {repo}: {{{entry}{extra}}}"
        for repo, entry in ENTRIES.items()
    ]
    path.write_text("\n".join(["version: 1", f"{form}:", *lines, ""]), encoding="utf-8")
    return path


def verdicts(tmp_path: Path, config: Path) -> dict[str, Result]:
    """Run every command for every repository through the gate.

    Args:
        tmp_path: The working directory.
        config: The profiles file.

    Returns:
        The verdict and the reason (None for no objection) by command.
    """
    results: dict[str, Result] = {}
    for command in (c.format(repo=repo) for repo in ENTRIES for c in COMMANDS):
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(tmp_path),
            "session_id": "s1",
        }
        out = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(config)})
        spec = json.loads(out)["hookSpecificOutput"] if out else None
        results[command] = spec and (spec["permissionDecision"], spec["permissionDecisionReason"])
    return results


@pytest.mark.parametrize("form", ["repositories", "repos"])
@pytest.mark.parametrize("workflow", VALUES)
def test_workflow_changes_no_verdict(tmp_path: Path, form: str, workflow: str) -> None:
    """The gate accepts any ``workflow`` value and answers as without the field."""
    # The same path for both runs: reasons may name the file
    path = tmp_path / "profiles.yaml"
    without = verdicts(tmp_path, write_profiles(path, form, None))
    assert {result[0] if result else None for result in without.values()} == {None, "ask", "deny"}
    assert verdicts(tmp_path, write_profiles(path, form, workflow)) == without
