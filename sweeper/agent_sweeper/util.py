"""Small helpers: subprocess calls with timeouts, disk usage and tree removal."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

#: Environment for every external command: never prompt, never page.
QUIET_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=10",
    "GIT_PAGER": "cat",
    "PAGER": "cat",
    "GH_PROMPT_DISABLED": "1",
    "GH_NO_UPDATE_NOTIFIER": "1",
    "GH_SPINNER_DISABLED": "1",
    "LC_ALL": "C.UTF-8",
}


@dataclass(frozen=True)
class Result:
    """Outcome of an external command.

    Attributes:
        rc: Exit status; 124 on timeout, 127 if the program is missing.
        out: Standard output.
        err: Standard error.
    """

    rc: int
    out: str
    err: str

    @property
    def ok(self) -> bool:
        """Tell whether the command succeeded.

        Returns:
            True if the exit status is 0.
        """
        return self.rc == 0


def run(
    cmd: Sequence[str],
    timeout: float,
    cwd: str | Path | None = None,
    stdin: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Result:
    """Run a command with a timeout; never raise.

    Args:
        cmd: Program and arguments.
        timeout: Seconds before the command is killed.
        cwd: Working directory.
        stdin: Text fed to standard input.
        env: Extra environment variables.

    Returns:
        The result.
    """
    full_env = {**os.environ, **QUIET_ENV, **(env or {})}
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=cwd,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=full_env,
            check=False,
            stdin=None if stdin is not None else subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return Result(124, "", f"timeout after {timeout:.0f}s")
    except (FileNotFoundError, NotADirectoryError, PermissionError) as err:
        return Result(127, "", str(err))
    return Result(proc.returncode, proc.stdout, proc.stderr)


def which(program: str) -> bool:
    """Tell whether a program is on the PATH.

    Args:
        program: Program name.

    Returns:
        True if found.
    """
    return shutil.which(program) is not None


def du(path: str | Path) -> int:
    """Return the disk usage of a tree without following symlinks.

    Args:
        path: File or directory.

    Returns:
        Bytes allocated (``st_blocks * 512``); unreadable parts count as 0.
    """
    return usage(path)[0]


def usage(path: str | Path, now: float | None = None) -> tuple[int, float]:
    """Return the disk usage and the newest mtime of a tree.

    Symlinks are not followed (their own mtime counts); unreadable parts
    count as 0 bytes and are left out of the newest mtime.

    Args:
        path: File or directory.
        now: If given, mtimes later than this (files unpacked from an
            archive) are left out, so they cannot hide real recent writes.

    Returns:
        ``(bytes allocated, newest mtime)``; ``(0, 0.0)`` if the path is
        missing.
    """
    total = 0
    newest = 0.0
    stack = [str(path)]
    while stack:
        current = stack.pop()
        try:
            st = os.lstat(current)
        except OSError:
            continue
        total += st.st_blocks * 512
        if now is None or st.st_mtime <= now:
            newest = max(newest, st.st_mtime)
        if not os.path.isdir(current) or os.path.islink(current):
            continue
        try:
            with os.scandir(current) as it:
                for item in it:
                    if item.is_dir(follow_symlinks=False):
                        stack.append(item.path)
                    else:
                        try:
                            item_st = item.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        total += item_st.st_blocks * 512
                        if now is None or item_st.st_mtime <= now:
                            newest = max(newest, item_st.st_mtime)
        except OSError:
            pass
    return total, newest


def disk_percent(path: str | Path) -> float:
    """Return the usage of a file system the way ``df`` shows it.

    Args:
        path: Any path on the file system.

    Returns:
        ``used / (used + available)`` in percent.
    """
    st = os.statvfs(path)
    used = (st.f_blocks - st.f_bfree) * st.f_frsize
    avail = st.f_bavail * st.f_frsize
    return 100.0 * used / (used + avail) if used + avail else 0.0


def within(path: str | Path, parent: str | Path) -> bool:
    """Tell whether a path lies strictly inside a directory.

    Symlinks in ``path`` itself are not resolved (it may be a symlink that
    must be unlinked); its parent directory is.

    Args:
        path: Candidate path.
        parent: Directory.

    Returns:
        True if ``path`` is below ``parent``.
    """
    p = Path(path)
    resolved = p.parent.resolve() / p.name
    base = Path(parent).resolve()
    return resolved != base and base in resolved.parents


class ForeignFilesError(PermissionError):
    """A tree cannot be removed because another user owns part of it.

    Attributes:
        path: The path that could not be changed.
    """

    @property
    def path(self) -> str:
        """Return the failing path.

        Returns:
            The path that another user owns or that lies in such a dir.
        """
        return str(self.filename)


def _make_writable(path: str, err: OSError) -> None:
    """Add owner read, write and search permission to a dir.

    Args:
        path: Directory.
        err: The error that made this necessary.

    Raises:
        ForeignFilesError: ``err`` with the owner of ``path``, if the
            permissions cannot be changed (another user owns it).
    """
    try:
        mode = os.lstat(path).st_mode
        os.chmod(path, stat.S_IMODE(mode) | stat.S_IRWXU)
    except PermissionError as chmod_err:
        try:
            owner = f"owner uid {os.lstat(path).st_uid}"
        except OSError:
            owner = "owner unknown"
        raise ForeignFilesError(
            err.errno, f"{err.strerror} ({owner}, not this user)", err.filename
        ) from chmod_err


def rmtree(path: str | Path) -> None:
    """Remove a tree, also where files or dirs are read-only.

    Go's module cache and some tool caches make their dirs read-only, so a
    plain :func:`shutil.rmtree` stops with ``PermissionError``. On such an
    error, the owner gets read, write and search permission on the parent
    dir (only inside the tree) and on the dir itself if it cannot be listed,
    and the step is retried once per path.

    Args:
        path: Directory to remove.

    Raises:
        OSError: If the tree cannot be removed, e.g. because another user
            owns part of it; ``filename`` names the failing path.
    """
    # rmtree reports the top as given (str or Path), the rest as str.
    top = os.path.normpath(os.fspath(path))
    retried: set[str] = set()

    def onexc(func: Callable[..., object], path_: str | Path, err: BaseException) -> None:
        failed = os.path.normpath(os.fspath(path_))
        if not isinstance(err, PermissionError) or failed in retried:
            raise err
        retried.add(failed)
        if failed != top:
            # Never change anything outside the tree being removed.
            _make_writable(os.path.dirname(failed), err)
        if os.path.isdir(failed) and not os.path.islink(failed):
            # The dir itself could not be listed or opened: walk it again.
            _make_writable(failed, err)
            shutil.rmtree(failed, onexc=onexc)
        else:
            func(failed)

    shutil.rmtree(path, onexc=onexc)
