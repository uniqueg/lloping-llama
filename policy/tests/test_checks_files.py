"""Tests of the check types that read files (ported from the reconciler)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import ORG, FakeRunner, default_branch, make_ctx

from repo_policy.checks import (
    check_dependabot,
    check_dockerignore,
    check_file,
    check_workflow,
)
from repo_policy.checks.contents import _community_matches
from repo_policy.gh import Gh, GhError

FULL = f"{ORG}/alpha"
TREE = f"repos/{FULL}/git/trees/dev?recursive=1"

GOOD_CI: dict[str, Any] = {
    "name": "CI",
    "on": {"push": {"branches": ["dev"]}, "pull_request": None},
    "jobs": {
        "lint": {"name": "Lint"},
        "test-lowest": {"name": "Test"},
        "passed": {
            "name": "CI passed",
            "if": "${{ always() }}",
            "needs": ["lint", "test-lowest"],
            "steps": [{"uses": f"{ORG}/.github/actions/gate@abc # v1"}],
        },
    },
}

CI: dict[str, Any] = {
    "type": "workflow",
    "path": ".github/workflows/ci.yml",
    "name": "CI",
    "forbid_paths_filters": True,
    "job_id_pattern": "[a-z][a-z0-9]*(-[a-z0-9]+)?",
    "gate": {
        "job_id": "passed",
        "name": "CI passed",
        "if": "always()",
        "action": f"{ORG}/.github/actions/gate",
    },
}

DEPENDABOT: dict[str, Any] = {
    "type": "dependabot",
    "path": ".github/dependabot.yml",
    "labels": ["type: dependencies"],
    "forbid_keys": ["target-branch"],
    "ecosystems": [
        {"accept": ["github-actions"], "marker": r"^\.github/workflows/"},
        {"accept": ["uv", "pip"], "marker": r"(^|/)pyproject\.toml$"},
    ],
}

DEPENDABOT_OK = {
    "version": 2,
    "updates": [
        {"package-ecosystem": "github-actions", "directory": "/", "labels": ["type: dependencies"]},
        {"package-ecosystem": "pip", "directory": "/", "labels": ["type: dependencies"]},
    ],
}

DOCKERIGNORE: dict[str, Any] = {
    "type": "dockerignore",
    "dockerfile": r"(^|/)Dockerfile$",
    "required_any": [[".env*"], [".env", ".env.*"]],
}


@pytest.fixture(autouse=True)
def _default_branch(runner: FakeRunner) -> None:
    """Give repository ``alpha`` the default branch ``dev``.

    Args:
        runner: The fake runner.
    """
    default_branch(runner, "dev")


def _tree(runner: FakeRunner, *paths: str) -> None:
    """Answer the tree request with these files (plus one directory).

    Args:
        runner: The fake runner.
        paths: The file paths.
    """
    entries = [{"path": path, "type": "blob"} for path in paths]
    runner.json(TREE, {"tree": [*entries, {"path": "dir", "type": "tree"}]})


def _file(runner: FakeRunner, path: str, text: str) -> None:
    """Answer a file request of the repository.

    Args:
        runner: The fake runner.
        path: The file path.
        text: The content.
    """
    runner.raw(FULL, path, "dev", text)


def _gaps(gh: Gh, check: dict[str, Any]) -> list[str]:
    """Run the check of this type on repository ``alpha``.

    Args:
        gh: The client.
        check: The check.

    Returns:
        The gaps.
    """
    ctx, item = make_ctx(gh, check)
    function = {
        "file": check_file,
        "workflow": check_workflow,
        "dependabot": check_dependabot,
        "dockerignore": check_dockerignore,
    }[check["type"]]
    return function(ctx, item)


# file


def test_file_content(gh: Gh, runner: FakeRunner) -> None:
    """Presence, regexes and YAML keys are checked."""
    _file(runner, "CITATION.cff", "cff-version: 1.2.0\ntitle: x\nversion: 0.0.0\nauthors: []\n")
    check = {
        "type": "file",
        "path": "CITATION.cff",
        "regex": "^date-released:",
        "forbid_regex": r"^version: 0\.0\.0$",
        "yaml_has": ["title", "version", "authors", "date-released"],
    }
    assert _gaps(gh, check) == [
        "`CITATION.cff`: no match for `^date-released:`",
        r"`CITATION.cff`: matches `^version: 0\.0\.0$`",
        "`CITATION.cff`: missing or empty authors, date-released",
    ]
    _file(runner, "CITATION.cff", "- a\n")
    assert _gaps(gh, {"type": "file", "path": "CITATION.cff", "yaml_has": ["title"]}) == [
        "`CITATION.cff`: not a YAML mapping"
    ]
    assert _gaps(gh, {"type": "file", "path": "CITATION.cff"}) == []


def test_file_presence(gh: Gh, runner: FakeRunner) -> None:
    """Missing files, and files that must be absent, are gaps."""
    assert _gaps(gh, {"type": "file", "path": "LICENSE"}) == ["`LICENSE` missing"]
    _tree(runner, "README.md")
    assert _gaps(gh, {"type": "file", "path": "LICENSE", "exists": False}) == []
    _file(runner, ".env", "x")
    assert _gaps(gh, {"type": "file", "path": ".env", "exists": False}) == [
        "`.env` present (want absent)"
    ]


def test_file_absent_github_match(gh: Gh, runner: FakeRunner) -> None:
    """Community files where GitHub finds them are gaps."""
    _tree(
        runner,
        "README.md",
        "docs/contributing.md",
        ".github/ISSUE_TEMPLATE/bug.yml",
        "src/CONTRIBUTING",
    )
    check = {"type": "file", "absent_github_match": ["CONTRIBUTING", "ISSUE_TEMPLATE"]}
    assert _gaps(gh, check) == [
        "files that override the org defaults: docs/contributing.md, .github/ISSUE_TEMPLATE/bug.yml"
    ]
    _tree(runner, "README.md")
    assert _gaps(gh, check) == []
    assert _gaps(gh, dict(check, path="README.md")) == ["`README.md` missing"]


def test_community_matches() -> None:
    """Root, docs/ and .github/ files and folders match, case-insensitively."""
    tree = [
        "CODE_OF_CONDUCT.md",
        "ISSUE_TEMPLATE/a.md",
        "docs/PULL_REQUEST_TEMPLATE/x.md",
        "deep/docs/CONTRIBUTING.md",
        "issue_template",
    ]
    assert _community_matches(
        tree, ["code_of_conduct", "ISSUE_TEMPLATE", "pull_request_template"]
    ) == [
        "CODE_OF_CONDUCT.md",
        "ISSUE_TEMPLATE/a.md",
        "docs/PULL_REQUEST_TEMPLATE/x.md",
        "issue_template",
    ]


# workflow


def _ci(runner: FakeRunner, data: Any) -> None:  # noqa: ANN401
    """Answer the CI workflow request.

    Args:
        runner: The fake runner.
        data: The workflow.
    """
    _file(runner, ".github/workflows/ci.yml", yaml.safe_dump(data))


def test_ci_aligned(gh: Gh, runner: FakeRunner) -> None:
    """The reference workflow has no gap."""
    _ci(runner, GOOD_CI)
    assert _gaps(gh, CI) == []


def test_ci_on_as_boolean_key(gh: Gh, runner: FakeRunner) -> None:
    """``on`` read as the YAML 1.1 boolean still finds ``paths`` filters."""
    text = (
        "name: CI\non:\n  push:\n    paths: [src/**]\njobs:\n"
        "  passed:\n    name: CI passed\n    if: always()\n"
        "    steps:\n      - uses: example-org/.github/actions/gate@v1\n"
    )
    _file(runner, ".github/workflows/ci.yml", text)
    assert _gaps(gh, CI) == ["`paths` filters on push (want none)"]


def test_ci_missing(gh: Gh) -> None:
    """A missing workflow is a gap."""
    assert _gaps(gh, CI) == ["`.github/workflows/ci.yml` missing"]


@pytest.mark.parametrize("text", ["a: [", "[]"])
def test_ci_invalid(gh: Gh, runner: FakeRunner, text: str) -> None:
    """Unparseable or non-mapping YAML is a gap."""
    _file(runner, ".github/workflows/ci.yml", text)
    assert _gaps(gh, CI) == ["`.github/workflows/ci.yml`: invalid YAML"]


def test_ci_without_jobs(gh: Gh, runner: FakeRunner) -> None:
    """A workflow without jobs lacks the gate; a missing name is a gap."""
    _ci(runner, {"on": "push", "jobs": "none"})
    assert _gaps(gh, CI) == ['workflow name null (want "CI")', "gate job `passed` missing"]


def test_ci_drift(gh: Gh, runner: FakeRunner) -> None:
    """Name, filters, job IDs and every gate property are checked."""
    _ci(
        runner,
        {
            "name": "Build",
            "on": {"pull_request": {"paths-ignore": ["docs/**"]}, "push": None},
            "jobs": {
                "Lint_It": {},
                "run-all-tests": {},
                "passed": {
                    "name": "Gate",
                    "if": "success()",
                    "needs": "Lint_It",
                    "steps": [{"uses": "other/gate@v1"}, {"run": "true"}, "x"],
                },
            },
        },
    )
    assert _gaps(gh, CI) == [
        'workflow name "Build" (want "CI")',
        "`paths` filters on pull_request (want none)",
        "job IDs not matching `[a-z][a-z0-9]*(-[a-z0-9]+)?`: Lint_It, run-all-tests",
        'gate name "Gate" (want "CI passed")',
        'gate `if` "success()" (want "always()")',
        "gate doesn't need run-all-tests",
        f"gate uses other/gate (want `{ORG}/.github/actions/gate`)",
    ]


def test_ci_gate_without_steps(gh: Gh, runner: FakeRunner) -> None:
    """A gate without steps uses no action."""
    data = copy.deepcopy(GOOD_CI)
    del data["jobs"]["passed"]["steps"]
    _ci(runner, data)
    assert _gaps(gh, CI) == [f"gate uses no action (want `{ORG}/.github/actions/gate`)"]


def test_ci_minimal_check(gh: Gh, runner: FakeRunner) -> None:
    """Only the parameters given are checked."""
    data = copy.deepcopy(GOOD_CI)
    data["on"]["push"]["paths"] = ["src/**"]
    data["name"] = "Other"
    _ci(runner, data)
    check = {"type": "workflow", "path": CI["path"], "gate": {"job_id": "passed"}}
    assert _gaps(gh, check) == []


# dependabot


def test_dependabot_aligned(gh: Gh, runner: FakeRunner) -> None:
    """A file with the right labels and ecosystems has no gap."""
    _tree(runner, ".github/workflows/ci.yml", "pyproject.toml")
    _file(runner, ".github/dependabot.yml", yaml.safe_dump(DEPENDABOT_OK))
    assert _gaps(gh, DEPENDABOT) == []


def test_dependabot_missing(gh: Gh, runner: FakeRunner) -> None:
    """A missing file is a gap; the other spelling is named."""
    _tree(runner, "README.md")
    assert _gaps(gh, DEPENDABOT) == ["`.github/dependabot.yml` missing"]
    _tree(runner, ".github/dependabot.yaml")
    assert _gaps(gh, DEPENDABOT) == [
        "`.github/dependabot.yml` missing (only `.github/dependabot.yaml`)"
    ]
    _tree(runner, ".github/dependabot.yml")
    check = dict(DEPENDABOT, path=".github/dependabot.yaml")
    assert _gaps(gh, check) == ["`.github/dependabot.yaml` missing (only `.github/dependabot.yml`)"]


@pytest.mark.parametrize("text", ["a: [", "[]"])
def test_dependabot_invalid(gh: Gh, runner: FakeRunner, text: str) -> None:
    """Unparseable or non-mapping YAML is a gap."""
    _file(runner, ".github/dependabot.yml", text)
    assert _gaps(gh, DEPENDABOT) == ["`.github/dependabot.yml`: invalid YAML"]


def test_dependabot_drift(gh: Gh, runner: FakeRunner) -> None:
    """Wrong labels, forbidden keys and missing ecosystems are reported."""
    _tree(runner, ".github/workflows/ci.yml", "sub/pyproject.toml")
    _file(
        runner,
        ".github/dependabot.yml",
        yaml.safe_dump(
            {
                "updates": [
                    {"package-ecosystem": "github-actions", "target-branch": "dev"},
                    {"package-ecosystem": ["uv"], "labels": ["type: dependencies"]},
                    "not a mapping",
                ]
            }
        ),
    )
    assert _gaps(gh, DEPENDABOT) == [
        'entries with other labels: github-actions / (want ["type: dependencies"])',
        "entries with forbidden keys: github-actions /: target-branch",
        "ecosystems in use without an entry: uv/pip",
    ]


def test_dependabot_without_updates(gh: Gh, runner: FakeRunner) -> None:
    """A file without updates and a repo without markers has no gap."""
    _tree(runner, "README.md")
    _file(runner, ".github/dependabot.yml", "version: 2\n")
    assert _gaps(gh, DEPENDABOT) == []
    assert _gaps(gh, {"type": "dependabot", "path": ".github/dependabot.yml"}) == []


# dockerignore


def test_dockerignore_no_dockerfile(gh: Gh, runner: FakeRunner) -> None:
    """Repos without a Dockerfile have no gap."""
    _tree(runner, "README.md")
    assert _gaps(gh, DOCKERIGNORE) == []


def test_dockerignore_root(gh: Gh, runner: FakeRunner) -> None:
    """A root ``.dockerignore`` with ``.env*`` covers every Dockerfile."""
    _tree(runner, "Dockerfile", "sub/Dockerfile", ".dockerignore")
    _file(runner, ".dockerignore", "# secrets\n.env*\n!.env.example\n")
    assert _gaps(gh, DOCKERIGNORE) == []


def test_dockerignore_split_patterns(gh: Gh, runner: FakeRunner) -> None:
    """``.env`` plus ``.env.*`` next to the Dockerfile also counts."""
    _tree(runner, "app/Dockerfile", "app/.dockerignore")
    _file(runner, "app/.dockerignore", ".env\n.env.*\n")
    assert _gaps(gh, DOCKERIGNORE) == []


def test_dockerignore_parent_directory(gh: Gh, runner: FakeRunner) -> None:
    """A ``.dockerignore`` in a parent directory (the context) counts."""
    _tree(runner, "pkg/sub/image/Dockerfile", "pkg/.dockerignore")
    _file(runner, "pkg/.dockerignore", ".env*\n")
    assert _gaps(gh, DOCKERIGNORE) == []


def test_dockerignore_specific_file(gh: Gh, runner: FakeRunner) -> None:
    """``<Dockerfile>.dockerignore`` counts and replaces the context's file."""
    _tree(runner, "Dockerfile", "Dockerfile.dockerignore")
    _file(runner, "Dockerfile.dockerignore", ".env*\n")
    assert _gaps(gh, DOCKERIGNORE) == []
    _tree(runner, "Dockerfile", "Dockerfile.dockerignore", ".dockerignore")
    _file(runner, "Dockerfile.dockerignore", "node_modules\n")
    _file(runner, ".dockerignore", ".env*\n")
    [gap] = _gaps(gh, DOCKERIGNORE)
    assert gap.startswith("`.dockerignore` doesn't exclude `.env*` for Dockerfile (want")


@pytest.mark.parametrize(
    ("text", "covered"),
    [
        ("/.env*\n", True),
        (".env*\n!.env.example\n!**/.env.example\n", True),
        (".env*\n!.env\n", False),
        (".env*\n!config/.env.production\n", False),
        (".env*\n!.e*\n", False),
        (".env*\n!*.local\n", False),
        (".env*\n!src/\n", True),
    ],
)
def test_dockerignore_slash_and_negations(
    gh: Gh, runner: FakeRunner, text: str, covered: bool
) -> None:
    """A leading slash is equivalent; re-including ``.env`` files fails."""
    _tree(runner, "Dockerfile", ".dockerignore")
    _file(runner, ".dockerignore", text)
    assert (_gaps(gh, DOCKERIGNORE) == []) is covered


def test_dockerignore_drift(gh: Gh, runner: FakeRunner) -> None:
    """Dockerfiles without a covering ignore file are reported."""
    _tree(runner, "Dockerfile", "web/Dockerfile", ".dockerignore")
    _file(runner, ".dockerignore", ".env\nnode_modules\n")
    assert _gaps(gh, DOCKERIGNORE) == [
        "`.dockerignore` doesn't exclude `.env*` for Dockerfile, web/Dockerfile "
        "(want `.env*` or `.env` + `.env.*`)"
    ]


def test_dockerignore_listed_but_unreadable(gh: Gh, runner: FakeRunner) -> None:
    """A tree entry whose content can't be fetched counts as empty."""
    _tree(runner, "Dockerfile", ".dockerignore")
    assert len(_gaps(gh, DOCKERIGNORE)) == 1


def test_workflow_without_gate(gh: Gh, runner: FakeRunner) -> None:
    """Job IDs are checked without a gate; long lists are shortened."""
    jobs: dict[str, Any] = {f"Job{i}": {} for i in range(10)}
    _ci(runner, {"name": "CI", "on": "push", "jobs": jobs})
    check = {"type": "workflow", "path": CI["path"], "job_id_pattern": "[a-z]+"}
    assert _gaps(gh, check) == [
        "job IDs not matching `[a-z]+`: Job0, Job1, Job2, Job3, Job4, Job5, Job6, Job7 (+2 more)"
    ]


def test_truncated_tree(gh: Gh, runner: FakeRunner) -> None:
    """A tree the API truncated fails the check rather than hiding files."""
    runner.json(TREE, {"truncated": True, "tree": []})
    with pytest.raises(GhError, match="truncated"):
        _gaps(gh, DOCKERIGNORE)


def test_file_absent_tracked_unreadable(tmp_path: Path) -> None:
    """A tracked file that can't be read still counts as present."""
    from test_status_diff import git

    from repo_policy.files import LocalFiles

    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / ".env").symlink_to(tmp_path.parent / "secrets.env")
    git(tmp_path, "add", ".env")
    ctx, item = make_ctx(Gh(runner=FakeRunner()), {"type": "file", "path": ".env", "exists": False})
    ctx.files = LocalFiles(tmp_path)
    assert check_file(ctx, item) == ["`.env` present (want absent)"]
