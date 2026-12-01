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


def run_git(directory: Path, *args: str) -> str:
    """Run a read-only git command in a directory.

    Args:
        directory: The working directory (``git -C``).
        args: The git arguments.

    Returns:
        The standard output.

    Raises:
        ValueError: If git fails, can't be run or times out.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"git {args[0]} failed: {error}") from error
    if result.returncode != 0:
        raise ValueError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


class LocalFiles:
    """Files that git tracks in a local clone (tier ``files``).

    Only tracked files count, so that untracked or ignored files (build
    outputs, virtual environments, uncommitted work) never change a result.

    Attributes:
        root: The clone's root directory.
    """

    def __init__(self, root: Path) -> None:
        """Initialize the reader.

        Args:
            root: The clone's root directory.
        """
        self.root = root
        self._tree: list[str] | None = None

    def tree(self) -> list[str]:
        """Return the paths of the tracked files (cached).

        Returns:
            The paths, sorted.

        Raises:
            ValueError: If the directory isn't a git working tree.
        """
        if self._tree is None:
            output = run_git(self.root, "ls-files", "-z")
            self._tree = sorted(path for path in output.split("\0") if path)
        return self._tree

    def read(self, path: str) -> str | None:
        """Return a tracked file's content in the working tree.

        Args:
            path: The path relative to the root.

        Returns:
            The content, or ``None`` if git doesn't track the file, it is
            missing, or it resolves outside the root (a symlink).
        """
        if path not in self.tree():
            return None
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
    if base.startswith("-"):
        raise ValueError(f"invalid base {base}")
    output = run_git(clone, "diff", "--name-only", f"{base}...HEAD", "--")
    return [line for line in output.splitlines() if line]
