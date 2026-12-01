"""Read-only access to the GitHub REST API and to public HTTPS APIs.

Every GitHub request is a ``gh api --method GET`` in a subprocess, so the
engine uses the caller's ``gh`` login (or ``GH_TOKEN`` in Actions) and never
handles a token itself. Public APIs (Read the Docs, Zenodo, Codecov) are read
with :func:`http_get_json`, which issues GET requests only. No other HTTP
method appears in this package; a test enforces that.
"""

from __future__ import annotations

import http.client
import json
import re
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from typing import Any

Runner = Callable[..., subprocess.CompletedProcess[str]]
Fetcher = Callable[[str], Any]

_STATUS = re.compile(r"HTTP (\d{3})")
_TIMEOUT = 30


class GhError(Exception):
    """A read request failed.

    Attributes:
        path: The API path or URL that was requested.
        status: The HTTP status code, if known.
        message: The first line of the error output.
    """

    def __init__(self, path: str, status: int | None, message: str) -> None:
        """Initialize the error.

        Args:
            path: The API path or URL that was requested.
            status: The HTTP status code, if known.
            message: The first line of the error output.
        """
        super().__init__(f"{path}: {message}")
        self.path = path
        self.status = status
        self.message = message


class Gh:
    """Read-only client for ``gh api``.

    Attributes:
        executable: The ``gh`` executable to run.
    """

    def __init__(self, runner: Runner = subprocess.run, executable: str = "gh") -> None:
        """Initialize the client.

        Args:
            runner: Callable with the signature of :func:`subprocess.run`;
                tests pass a fake that serves recorded responses.
            executable: The ``gh`` executable to run.
        """
        self._runner = runner
        self.executable = executable

    def _run(self, path: str, extra: Sequence[str] = ()) -> str:
        """Run one GET request and return its output.

        Args:
            path: The API path, e.g. ``repos/<owner>/<repo>/labels``.
            extra: Further arguments for ``gh api`` (never a method).

        Returns:
            The standard output of ``gh``.

        Raises:
            GhError: If ``gh`` exits with a non-zero status, can't be run or
                times out.
        """
        args = [self.executable, "api", "--method", "GET", *extra, path]
        try:
            result = self._runner(args, capture_output=True, text=True, check=False, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise GhError(path, None, f"gh failed: {error}") from error
        if result.returncode != 0:
            output = (result.stderr or result.stdout or "").strip()
            first = output.splitlines()[0] if output else "gh api failed"
            match = _STATUS.search(output)
            status = int(match.group(1)) if match else None
            raise GhError(path, status, first)
        return result.stdout

    def json(self, path: str) -> Any:  # noqa: ANN401 (JSON of any shape)
        """Return the parsed JSON response of one request.

        Args:
            path: The API path.

        Returns:
            The parsed response, or ``None`` for an empty body (HTTP 204).
        """
        text = self._run(path)
        return json.loads(text) if text.strip() else None

    def paginate(self, path: str) -> list[Any]:
        """Return all items of a paginated endpoint that returns a JSON array.

        Args:
            path: The API path.

        Returns:
            The items of all pages, in order.
        """
        pages = json.loads(self._run(path, ["--paginate", "--slurp"]))
        return [item for page in pages for item in page]

    def paginate_key(self, path: str, key: str) -> list[Any]:
        """Return all items of a paginated endpoint that wraps its list in an object.

        Args:
            path: The API path, e.g. ``repos/<r>/actions/secrets``.
            key: The key of the list in each page, e.g. ``secrets``.

        Returns:
            The items of all pages, in order.
        """
        pages = json.loads(self._run(path, ["--paginate", "--slurp"]))
        return [item for page in pages for item in page.get(key) or []]

    def raw_file(self, repo: str, path: str, ref: str) -> str | None:
        """Return the content of a file, or ``None`` if it doesn't exist.

        Args:
            repo: The repository as ``<owner>/<repo>``.
            path: The file path in the repository.
            ref: The branch, tag or commit.

        Returns:
            The file content, or ``None`` on HTTP 404.

        Raises:
            GhError: If the request fails for another reason.
        """
        api_path = f"repos/{repo}/contents/{path}?ref={ref}"
        try:
            return self._run(api_path, ["-H", "Accept: application/vnd.github.raw"])
        except GhError as error:
            if error.status == 404:
                return None
            raise


def http_get_json(url: str) -> Any:  # noqa: ANN401 (JSON of any shape)
    """Read a public HTTPS API with one GET request.

    Args:
        url: The URL; only ``https://`` is accepted.

    Returns:
        The parsed JSON response.

    Raises:
        GhError: If the URL isn't HTTPS, the request fails or the body isn't
            JSON (``GhError`` so that callers handle all read errors alike).
    """
    if not url.startswith("https://"):
        raise GhError(url, None, "only https:// URLs are read")
    request = urllib.request.Request(  # noqa: S310 (scheme checked above)
        url, method="GET", headers={"Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise GhError(url, error.code, f"HTTP {error.code}") from error
    except (OSError, http.client.HTTPException, ValueError) as error:
        # URLError and TimeoutError are OSErrors
        raise GhError(url, None, str(error)) from error
