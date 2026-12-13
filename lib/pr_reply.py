"""Reply to review threads on your own pull requests, and resolve bot threads.

Run as ``pr-reply`` (``bin/pr-reply``). It replaces the REST and GraphQL recipes agents used to
type for automated reviewers' threads (Sourcery, Copilot): one command lists the open threads,
one replies to a thread and, by default, resolves it.

- ``pr-reply --repo <owner>/<repo> --pr <n> --list``: the open review threads, one
  tab-separated line each after a header: the ID of the thread's first comment (the ID to
  reply to), its author, ``bot`` or ``user``, and ``path:line`` (only the path for outdated
  threads).
- ``pr-reply --repo <owner>/<repo> --pr <n> --comment <id> --body-file <path> [--no-resolve]``:
  reply to the thread that comment ``<id>`` starts, then resolve the thread if a bot started
  it. Replies only on PRs the current ``gh`` user opened.

The command reads the body file itself and hands the text to ``gh`` on standard input, so no
``gh`` call names a file (``-F body=@<file>``) and permission rules that deny such uploads
never match. It refuses symlinks, hard-linked files, anything but regular files, files over
64 KiB, text that isn't UTF-8 (or holds NUL bytes), empty bodies, hidden or secret-like file
names, files in hidden folders (except ``.git`` and ``.github``), in ``/proc``, ``/sys`` or
``/dev`` or in the folders that ``PR_REPLY_DENY_DIRS`` names (colon-separated, absolute or
``~/``), and checks the file it opened again (refusing where the kernel can't name it); it never
prints the content of a refused file.

Exit status: 0 on success, 1 when it refuses or ``gh`` fails, 2 on usage errors.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import fcntl
import fnmatch
import json
import os
import pwd
import re
import stat
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROG = "pr-reply"
MAX_BYTES = 64 * 1024

# Known review bots; any login ending in [bot] and any Bot account count as well
BOT_LOGINS = frozenset(
    {
        "copilot",
        "copilot-pull-request-reviewer",
        "copilot-pull-request-reviewer[bot]",
        "sourcery-ai",
        "sourcery-ai[bot]",
    }
)

# Secret-like file names (matched against the lower-case name); hidden names (.env, .netrc,
# .vault-token, .git-credentials, ...) are refused as a whole
SECRET_NAMES = (
    "*.pem",
    "*.key",
    "id_*",
    "*.p12",
    "*.pfx",
    "*credential*",
    "*kubeconfig*",
    "*.tfstate*",
    "secret*",
    "*token*",
)
# Git's files that can hold credentials (remote URLs with tokens, extra auth headers); refused
# inside .git folders, where other files are fine
GIT_SECRET_NAMES = frozenset({"config", "config.worktree", "fetch_head"})
# Hidden folders are refused wherever they are (.ssh, .config, .gnupg, .aws, .docker, .claude*,
# ...), except these, which hold repository content
HIDDEN_FOLDERS_ALLOWED = frozenset({".git", ".github"})
# Add folders of your own with PR_REPLY_DENY_DIRS (colon-separated, absolute or ~/)
SYSTEM_FOLDERS = (Path("/proc"), Path("/sys"), Path("/dev"))

REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$")

THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  viewer { login }
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      author { login }
      reviewThreads(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id isResolved path line
          comments(first: 1) { nodes { databaseId author { __typename login } } }
        }
      }
    }
  }
}
"""

RESOLVE_MUTATION = """
mutation($id: ID!) {
  resolveReviewThread(input: {threadId: $id}) { thread { isResolved } }
}
"""


class Refused(Exception):
    """The command refuses to go on; the message says why."""


@dataclass(frozen=True)
class Thread:
    """A review thread of a pull request.

    Attributes:
        id: The thread's node ID.
        resolved: Whether the thread is resolved.
        comment_id: The database ID of the thread's first comment.
        author: The first comment's author (``ghost`` for deleted accounts).
        bot: Whether that author is a bot.
        path: The file the thread is on.
        line: The line the thread is on, or None if it is outdated.
    """

    id: str
    resolved: bool
    comment_id: int
    author: str
    bot: bool
    path: str
    line: int | None


@dataclass(frozen=True)
class PullRequest:
    """A pull request with its review threads.

    Attributes:
        viewer: The current gh user.
        author: The PR's author, or None for a deleted account.
        threads: The review threads that have comments.
    """

    viewer: str
    author: str | None
    threads: list[Thread]


def is_bot(login: str, typename: str) -> bool:
    """Tell whether a comment author is a bot.

    Args:
        login: The author's login.
        typename: The author's GraphQL type (``Bot``, ``User``, ...).

    Returns:
        True for Bot accounts, logins ending in ``[bot]`` and the known review bots.
    """
    return typename == "Bot" or login.endswith("[bot]") or login.lower() in BOT_LOGINS


def secret_folders(environ: Mapping[str, str]) -> list[Path]:
    """List the folders that ``PR_REPLY_DENY_DIRS`` names, with symlinks resolved.

    ``~`` and ``~/`` expand to both ``$HOME`` and the account's home folder from the password
    database, so a changed ``HOME`` doesn't open the real one.

    Args:
        environ: The environment.

    Returns:
        The folders.

    Raises:
        ValueError: If an entry is neither absolute nor ``~`` or ``~/...``.
    """
    homes = [environ["HOME"]] if environ.get("HOME") else []
    # No password database entry (e.g. in a container): HOME only
    with contextlib.suppress(KeyError):
        homes.append(pwd.getpwuid(os.getuid()).pw_dir)
    folders: list[Path] = []
    for item in filter(None, environ.get("PR_REPLY_DENY_DIRS", "").split(":")):
        if item == "~" or item.startswith("~/"):
            paths = [os.path.join(home, item[2:]) for home in homes]
        elif os.path.isabs(item):
            paths = [item]
        else:
            raise ValueError(f"PR_REPLY_DENY_DIRS: not an absolute or ~/ path: {item}")
        for path in map(Path, map(os.path.realpath, paths)):
            if path not in folders:
                folders.append(path)
    return folders


def secret_reason(given: Path, real: Path, folders: Sequence[Path]) -> str | None:
    """Tell why a path looks secret.

    Args:
        given: The absolute path as given (not resolved).
        real: The path with symlinks resolved.
        folders: The extra secret folders (``PR_REPLY_DENY_DIRS``).

    Returns:
        The reason, or None if the path doesn't look secret.
    """
    for path in (given, real):
        name = path.name.lower()
        if name.startswith(".") or any(fnmatch.fnmatch(name, p) for p in SECRET_NAMES):
            return "its name looks like a secret"
        if name in GIT_SECRET_NAMES and ".git" in path.parts[:-1]:
            return "its name looks like a secret"
    for path in (given, real):
        hidden = {part for part in path.parts[:-1] if part.startswith(".")}
        if hidden - HIDDEN_FOLDERS_ALLOWED:
            return "it is in a secret folder"
        for folder in (*SYSTEM_FOLDERS, *folders):
            if path.is_relative_to(folder):
                return "it is in a secret folder"
    return None


def opened_path(fd: int) -> Path | None:
    """Find the path of an open file, as the kernel sees it.

    Uses ``/proc/self/fd`` (Linux), else ``fcntl.F_GETPATH`` (macOS).

    Args:
        fd: The file descriptor.

    Returns:
        The path, or None where the kernel can't tell.
    """
    try:
        return Path(os.readlink(f"/proc/self/fd/{fd}"))
    except OSError:
        pass
    get_path = getattr(fcntl, "F_GETPATH", None)
    if get_path is None:
        return None
    try:
        buffer = fcntl.fcntl(fd, get_path, bytes(1024))
    except OSError:
        return None
    return Path(os.fsdecode(buffer.split(b"\0", 1)[0]))


def read_body(name: str, folders: Sequence[Path]) -> str:
    """Read and check a body file.

    Args:
        name: The path as given on the command line.
        folders: The extra secret folders (``PR_REPLY_DENY_DIRS``).

    Returns:
        The body text.

    Raises:
        Refused: If the file is refused; the message never holds its content.
    """

    def refuse(reason: str) -> Refused:
        return Refused(f"refused body file {name}: {reason}")

    try:
        given = Path(os.path.abspath(name))
        real = Path(os.path.realpath(name))
    except OSError as exc:
        raise refuse(f"can't read it ({errno.errorcode.get(exc.errno or 0, exc)})") from None
    reason = secret_reason(given, real, folders)
    if reason:
        raise refuse(reason)
    try:
        if stat.S_ISLNK(os.lstat(given).st_mode):
            raise refuse("it is a symlink")
        # O_NOFOLLOW: a file swapped for a symlink after the check isn't followed; O_NONBLOCK:
        # a FIFO doesn't block the open
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(str(given), flags)
    except OSError as exc:
        raise refuse(f"can't read it ({errno.errorcode.get(exc.errno or 0, exc)})") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise refuse("it isn't a regular file")
        if info.st_nlink > 1:
            raise refuse("it has more than one hard link")
        # A parent folder swapped for a symlink between the checks and the open would lead
        # elsewhere (O_NOFOLLOW covers only the last part): check the file that was opened
        opened = opened_path(fd)
        if opened is None:
            raise refuse("can't check which file it opened")
        if secret_reason(opened, opened, folders):
            raise refuse("it changed while it was read")
        if info.st_size > MAX_BYTES:
            raise refuse("it is larger than 64 KiB")
        data = os.read(fd, MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_BYTES:
        raise refuse("it is larger than 64 KiB")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise refuse("it isn't UTF-8 text") from None
    if "\x00" in text:
        raise refuse("it isn't UTF-8 text")
    if not text.strip():
        raise refuse("it is empty")
    return text


def gh(args: Sequence[str], stdin: str | None = None) -> Any:  # noqa: ANN401 (parsed JSON)
    """Run gh and parse its JSON output.

    Args:
        args: The arguments after ``gh``.
        stdin: Text for gh's standard input.

    Returns:
        The parsed output.

    Raises:
        Refused: If gh is missing, fails or prints something that isn't JSON.
    """
    try:
        result = subprocess.run(
            ["gh", *args],
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        raise Refused("gh not found on PATH") from None
    if result.returncode != 0:
        message = result.stderr.strip() or f"exit status {result.returncode}"
        raise Refused(f"gh failed: {message}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        raise Refused("unexpected answer from gh") from None


def thread_pages(repo: str, number: int) -> Iterator[dict[str, Any]]:
    """Read the PR's data page by page.

    Args:
        repo: The repository (``owner/name``).
        number: The PR number.

    Yields:
        The ``data`` part of each page.
    """
    owner, name = repo.split("/")
    cursor: str | None = None
    while True:
        args = ["api", "graphql", "-f", f"query={THREADS_QUERY}", "-f", f"owner={owner}"]
        args += ["-f", f"name={name}", "-F", f"number={number}"]
        if cursor:
            args += ["-f", f"cursor={cursor}"]
        data = gh(args)["data"]
        yield data
        pr = data["repository"]["pullRequest"]
        if not pr or not pr["reviewThreads"]["pageInfo"]["hasNextPage"]:
            return
        cursor = pr["reviewThreads"]["pageInfo"]["endCursor"]


def fetch(repo: str, number: int) -> PullRequest:
    """Read a PR's author, the current user and the PR's review threads.

    Args:
        repo: The repository (``owner/name``).
        number: The PR number.

    Returns:
        The PR.

    Raises:
        Refused: If the PR doesn't exist or gh fails.
    """
    viewer = ""
    author: str | None = None
    threads: list[Thread] = []
    try:
        for data in thread_pages(repo, number):
            pr = data["repository"]["pullRequest"]
            if pr is None:
                raise Refused(f"{repo}#{number} not found")
            viewer = data["viewer"]["login"]
            author = pr["author"]["login"] if pr["author"] else None
            for node in pr["reviewThreads"]["nodes"]:
                comments = node["comments"]["nodes"]
                if not comments:
                    continue
                first = comments[0]
                who = first["author"] or {"login": "ghost", "__typename": "User"}
                threads.append(
                    Thread(
                        id=node["id"],
                        resolved=node["isResolved"],
                        comment_id=first["databaseId"],
                        author=who["login"],
                        bot=is_bot(who["login"], who["__typename"]),
                        path=node["path"],
                        line=node["line"],
                    )
                )
    except (KeyError, TypeError):
        raise Refused("unexpected answer from gh") from None
    return PullRequest(viewer=viewer, author=author, threads=threads)


def list_threads(pr: PullRequest, repo: str, number: int, out: Callable[[str], None]) -> None:
    """Print the open threads.

    Args:
        pr: The PR.
        repo: The repository.
        number: The PR number.
        out: Function that prints one output line.
    """
    open_threads = [t for t in pr.threads if not t.resolved]
    if not open_threads:
        out(f"no open review threads on {repo}#{number}")
        return
    out("COMMENT\tAUTHOR\tKIND\tPATH")
    for t in open_threads:
        where = t.path if t.line is None else f"{t.path}:{t.line}"
        out(f"{t.comment_id}\t{t.author}\t{'bot' if t.bot else 'user'}\t{where}")


def reply(
    pr: PullRequest,
    repo: str,
    number: int,
    comment: int,
    text: str,
    resolve: bool,
    out: Callable[[str], None],
) -> None:
    """Reply to a thread and resolve it where allowed.

    Args:
        pr: The PR.
        repo: The repository.
        number: The PR number.
        comment: The ID of the thread's first comment.
        text: The reply.
        resolve: Whether to resolve the thread (bot threads only).
        out: Function that prints one output line.

    Raises:
        Refused: If the PR isn't the current user's, the comment starts no thread, or gh fails.
    """
    if pr.author is None or pr.author.lower() != pr.viewer.lower():
        opener = pr.author or "a deleted account"
        raise Refused(
            f"{repo}#{number} was opened by {opener}, not by {pr.viewer}: "
            "replies are only allowed on your own PRs"
        )
    target = next((t for t in pr.threads if t.comment_id == comment), None)
    if target is None:
        raise Refused(
            f"comment {comment} doesn't start a review thread of {repo}#{number} "
            f"(replies to replies aren't supported); see {PROG} --list"
        )
    endpoint = f"repos/{repo}/pulls/{number}/comments/{comment}/replies"
    answer = gh(["api", "--method", "POST", endpoint, "--input", "-"], json.dumps({"body": text}))
    if not isinstance(answer, dict) or "html_url" not in answer:
        raise Refused("unexpected answer from gh")
    out(f"replied: {answer['html_url']}")
    if not resolve:
        out("not resolved: --no-resolve given")
    elif target.resolved:
        out("not resolved: already resolved")
    elif not target.bot:
        out(f"not resolved: the thread was started by {target.author}, not by a bot")
    else:
        result = gh(["api", "graphql", "-f", f"query={RESOLVE_MUTATION}", "-f", f"id={target.id}"])
        try:
            done = result["data"]["resolveReviewThread"]["thread"]["isResolved"] is True
        except (KeyError, TypeError):
            done = False
        if not done:
            raise Refused(f"GitHub didn't confirm that thread {target.id} is resolved")
        out(f"resolved: {target.id}")


def positive(value: str) -> int:
    """Parse a positive integer argument.

    Args:
        value: The argument.

    Returns:
        The number.

    Raises:
        ArgumentTypeError: If the value isn't a positive integer.
    """
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"not a positive integer: {value}")
    return int(value)


def repository(value: str) -> str:
    """Parse an ``owner/repo`` argument.

    Args:
        value: The argument.

    Returns:
        The repository.

    Raises:
        ArgumentTypeError: If the value isn't ``owner/repo``.
    """
    if not REPO_RE.match(value):
        raise argparse.ArgumentTypeError(f"not <owner>/<repo>: {value}")
    return value


def print_error(line: str) -> None:
    """Print one line to stderr.

    Args:
        line: The line.
    """
    print(line, file=sys.stderr)


def main(
    argv: Sequence[str] | None = None,
    out: Callable[[str], None] = print,
    err: Callable[[str], None] | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Run the command.

    Args:
        argv: Command-line arguments (default: ``sys.argv[1:]``).
        out: Function that prints one output line.
        err: Function that prints one error line (default: to stderr).
        environ: The environment (default: ``os.environ``).

    Returns:
        The exit status (usage errors exit with 2 through argparse).
    """
    error = err or print_error
    parser = argparse.ArgumentParser(prog=PROG, description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, type=repository, help="<owner>/<repo>")
    parser.add_argument("--pr", required=True, type=positive, help="the PR number")
    parser.add_argument("--list", action="store_true", help="list the open review threads")
    parser.add_argument("--comment", type=positive, help="ID of the thread's first comment")
    parser.add_argument("--body-file", help="file with the reply (UTF-8, at most 64 KiB)")
    parser.add_argument(
        "--no-resolve", action="store_true", help="reply only, don't resolve the thread"
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.list and (args.comment or args.body_file or args.no_resolve):
        parser.error("--list takes no --comment, --body-file or --no-resolve")
    if not args.list and not (args.comment and args.body_file):
        parser.error("give --list, or --comment and --body-file")

    if not args.list:
        try:
            folders = secret_folders(os.environ if environ is None else environ)
        except ValueError as exc:
            parser.error(str(exc))
    try:
        if args.list:
            list_threads(fetch(args.repo, args.pr), args.repo, args.pr, out)
        else:
            text = read_body(args.body_file, folders)
            pr = fetch(args.repo, args.pr)
            reply(pr, args.repo, args.pr, args.comment, text, not args.no_resolve, out)
    except Refused as exc:
        error(f"{PROG}: {exc}")
        return 1
    return 0
