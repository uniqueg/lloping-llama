"""Tests of the read-only clients."""

from __future__ import annotations

import io
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeRunner

from repo_policy import gh as gh_module
from repo_policy.gh import Gh, GhError, http_get_json

PACKAGE = Path(gh_module.__file__).parent


def test_json_and_empty_body(runner: FakeRunner, gh: Gh) -> None:
    """A JSON body is parsed; an empty body (HTTP 204) is None."""
    runner.json("a", {"x": 1})
    runner.routes["b"] = (0, "", "")
    assert gh.json("a") == {"x": 1}
    assert gh.json("b") is None
    assert runner.calls[0] == ["gh", "api", "--method", "GET", "a"]


def test_paginate(runner: FakeRunner, gh: Gh) -> None:
    """Pages of arrays and of wrapped lists are joined."""
    runner.pages("list", [1, 2], [3])
    runner.pages("wrapped", {"secrets": [{"name": "A"}]}, {"total_count": 1})
    assert gh.paginate("list") == [1, 2, 3]
    assert gh.paginate_key("wrapped", "secrets") == [{"name": "A"}]
    assert runner.calls[0][4:6] == ["--paginate", "--slurp"]


def test_errors(runner: FakeRunner, gh: Gh) -> None:
    """A failed call raises GhError with the status, if any."""
    runner.error("a", "gh: Forbidden (HTTP 403)\nmore")
    runner.routes["b"] = (1, "", "")
    with pytest.raises(GhError) as error:
        gh.json("a")
    assert (error.value.status, error.value.message) == (403, "gh: Forbidden (HTTP 403)")
    with pytest.raises(GhError) as error:
        gh.json("b")
    assert (error.value.status, error.value.message) == (None, "gh api failed")


def test_raw_file(runner: FakeRunner, gh: Gh) -> None:
    """A file is read raw; 404 is None; other errors raise."""
    runner.raw("o/r", "a.txt", "main", "text")
    runner.error("repos/o/r/contents/b.txt?ref=main", "gh: Server Error (HTTP 500)")
    assert gh.raw_file("o/r", "a.txt", "main") == "text"
    assert runner.calls[0][4:6] == ["-H", "Accept: application/vnd.github.raw"]
    assert gh.raw_file("o/r", "missing", "main") is None
    with pytest.raises(GhError):
        gh.raw_file("o/r", "b.txt", "main")


class _Response(io.BytesIO):
    """A urlopen response."""

    def __enter__(self) -> _Response:
        """Enter the context.

        Returns:
            The response.
        """
        return self

    def __exit__(self, *args: object) -> None:
        """Leave the context.

        Args:
            args: The exception, if any.
        """


def test_http_get_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """A public API is read with GET only."""
    seen: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, timeout: int) -> _Response:
        seen.append(request)
        return _Response(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert http_get_json("https://example.org/x") == {"ok": True}
    assert seen[0].get_method() == "GET"


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (urllib.error.HTTPError("u", 404, "nf", {}, None), 404),  # type: ignore[arg-type]
        (urllib.error.URLError("down"), None),
        (TimeoutError("slow"), None),
        (ConnectionResetError("reset"), None),
    ],
)
def test_http_get_json_errors(
    monkeypatch: pytest.MonkeyPatch, error: Exception, status: int | None
) -> None:
    """Failures become GhError."""

    def urlopen(request: urllib.request.Request, timeout: int) -> Any:  # noqa: ANN401
        raise error

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(GhError) as raised:
        http_get_json("https://example.org/x")
    assert raised.value.status == status


def test_http_get_json_invalid_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """A body that isn't JSON becomes GhError."""
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: _Response(b"<html>"))
    with pytest.raises(GhError):
        http_get_json("https://example.org/x")


def test_http_get_json_only_https() -> None:
    """Other schemes are refused before any request."""
    with pytest.raises(GhError, match="only https"):
        http_get_json("file:///etc/passwd")


def test_package_reads_only() -> None:
    """No module of the package names an HTTP method other than GET.

    Subpackages included. Deliberately crude: it scans every line, docstrings included, so that no
    write can slip in through an unusual call; reword a docstring rather than
    loosen the pattern.
    """
    methods = re.compile(
        r"""(--method|-X|method=)\s*["']?\s*(?!GET\b)[A-Z]+|\b(POST|PUT|PATCH|DELETE)\b"""
    )
    for module in PACKAGE.rglob("*.py"):
        name = module.relative_to(PACKAGE)
        for number, line in enumerate(module.read_text(encoding="utf-8").splitlines(), 1):
            assert not methods.search(line), f"{name}:{number}: {line.strip()}"


@pytest.mark.parametrize("error", [FileNotFoundError("gh"), subprocess.TimeoutExpired("gh", 120)])
def test_gh_cannot_run(error: Exception) -> None:
    """A gh that can't be run or times out is a GhError."""

    def runner(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401
        raise error

    with pytest.raises(GhError, match="gh failed"):
        Gh(runner=runner).json("a")


def test_every_call_is_get(runner: FakeRunner, gh: Gh) -> None:
    """Every gh call starts with --method GET, whatever the extra arguments."""
    runner.json("a", {})
    runner.pages("b", [])
    runner.raw("o/r", "f", "main", "x")
    gh.json("a")
    gh.paginate("b")
    gh.raw_file("o/r", "f", "main")
    assert [call[:4] for call in runner.calls] == [["gh", "api", "--method", "GET"]] * 3
