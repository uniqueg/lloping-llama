"""Shared test helpers: a fake ``gh`` runner, recorded responses and spec builders."""

from __future__ import annotations

import copy
import datetime
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from repo_policy.checks import Context
from repo_policy.files import ApiFiles
from repo_policy.gh import Gh
from repo_policy.spec import Item, RepoEntry, Spec, SpecSource, parse

ORG = "example-org"
TODAY = datetime.date(2026, 12, 1)
HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
EXAMPLES = HERE.parent / "examples"
SAMPLE_SPEC = EXAMPLES / "repo-policy.yaml"
SAMPLE_DECISIONS = EXAMPLES / "decisions.yaml"


class FakeRunner:
    """Stand-in for :func:`subprocess.run` that answers ``gh api`` calls.

    Attributes:
        routes: Responses by API path: ``(returncode, stdout, stderr)``.
        calls: The argument lists of all calls.
    """

    def __init__(self) -> None:
        """Initialize an empty route table."""
        self.routes: dict[str, tuple[int, str, str]] = {}
        self.calls: list[list[str]] = []

    def json(self, path: str, data: Any) -> None:  # noqa: ANN401 (any JSON)
        """Answer ``path`` with JSON.

        Args:
            path: The API path.
            data: The response.
        """
        self.routes[path] = (0, json.dumps(data), "")

    def pages(self, path: str, *pages: Any) -> None:  # noqa: ANN401 (any JSON)
        """Answer a paginated ``path`` as ``--slurp`` does.

        Args:
            path: The API path.
            pages: The pages of the response.
        """
        self.routes[path] = (0, json.dumps(list(pages)), "")

    def raw(self, repo: str, path: str, ref: str, text: str) -> None:
        """Answer a raw file request.

        Args:
            repo: The repository.
            path: The file path.
            ref: The ref.
            text: The file content.
        """
        self.routes[f"repos/{repo}/contents/{path}?ref={ref}"] = (0, text, "")

    def error(self, path: str, stderr: str = "gh: Not Found (HTTP 404)") -> None:
        """Make ``path`` fail.

        Args:
            path: The API path.
            stderr: The error output of ``gh``.
        """
        self.routes[path] = (1, "", stderr)

    def load(self, name: str) -> None:
        """Add the recorded responses of one fixture file.

        A fixture maps API paths to ``{"json": ...}``, ``{"pages": [...]}``,
        ``{"raw": "..."}`` or ``{"error": "..."}``.

        Args:
            name: The file name in ``tests/fixtures/github/``.
        """
        data = json.loads((FIXTURES / "github" / name).read_text(encoding="utf-8"))
        for path, response in data.items():
            if path.startswith("//"):
                continue  # a comment
            if "json" in response:
                self.json(path, response["json"])
            elif "pages" in response:
                self.pages(path, *response["pages"])
            elif "raw" in response:
                self.routes[path] = (0, response["raw"], "")
            else:
                self.error(path, response["error"])

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401
        """Answer one call; unknown paths are HTTP 404.

        Args:
            args: The command.
            kwargs: Options of :func:`subprocess.run`.

        Returns:
            The completed process.
        """
        assert args[:4] == ["gh", "api", "--method", "GET"]
        assert kwargs == {"capture_output": True, "text": True, "check": False, "timeout": 120}
        self.calls.append(args)
        code, out, err = self.routes.get(args[-1], (1, "", "gh: Not Found (HTTP 404)"))
        return subprocess.CompletedProcess(args, code, out, err)


@pytest.fixture
def runner() -> FakeRunner:
    """Return an empty fake runner.

    Returns:
        The runner.
    """
    return FakeRunner()


@pytest.fixture
def gh(runner: FakeRunner) -> Gh:
    """Return a client that uses the fake runner.

    Args:
        runner: The fake runner.

    Returns:
        The client.
    """
    return Gh(runner=runner)


BASE_ITEM: dict[str, Any] = {
    "id": "x.item",
    "title": "An item",
    "applies": {"status": "prototype"},
    "tier": "public",
    "check": {"type": "file", "path": "README.md"},
    "fix": {"class": "agent-pr", "lane": "light"},
    "release_blocking": False,
    "visibility": "public",
}

BASE_SPEC: dict[str, Any] = {
    "version": 1,
    "org": ORG,
    "lifecycle": ["prototype", "testbed", "production"],
    "kinds": ["python", "image"],
    "repos": {"alpha": {"status": "production", "kinds": ["python"]}},
    "items": [BASE_ITEM],
}


def spec_data(**changes: Any) -> dict[str, Any]:  # noqa: ANN401
    """Return a fresh minimal spec with top-level keys replaced.

    Args:
        changes: Top-level keys to replace.

    Returns:
        The spec data.
    """
    data = copy.deepcopy(BASE_SPEC)
    data.update(copy.deepcopy(changes))
    return data


def item_data(**changes: Any) -> dict[str, Any]:  # noqa: ANN401
    """Return a fresh item with keys replaced.

    Args:
        changes: Keys to replace.

    Returns:
        The item data.
    """
    data = copy.deepcopy(BASE_ITEM)
    data.update(copy.deepcopy(changes))
    return data


#: Where :func:`serve_decisions` puts the decision records.
DECISIONS = f"gh:{ORG}/records/decisions.yaml"


def decision_data(**changes: Any) -> dict[str, Any]:  # noqa: ANN401
    """Return a decision that excepts ``alpha`` from ``release.workflow``.

    Args:
        changes: Fields to replace.

    Returns:
        The decision record.
    """
    return {
        "question": "Is alpha excepted from release.workflow?",
        "repos": ["alpha"],
        "items": ["release.workflow"],
        "approved": True,
        "by": "alice",
        "date": "2026-11-20",
        "expires": "2027-01-15",
        **changes,
    }


def serve_decisions(runner: FakeRunner, records: dict[str, Any]) -> None:
    """Answer the requests for the decision records at :data:`DECISIONS`.

    Args:
        runner: The fake runner.
        records: The decisions, by ID.
    """
    runner.json(f"repos/{ORG}/records", {"private": True, "default_branch": "main"})
    text = json.dumps({"version": 1, "decisions": records})  # JSON is YAML
    runner.raw(f"{ORG}/records", "decisions.yaml", "main", text)


def make_spec(data: dict[str, Any], source: SpecSource | None = None) -> Spec:
    """Parse spec data as of :data:`TODAY`.

    Args:
        data: The spec data.
        source: The source (default: a local file in the examples folder).

    Returns:
        The spec.
    """
    return parse(data, source or SpecSource("test", path=SAMPLE_SPEC), TODAY)


def make_ctx(
    gh: Gh,
    check: dict[str, Any],
    repo: dict[str, Any] | None = None,
    item_id: str = "x.item",
    tier: str = "public",
) -> tuple[Context, Item]:
    """Build the context of repository ``alpha`` and an item with this check.

    Args:
        gh: The client.
        check: The item's check.
        repo: The spec entry of ``alpha`` (default: production, python).
        item_id: The item ID.
        tier: The item's tier.

    Returns:
        The context and the item.
    """
    repos = {"alpha": repo or {"status": "production", "kinds": ["python"]}}
    spec = make_spec(spec_data(repos=repos, items=[item_data(id=item_id, check=check, tier=tier)]))
    entry: RepoEntry = spec.repos["alpha"]
    ctx: Context
    ctx = Context(
        gh=gh,
        spec=spec,
        entry=entry,
        full_name=f"{ORG}/alpha",
        files=ApiFiles(gh, f"{ORG}/alpha", lambda: ctx.default_branch),
        fetch=lambda url: {},
        today=TODAY,
    )
    return ctx, spec.items[0]


def default_branch(runner: FakeRunner, branch: str = "dev", **fields: Any) -> None:  # noqa: ANN401
    """Answer ``repos/example-org/alpha`` with a default branch and fields.

    Args:
        runner: The fake runner.
        branch: The default branch.
        fields: Further fields of the repository object.
    """
    runner.json(f"repos/{ORG}/alpha", {"name": "alpha", "default_branch": branch, **fields})


#: The recorded responses of the sample org, in ``tests/fixtures/github/``.
RECORDED = ("org.json", "app.json", "tool.json", "ui.json", "others.json")


def docs_fetch(url: str) -> dict[str, Any]:
    """Answer the docs API of the sample spec.

    Args:
        url: The URL.

    Returns:
        A project whose default branch is main.
    """
    assert url == "https://readthedocs.org/api/v3/projects/example-app/"
    return {"slug": "example-app", "default_branch": "main"}


@pytest.fixture
def recorded(runner: FakeRunner) -> FakeRunner:
    """Return a runner with the recorded responses of the sample org.

    Args:
        runner: The fake runner.

    Returns:
        The runner.
    """
    for name in RECORDED:
        runner.load(name)
    serve_decisions(runner, {})
    text = SAMPLE_DECISIONS.read_text(encoding="utf-8")
    runner.raw(f"{ORG}/records", "decisions.yaml", "main", text)
    return runner
