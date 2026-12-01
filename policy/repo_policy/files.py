"""Files of one repository: from the API at a ref, or from a local clone."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from repo_policy.gh import Gh, GhError


class Files(Protocol):
    """Read access to the files of one repository."""

    def tree(self) -> list[str]:
        """Return the paths of all files.

        Returns:
            The paths, relative to the repository root, with ``/``.
        """
        ...  # pragma: no cover

    def read(self, path: str) -> str | None:
        """Return a file's content.

        Args:
            path: The path relative to the repository root.

        Returns:
            The content, or ``None`` if the file doesn't exist.
        """
        ...  # pragma: no cover


class ApiFiles:
    """Files of a repository at a ref, read through the API (cached).

    Attributes:
        repo: The repository as ``<owner>/<repo>``.
    """

    def __init__(self, gh: Gh, repo: str, ref: Callable[[], str]) -> None:
        """Initialize the reader.

        Args:
            gh: The API client.
            repo: The repository as ``<owner>/<repo>``.
            ref: Returns the branch, tag or commit; called on first use, so
                that a run without file checks needs no request for it.
        """
        self._gh = gh
        self.repo = repo
        self._ref = ref
        self._tree: list[str] | None = None
        self._files: dict[str, str | None] = {}

    def tree(self) -> list[str]:
        """Return the paths of all files at the ref.

        Returns:
            The paths.

        Raises:
            GhError: If the API truncated the tree (an incomplete list would
                hide files, so checks fail rather than report false results).
        """
        if self._tree is None:
            data = self._gh.json(f"repos/{self.repo}/git/trees/{self._ref()}?recursive=1")
            if data.get("truncated"):
                raise GhError("git/trees", None, "file tree truncated by the API")
            self._tree = [
                entry["path"] for entry in data.get("tree", []) if entry.get("type") == "blob"
            ]
        return self._tree

    def read(self, path: str) -> str | None:
        """Return a file's content at the ref.

        Args:
            path: The file path.

        Returns:
            The content, or ``None`` if the file doesn't exist.
        """
        if path not in self._files:
            self._files[path] = self._gh.raw_file(self.repo, path, self._ref())
        return self._files[path]


class LocalFiles:
    """Files of a local clone's working tree (tier ``files``).

    Attributes:
        root: The clone's root directory.
    """

    def __init__(self, root: Path) -> None:
        """Initialize the reader.

        Args:
            root: The clone's root directory.
        """
        self.root = root

    def tree(self) -> list[str]:
        """Return the paths of all files, without ``.git``.

        Returns:
            The paths, sorted.
        """
        return sorted(
            path.relative_to(self.root).as_posix()
            for path in self.root.rglob("*")
            if path.is_file() and ".git" not in path.relative_to(self.root).parts
        )

    def read(self, path: str) -> str | None:
        """Return a file's content.

        Args:
            path: The path relative to the root.

        Returns:
            The content, or ``None`` if the file doesn't exist or lies outside
            the root.
        """
        target = (self.root / path).resolve()
        if not target.is_relative_to(self.root.resolve()) or not target.is_file():
            return None
        return target.read_text(encoding="utf-8", errors="replace")


def changed_paths(clone: Path, base: str) -> list[str]:
    """Return the files a clone's ``HEAD`` changed against a base.

    Args:
        clone: The clone's root directory.
        base: The base ref, e.g. ``origin/main``.

    Returns:
        The changed paths (``git diff --name-only <base>...HEAD``).

    Raises:
        ValueError: If git fails, e.g. on an unknown base.
    """
    result = subprocess.run(
        ["git", "-C", str(clone), "diff", "--name-only", f"{base}...HEAD"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if result.returncode != 0:
        raise ValueError(f"git diff against {base} failed: {result.stderr.strip()}")
    return [line for line in result.stdout.splitlines() if line]
