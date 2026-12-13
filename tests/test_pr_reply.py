"""Tests of the pr-reply command (``lib/pr_reply.py``, run as ``bin/pr-reply``).

``gh`` is a stub executable, the only entry of a restricted ``PATH``: it answers from a scenario
file and logs every call (arguments and standard input). No test reaches GitHub.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import pwd
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import pr_reply

ROOT = Path(__file__).resolve().parent.parent
ENTRY = ROOT / "bin" / "pr-reply"

STUB = """\
#!{python}
import json, os, sys
state = os.environ["GH_STUB_STATE"]
with open(os.path.join(state, "scenario.json")) as f:
    sc = json.load(f)
argv = sys.argv[1:]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
with open(os.path.join(state, "calls.jsonl"), "a") as f:
    f.write(json.dumps({{"argv": argv, "stdin": stdin}}) + "\\n")
def fail(key):
    if key in sc.get("fail", {{}}):
        sys.stderr.write(sc["fail"][key] + "\\n")
        sys.exit(1)
fields = dict(a.split("=", 1) for a in argv if "=" in a and not a.startswith("-"))
if argv[:2] == ["api", "graphql"]:
    if "resolveReviewThread" in fields["query"]:
        fail("resolve")
        done = {{"thread": {{"isResolved": True}}}}
        print(json.dumps(sc.get("resolve", {{"data": {{"resolveReviewThread": done}}}})))
        sys.exit(0)
    fail("query")
    if "raw" in sc:
        print(sc["raw"])
        sys.exit(0)
    page = int(fields.get("cursor", "0"))
    pages = sc["pages"]
    pr = None if sc.get("no_pr") else {{
        "author": None if sc["author"] is None else {{"login": sc["author"]}},
        "reviewThreads": {{
            "pageInfo": {{"hasNextPage": page + 1 < len(pages), "endCursor": str(page + 1)}},
            "nodes": pages[page],
        }},
    }}
    data = {{"viewer": {{"login": sc["viewer"]}}, "repository": {{"pullRequest": pr}}}}
    print(json.dumps({{"data": data}}))
    sys.exit(0)
if argv[:1] == ["api"] and argv[-1:] == ["-"]:
    fail("reply")
    print(sc.get("reply_out", json.dumps({{"html_url": "https://github.com/o/r/pull/7#discussion_r9"}})))
    sys.exit(0)
sys.stderr.write("stub: unexpected call\\n")
sys.exit(3)
"""


def thread(
    comment_id: int | None = 101,
    login: str = "sourcery-ai",
    typename: str = "Bot",
    *,
    resolved: bool = False,
    path: str = "src/app.py",
    line: int | None = 12,
    thread_id: str = "PRRT_1",
) -> dict[str, Any]:
    """Build a review thread node as GitHub's GraphQL API returns it.

    Args:
        comment_id: The first comment's database ID (None: a thread without comments).
        login: The first comment's author.
        typename: The author's type (``Bot`` or ``User``).
        resolved: Whether the thread is resolved.
        path: The file the thread is on.
        line: The line the thread is on (None: outdated).
        thread_id: The thread's node ID.

    Returns:
        The thread node.
    """
    comments = (
        []
        if comment_id is None
        else [{"databaseId": comment_id, "author": {"__typename": typename, "login": login}}]
    )
    return {
        "id": thread_id,
        "isResolved": resolved,
        "path": path,
        "line": line,
        "comments": {"nodes": comments},
    }


class Gh:
    """The gh stub: its scenario, its calls and the environment that puts it on PATH."""

    def __init__(self, root: Path) -> None:
        """Install the stub below a directory.

        Args:
            root: The directory.
        """
        self.bin = root / "stub-bin"
        self.state = root / "stub-state"
        self.bin.mkdir()
        self.state.mkdir()
        exe = self.bin / "gh"
        exe.write_text(STUB.format(python=sys.executable))
        exe.chmod(0o755)
        self.scenario: dict[str, Any] = {
            "viewer": "agent",
            "author": "agent",
            "pages": [[thread()]],
        }

    def write(self) -> None:
        """Save the scenario for the stub."""
        (self.state / "scenario.json").write_text(json.dumps(self.scenario))

    def calls(self) -> list[dict[str, Any]]:
        """Read the stub's call log.

        Returns:
            One entry per call: its arguments and standard input.
        """
        log = self.state / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    def env(self) -> dict[str, str]:
        """Build the environment that puts only the stub on PATH.

        Returns:
            The environment.
        """
        return {"PATH": str(self.bin), "GH_STUB_STATE": str(self.state), "HOME": "/nonexistent"}


@pytest.fixture
def gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Gh:
    """Put the gh stub first and alone on PATH.

    Args:
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's monkeypatch fixture.

    Returns:
        The stub.
    """
    stub = Gh(tmp_path)
    stub.write()
    monkeypatch.setenv("PATH", str(stub.bin))
    monkeypatch.setenv("GH_STUB_STATE", str(stub.state))
    return stub


@pytest.fixture
def body(tmp_path: Path) -> Path:
    """Write a reply body file in a work folder.

    Args:
        tmp_path: pytest's temporary directory.

    Returns:
        The file.
    """
    path = tmp_path / "work" / "protes-598-reply-101.md"
    path.parent.mkdir()
    path.write_text("Fixed in abc123: `x` now costs $0.\n")
    return path


def run(*argv: str) -> tuple[int, list[str], list[str]]:
    """Run the command's main function.

    Args:
        *argv: Command-line arguments.

    Returns:
        The exit status, the output lines and the error lines.
    """
    out: list[str] = []
    err: list[str] = []
    status = pr_reply.main(list(argv), out=out.append, err=err.append)
    return status, out, err


def reply(body: Path, *extra: str, comment: str = "101") -> tuple[int, list[str], list[str]]:
    """Reply to a thread of PR o/r#7.

    Args:
        body: The body file.
        *extra: Further command-line arguments.
        comment: The review comment ID.

    Returns:
        The exit status, the output lines and the error lines.
    """
    return run("--repo", "o/r", "--pr", "7", "--comment", comment, "--body-file", str(body), *extra)


# Replying and resolving


def test_reply_and_resolve_a_bot_thread(gh: Gh, body: Path) -> None:
    """A reply to a bot's thread on an own PR goes in on stdin, then the thread is resolved."""
    status, out, err = reply(body)
    assert (status, err) == (0, [])
    assert out == [
        "replied: https://github.com/o/r/pull/7#discussion_r9",
        "resolved: PRRT_1",
    ]
    calls = gh.calls()
    assert [c["argv"][:2] for c in calls] == [
        ["api", "graphql"],
        ["api", "--method"],
        ["api", "graphql"],
    ]
    post = calls[1]
    assert post["argv"] == [
        "api",
        "--method",
        "POST",
        "repos/o/r/pulls/7/comments/101/replies",
        "--input",
        "-",
    ]
    assert json.loads(post["stdin"]) == {"body": body.read_text()}
    assert "id=PRRT_1" in calls[2]["argv"]


def test_no_gh_call_uploads_a_file(gh: Gh, body: Path) -> None:
    """No gh call names a file with ``=@`` or holds the body path, so the deny rules never match."""
    status, _, _ = reply(body)
    assert status == 0
    for call in gh.calls():
        for arg in call["argv"]:
            assert "=@" not in arg
            assert str(body) not in arg


def test_no_resolve(gh: Gh, body: Path) -> None:
    """With --no-resolve, the command only replies."""
    status, out, _ = reply(body, "--no-resolve")
    assert status == 0
    assert out[1] == "not resolved: --no-resolve given"
    assert len(gh.calls()) == 2


@pytest.mark.parametrize(
    ("login", "typename"),
    [
        ("sourcery-ai[bot]", "User"),
        ("copilot-pull-request-reviewer[bot]", "User"),
        ("Copilot", "User"),
        ("copilot-pull-request-reviewer", "Bot"),
        ("some-app[bot]", "User"),
    ],
)
def test_bots_are_recognised(gh: Gh, body: Path, login: str, typename: str) -> None:
    """Threads of known review bots, any ``*[bot]`` login and any Bot account get resolved.

    Args:
        gh: The gh stub.
        body: The body file.
        login: The author's login.
        typename: The author's type.
    """
    gh.scenario["pages"] = [[thread(login=login, typename=typename)]]
    gh.write()
    status, out, _ = reply(body)
    assert status == 0
    assert out[1] == "resolved: PRRT_1"


def test_human_thread_is_not_resolved(gh: Gh, body: Path) -> None:
    """A thread a person started gets the reply but stays open, and the output says why."""
    gh.scenario["pages"] = [[thread(login="alice", typename="User")]]
    gh.write()
    status, out, _ = reply(body)
    assert status == 0
    assert out[1] == "not resolved: the thread was started by alice, not by a bot"
    assert len(gh.calls()) == 2


def test_resolved_thread_gets_the_reply_only(gh: Gh, body: Path) -> None:
    """A thread that is already resolved isn't resolved again."""
    gh.scenario["pages"] = [[thread(resolved=True)]]
    gh.write()
    status, out, _ = reply(body)
    assert status == 0
    assert out[1] == "not resolved: already resolved"


def test_thread_on_a_later_page(gh: Gh, body: Path) -> None:
    """Threads are read page by page until the comment's thread is found."""
    gh.scenario["pages"] = [
        [thread(comment_id=None, thread_id="PRRT_0"), thread(200, thread_id="PRRT_a")],
        [thread(101, thread_id="PRRT_b")],
    ]
    gh.write()
    status, out, _ = reply(body)
    assert status == 0
    assert out[1] == "resolved: PRRT_b"
    assert "cursor=1" in gh.calls()[1]["argv"]


def test_unknown_comment(gh: Gh, body: Path) -> None:
    """A comment that starts no thread of the PR is refused before any write."""
    status, out, err = reply(body, comment="999")
    assert (status, out) == (1, [])
    assert err == [
        "pr-reply: comment 999 doesn't start a review thread of o/r#7 "
        "(replies to replies aren't supported); see pr-reply --list"
    ]
    assert len(gh.calls()) == 1


# Ownership


def test_refuses_replies_on_other_peoples_prs(gh: Gh, body: Path) -> None:
    """On a PR the current gh user didn't open, the command neither replies nor resolves."""
    gh.scenario["author"] = "alice"
    gh.write()
    status, out, err = reply(body)
    assert (status, out) == (1, [])
    assert err == [
        "pr-reply: o/r#7 was opened by alice, not by agent: "
        "replies are only allowed on your own PRs"
    ]
    assert len(gh.calls()) == 1


def test_owner_match_ignores_case(gh: Gh, body: Path) -> None:
    """GitHub logins are case-insensitive."""
    gh.scenario["author"] = "Agent"
    gh.write()
    assert reply(body)[0] == 0


def test_refuses_replies_on_prs_of_deleted_users(gh: Gh, body: Path) -> None:
    """A PR without an author (a deleted account) isn't the current user's."""
    gh.scenario["author"] = None
    gh.write()
    status, _, err = reply(body)
    assert status == 1
    assert "opened by a deleted account" in err[0]


def test_missing_pr(gh: Gh, body: Path) -> None:
    """A PR that doesn't exist is reported."""
    gh.scenario["no_pr"] = True
    gh.write()
    status, _, err = reply(body)
    assert status == 1
    assert err == ["pr-reply: o/r#7 not found"]


# The body file


def test_refuses_a_symlink(gh: Gh, body: Path) -> None:
    """A symlink is refused, even to an ordinary file, and its content isn't printed."""
    link = body.parent / "link.md"
    link.symlink_to(body)
    status, out, err = reply(link)
    assert (status, out) == (1, [])
    assert err == [f"pr-reply: refused body file {link}: it is a symlink"]
    assert gh.calls() == []


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        ".env.local",
        "server.pem",
        "tls.KEY",
        "id_ed25519",
        "id_rsa.pub",
        ".netrc",
        "a.p12",
        ".vault-token",
        ".git-credentials",
        ".credentials.json",
        "credentials.tfrc.json",
        "kubeconfig",
        "prod.KubeConfig.yaml",
        "terraform.tfstate",
        "terraform.tfstate.backup",
        "secrets.md",
        "github_token.txt",
    ],
)
def test_refuses_secret_like_names(gh: Gh, tmp_path: Path, name: str) -> None:
    """Files with secret-like names are refused without printing their content.

    Args:
        gh: The gh stub.
        tmp_path: pytest's temporary directory.
        name: The file name.
    """
    path = tmp_path / name
    path.write_text("SECRET=hunter2\n")
    status, out, err = reply(path)
    assert (status, out) == (1, [])
    assert err == [f"pr-reply: refused body file {path}: its name looks like a secret"]
    assert "hunter2" not in "".join(err)
    assert gh.calls() == []


@pytest.mark.parametrize("sub", [".ssh/notes.md", ".config/gh/hosts.yml", ".gnupg/x"])
def test_refuses_secret_folders_in_home(
    gh: Gh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sub: str
) -> None:
    """Files under the home folder's secret folders are refused.

    Args:
        gh: The gh stub.
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's monkeypatch fixture.
        sub: The path below the home folder.
    """
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    path = home / sub
    path.parent.mkdir(parents=True)
    path.write_text("token: hunter2\n")
    status, _, err = reply(path)
    assert status == 1
    assert err == [f"pr-reply: refused body file {path}: it is in a secret folder"]
    assert gh.calls() == []


def test_secret_folders_of_both_homes() -> None:
    """``~/`` expands to the account's home folder too, whatever HOME says."""
    folders = pr_reply.secret_folders({"HOME": "/elsewhere", "PR_REPLY_DENY_DIRS": "~/p"})
    account = Path(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))
    assert folders == [Path("/elsewhere/p"), account / "p"]


def test_secret_folders_are_listed_once() -> None:
    """HOME equal to the account's home folder gives each folder once."""
    account = pwd.getpwuid(os.getuid()).pw_dir
    folders = pr_reply.secret_folders({"HOME": account, "PR_REPLY_DENY_DIRS": "~/p:~/p"})
    assert folders == [Path(os.path.realpath(account)) / "p"]


def test_secret_folders_without_deny_dirs() -> None:
    """Without PR_REPLY_DENY_DIRS there are no extra folders (hidden folders are refused anyway)."""
    assert pr_reply.secret_folders({"HOME": "/elsewhere"}) == []


def test_secret_folders_without_account_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """An account missing from the password database (e.g. a container) falls back to HOME.

    Args:
        monkeypatch: pytest's monkeypatch fixture.
    """

    def missing(uid: int) -> pwd.struct_passwd:
        raise KeyError(uid)

    monkeypatch.setattr(pwd, "getpwuid", missing)
    folders = pr_reply.secret_folders({"HOME": "/elsewhere", "PR_REPLY_DENY_DIRS": "~/p:~"})
    assert folders == [Path("/elsewhere/p"), Path("/elsewhere")]


def test_deny_dirs_are_resolved(gh: Gh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A PR_REPLY_DENY_DIRS entry that is a symlink protects the folder it leads to."""
    real = tmp_path / "private"
    real.mkdir()
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    path = real / "a.md"
    path.write_text("x\n")
    monkeypatch.setenv("PR_REPLY_DENY_DIRS", str(tmp_path / "link"))
    status, _, err = reply(path)
    assert status == 1
    assert err == [f"pr-reply: refused body file {path}: it is in a secret folder"]
    assert gh.calls() == []


@pytest.mark.parametrize("entry", ["relative/dir", "~bob/private", "./x"])
def test_deny_dirs_must_be_absolute(
    gh: Gh, body: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """Relative and ``~user`` entries in PR_REPLY_DENY_DIRS are usage errors (exit 2).

    Args:
        gh: The gh stub.
        body: The body file.
        monkeypatch: pytest's monkeypatch fixture.
        entry: The entry.
    """
    monkeypatch.setenv("PR_REPLY_DENY_DIRS", f"/abs:{entry}")
    with pytest.raises(SystemExit) as exc:
        reply(body)
    assert exc.value.code == 2
    assert gh.calls() == []


def test_extra_deny_folders(gh: Gh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PR_REPLY_DENY_DIRS adds folders (colon-separated, ~ expanded, empty parts ignored)."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PR_REPLY_DENY_DIRS", f"::~/Work/private:{tmp_path / 'other'}")
    for sub in (home / "Work" / "private" / "a.md", tmp_path / "other" / "b.md"):
        sub.parent.mkdir(parents=True)
        sub.write_text("x\n")
        status, _, err = reply(sub)
        assert status == 1
        assert err == [f"pr-reply: refused body file {sub}: it is in a secret folder"]
    assert gh.calls() == []


def test_secret_folders_without_home() -> None:
    """Without HOME, ``~/`` still expands to the account's home folder."""
    folders = pr_reply.secret_folders({"PR_REPLY_DENY_DIRS": "~/p"})
    assert folders == [Path(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)) / "p"]


def test_refuses_a_secret_folder_reached_through_a_symlinked_folder(
    gh: Gh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path through a symlinked folder is checked where it really leads."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "notes.md").write_text("x\n")
    monkeypatch.setenv("HOME", str(home))
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "keys").symlink_to(home / ".ssh", target_is_directory=True)
    path = tmp_path / "work" / "keys" / "notes.md"
    status, _, err = reply(path)
    assert status == 1
    assert err == [f"pr-reply: refused body file {path}: it is in a secret folder"]


@pytest.mark.parametrize(
    "path",
    [
        "/proc/self/environ",
        "/home/x/.aws/notes",
        "/srv/a/.kube/c.md",
        "/home/x/.claude-academic/notes.md",
        "/home/x/.docker/config.json",
        "/home/x/.azure/a.md",
    ],
)
def test_refuses_system_and_credential_folders(path: str) -> None:
    """Paths under /proc or in hidden folders (.aws, .kube, .claude-*, .docker, ...) are refused.

    Args:
        path: The path.
    """
    assert pr_reply.secret_reason(Path(path), Path(path), []) == "it is in a secret folder"


def test_git_and_github_folders_are_fine(gh: Gh, tmp_path: Path) -> None:
    """Body files in a clone's .git or .github folder are fine (agents write them there)."""
    for sub in (".git/R620.md", ".github/reply.md"):
        path = tmp_path / "clone" / sub
        path.parent.mkdir(parents=True)
        path.write_text("Fixed.\n")
        assert reply(path)[0] == 0


@pytest.mark.parametrize(
    "sub", [".git/config", ".git/modules/sub/config", ".git/config.worktree", ".git/FETCH_HEAD"]
)
def test_refuses_git_config_files(gh: Gh, tmp_path: Path, sub: str) -> None:
    """Git's config files (remote URLs, extra headers with tokens) are refused even in .git.

    Args:
        gh: The gh stub.
        tmp_path: pytest's temporary directory.
        sub: The path below the clone.
    """
    path = tmp_path / "clone" / sub
    path.parent.mkdir(parents=True)
    path.write_text("[remote]\n\turl = https://x-access-token:hunter2@github.com/o/r\n")
    status, _, err = reply(path)
    assert status == 1
    assert err == [f"pr-reply: refused body file {path}: its name looks like a secret"]
    assert "hunter2" not in "".join(err)
    assert gh.calls() == []


def test_refuses_hard_links(gh: Gh, body: Path) -> None:
    """A file with a second hard link may be a secret file under another name."""
    os.link(body, body.parent / "second.md")
    status, _, err = reply(body)
    assert status == 1
    assert err == [f"pr-reply: refused body file {body}: it has more than one hard link"]
    assert gh.calls() == []


def test_refuses_a_parent_swapped_for_a_symlink(
    gh: Gh, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parent folder swapped for a symlink to a secret folder after the checks is caught."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "notes.md").write_text("hunter2\n")
    monkeypatch.setenv("HOME", str(home))
    folder = tmp_path / "d"
    folder.mkdir()
    (folder / "notes.md").write_text("harmless\n")
    real_open = os.open

    def swap_then_open(path: str, flags: int, *args: int) -> int:
        (folder / "notes.md").unlink()
        folder.rmdir()
        folder.symlink_to(home / ".ssh", target_is_directory=True)
        return real_open(path, flags, *args)

    monkeypatch.setattr(os, "open", swap_then_open)
    path = folder / "notes.md"
    status, _, err = reply(path)
    assert status == 1
    assert err == [f"pr-reply: refused body file {path}: it changed while it was read"]
    assert gh.calls() == []


def no_proc(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make /proc/self/fd look missing, as on macOS.

    Args:
        monkeypatch: pytest's monkeypatch fixture.
    """
    real_readlink = os.readlink

    def readlink(path: str) -> str:
        if path.startswith("/proc/self/fd/"):
            raise FileNotFoundError(path)
        return real_readlink(path)

    monkeypatch.setattr(os, "readlink", readlink)


def test_refuses_without_a_kernel_path(gh: Gh, body: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without /proc/self/fd and F_GETPATH, the opened file can't be checked: refused.

    Args:
        gh: The gh stub.
        body: The body file.
        monkeypatch: pytest's monkeypatch fixture.
    """
    no_proc(monkeypatch)
    monkeypatch.delattr(fcntl, "F_GETPATH", raising=False)
    status, _, err = reply(body)
    assert status == 1
    assert err == [f"pr-reply: refused body file {body}: can't check which file it opened"]
    assert gh.calls() == []


@pytest.mark.parametrize("secret", [False, True])
def test_kernel_path_from_f_getpath(
    gh: Gh, body: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, secret: bool
) -> None:
    """Without /proc/self/fd (macOS), F_GETPATH tells which file was opened.

    Args:
        gh: The gh stub.
        body: The body file.
        tmp_path: pytest's temporary directory.
        monkeypatch: pytest's monkeypatch fixture.
        secret: Whether the opened file is in a secret folder (swapped after the checks).
    """
    no_proc(monkeypatch)
    opened = tmp_path / ".ssh" / "notes.md" if secret else body
    monkeypatch.setattr(fcntl, "F_GETPATH", 50, raising=False)

    def fake_fcntl(fd: int, cmd: int, arg: bytes) -> bytes:
        assert (cmd, len(arg)) == (50, 1024)
        return os.fsencode(opened).ljust(len(arg), b"\0")

    monkeypatch.setattr(fcntl, "fcntl", fake_fcntl)
    status, _, err = reply(body)
    if secret:
        assert status == 1
        assert err == [f"pr-reply: refused body file {body}: it changed while it was read"]
    else:
        assert (status, err) == (0, [])


def test_f_getpath_failure(gh: Gh, body: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An F_GETPATH that fails counts as no kernel path: refused.

    Args:
        gh: The gh stub.
        body: The body file.
        monkeypatch: pytest's monkeypatch fixture.
    """
    no_proc(monkeypatch)
    monkeypatch.setattr(fcntl, "F_GETPATH", 50, raising=False)

    def broken(fd: int, cmd: int, arg: bytes) -> bytes:
        raise OSError(errno.EBADF, "bad")

    monkeypatch.setattr(fcntl, "fcntl", broken)
    status, _, err = reply(body)
    assert status == 1
    assert err == [f"pr-reply: refused body file {body}: can't check which file it opened"]


def test_realpath_failure(gh: Gh, body: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A path that can't be resolved (e.g. a folder removed meanwhile) is refused cleanly."""

    def broken(path: str) -> str:
        raise FileNotFoundError(errno.ENOENT, "gone", path)

    monkeypatch.setattr(os.path, "realpath", broken)
    status, _, err = reply(body)
    assert status == 1
    assert err == [f"pr-reply: refused body file {body}: can't read it (ENOENT)"]


def test_refuses_a_large_file(gh: Gh, body: Path) -> None:
    """Files over 64 KiB are refused."""
    body.write_text("a" * (pr_reply.MAX_BYTES + 1))
    status, _, err = reply(body)
    assert status == 1
    assert err == [f"pr-reply: refused body file {body}: it is larger than 64 KiB"]
    assert gh.calls() == []


def test_accepts_a_file_of_64_kib(gh: Gh, body: Path) -> None:
    """A body of exactly 64 KiB is fine."""
    body.write_text("a" * pr_reply.MAX_BYTES)
    assert reply(body)[0] == 0


def test_refuses_a_file_that_grows_while_read(
    gh: Gh, body: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The size limit holds for what is read, not only for what fstat said."""
    body.write_text("a" * (pr_reply.MAX_BYTES + 10))
    real_fstat = os.fstat

    def small_fstat(fd: int) -> os.stat_result:
        result = real_fstat(fd)
        values = list(result)
        values[stat.ST_SIZE] = 1
        return os.stat_result(values)

    monkeypatch.setattr(os, "fstat", small_fstat)
    status, _, err = reply(body)
    assert status == 1
    assert err[0].endswith("it is larger than 64 KiB")


def test_refuses_non_utf8(gh: Gh, body: Path) -> None:
    """Files that aren't UTF-8 text are refused without printing their content."""
    body.write_bytes(b"caf\xe9 hunter2\n")
    status, _, err = reply(body)
    assert status == 1
    assert err == [f"pr-reply: refused body file {body}: it isn't UTF-8 text"]


def test_refuses_nul_bytes(gh: Gh, body: Path) -> None:
    """Text with NUL bytes is refused like binary content."""
    body.write_bytes(b"a\x00b\n")
    status, _, err = reply(body)
    assert status == 1
    assert err == [f"pr-reply: refused body file {body}: it isn't UTF-8 text"]


def test_refuses_an_empty_body(gh: Gh, body: Path) -> None:
    """A body of only whitespace is refused."""
    body.write_text(" \n\n")
    status, _, err = reply(body)
    assert status == 1
    assert err == [f"pr-reply: refused body file {body}: it is empty"]


def test_refuses_a_missing_file(gh: Gh, tmp_path: Path) -> None:
    """A file that doesn't exist is reported."""
    path = tmp_path / "missing.md"
    status, _, err = reply(path)
    assert status == 1
    assert err[0].startswith(f"pr-reply: refused body file {path}: can't read it (")


def test_refuses_a_folder(gh: Gh, tmp_path: Path) -> None:
    """A folder isn't a regular file."""
    status, _, err = reply(tmp_path)
    assert status == 1
    assert err == [f"pr-reply: refused body file {tmp_path}: it isn't a regular file"]


def test_refuses_a_fifo(gh: Gh, tmp_path: Path) -> None:
    """A FIFO isn't a regular file, and the command doesn't wait for a writer."""
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    status, _, err = reply(fifo)
    assert status == 1
    assert err == [f"pr-reply: refused body file {fifo}: it isn't a regular file"]


def test_refuses_a_file_swapped_for_a_fifo(
    gh: Gh, body: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The regular-file check also holds for the opened file (fstat), not only for lstat."""
    real_fstat = os.fstat

    def fifo_fstat(fd: int) -> os.stat_result:
        values = list(real_fstat(fd))
        values[stat.ST_MODE] = stat.S_IFIFO | 0o600
        return os.stat_result(values)

    monkeypatch.setattr(os, "fstat", fifo_fstat)
    status, _, err = reply(body)
    assert status == 1
    assert err == [f"pr-reply: refused body file {body}: it isn't a regular file"]


def test_refuses_a_file_swapped_for_a_symlink(
    gh: Gh, body: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the file becomes a symlink after the check, opening it fails (O_NOFOLLOW)."""
    target = body.parent / "other.md"
    target.write_text("x\n")
    real_open = os.open

    def swap_then_open(path: str, flags: int, *args: int) -> int:
        os.remove(path)
        os.symlink(target, path)
        return real_open(path, flags, *args)

    monkeypatch.setattr(os, "open", swap_then_open)
    status, _, err = reply(body)
    assert status == 1
    assert err[0].startswith(f"pr-reply: refused body file {body}: can't read it (")


def test_relative_body_path(gh: Gh, body: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A relative path is read from the current folder."""
    monkeypatch.chdir(body.parent)
    status, _, _ = reply(Path(body.name))
    assert status == 0
    assert json.loads(gh.calls()[1]["stdin"])["body"] == body.read_text()


# Listing threads


def test_list_open_threads(gh: Gh) -> None:
    """--list prints the open threads: first comment ID, author, kind, path and line."""
    gh.scenario["author"] = "alice"
    gh.scenario["pages"] = [
        [
            thread(101),
            thread(102, "alice", "User", path="README.md", line=None, thread_id="PRRT_2"),
            thread(103, resolved=True, thread_id="PRRT_3"),
            thread(None, thread_id="PRRT_4"),
        ],
        [thread(104, "Copilot", "Bot", path="a b.py", line=3, thread_id="PRRT_5")],
    ]
    gh.write()
    status, out, err = run("--repo", "o/r", "--pr", "7", "--list")
    assert (status, err) == (0, [])
    assert out == [
        "COMMENT\tAUTHOR\tKIND\tPATH",
        "101\tsourcery-ai\tbot\tsrc/app.py:12",
        "102\talice\tuser\tREADME.md",
        "104\tCopilot\tbot\ta b.py:3",
    ]
    assert all(c["argv"][:2] == ["api", "graphql"] for c in gh.calls())


def test_list_without_open_threads(gh: Gh) -> None:
    """--list says so when no thread is open."""
    gh.scenario["pages"] = [[thread(resolved=True)]]
    gh.write()
    status, out, _ = run("--repo", "o/r", "--pr", "7", "--list")
    assert status == 0
    assert out == ["no open review threads on o/r#7"]


def test_list_deleted_author(gh: Gh) -> None:
    """A comment of a deleted account shows as ghost."""
    node = thread(101)
    node["comments"]["nodes"][0]["author"] = None
    gh.scenario["pages"] = [[node]]
    gh.write()
    _, out, _ = run("--repo", "o/r", "--pr", "7", "--list")
    assert out[1] == "101\tghost\tuser\tsrc/app.py:12"


# gh failures


def test_query_failure(gh: Gh, body: Path) -> None:
    """A failing query is reported with gh's message."""
    gh.scenario["fail"] = {"query": "GraphQL: Could not resolve to a Repository"}
    gh.write()
    status, out, err = reply(body)
    assert (status, out) == (1, [])
    assert err == ["pr-reply: gh failed: GraphQL: Could not resolve to a Repository"]


def test_reply_failure(gh: Gh, body: Path) -> None:
    """A failing reply is reported, and the thread isn't resolved."""
    gh.scenario["fail"] = {"reply": "HTTP 422"}
    gh.write()
    status, out, err = reply(body)
    assert (status, out) == (1, [])
    assert err == ["pr-reply: gh failed: HTTP 422"]
    assert len(gh.calls()) == 2


def test_resolve_failure(gh: Gh, body: Path) -> None:
    """A failing resolve after a reply exits with 1 and keeps the reply's line."""
    gh.scenario["fail"] = {"resolve": "HTTP 403"}
    gh.write()
    status, out, err = reply(body)
    assert status == 1
    assert out == ["replied: https://github.com/o/r/pull/7#discussion_r9"]
    assert err == ["pr-reply: gh failed: HTTP 403"]


def test_resolve_not_confirmed(gh: Gh, body: Path) -> None:
    """A resolve that GitHub doesn't confirm counts as failed."""
    gh.scenario["resolve"] = {"data": {"resolveReviewThread": {"thread": {"isResolved": False}}}}
    gh.write()
    status, _, err = reply(body)
    assert status == 1
    assert err == ["pr-reply: GitHub didn't confirm that thread PRRT_1 is resolved"]


def test_unexpected_answer(gh: Gh, body: Path) -> None:
    """An answer that isn't the expected JSON is reported."""
    gh.scenario["raw"] = "not json"
    gh.write()
    status, _, err = reply(body)
    assert status == 1
    assert err == ["pr-reply: unexpected answer from gh"]


def test_unexpected_query_shape(gh: Gh, body: Path) -> None:
    """JSON without the expected fields is reported."""
    gh.scenario["raw"] = '{"data": {}}'
    gh.write()
    status, _, err = reply(body)
    assert status == 1
    assert err == ["pr-reply: unexpected answer from gh"]


def test_unexpected_resolve_answer(gh: Gh, body: Path) -> None:
    """A resolve answer without the expected fields counts as not confirmed."""
    gh.scenario["resolve"] = {"errors": [{"message": "x"}]}
    gh.write()
    status, _, err = reply(body)
    assert status == 1
    assert err == ["pr-reply: GitHub didn't confirm that thread PRRT_1 is resolved"]


def test_unexpected_reply_answer(gh: Gh, body: Path) -> None:
    """A reply answer without a URL is reported, and the thread isn't resolved."""
    gh.scenario["reply_out"] = "[]"
    gh.write()
    status, _, err = reply(body)
    assert status == 1
    assert err == ["pr-reply: unexpected answer from gh"]
    assert len(gh.calls()) == 2


def test_gh_failure_without_message(gh: Gh, body: Path) -> None:
    """A gh failure without a message still says that gh failed."""
    gh.scenario["fail"] = {"query": ""}
    gh.write()
    _, _, err = reply(body)
    assert err == ["pr-reply: gh failed: exit status 1"]


def test_gh_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: Path) -> None:
    """Without gh on PATH, the command says so."""
    monkeypatch.setenv("PATH", str(tmp_path))
    status, _, err = reply(body)
    assert status == 1
    assert err == ["pr-reply: gh not found on PATH"]


# Usage


@pytest.mark.parametrize(
    "argv",
    [
        ["--repo", "o/r", "--pr", "7"],
        ["--repo", "o/r", "--pr", "7", "--comment", "1"],
        ["--repo", "o/r", "--pr", "7", "--body-file", "x"],
        ["--repo", "o/r", "--pr", "7", "--list", "--comment", "1"],
        ["--repo", "o/r", "--pr", "7", "--list", "--no-resolve"],
        ["--repo", "o/r/x", "--pr", "7", "--list"],
        ["--repo", "-o/r", "--pr", "7", "--list"],
        ["--repo", "o/r", "--pr", "0", "--list"],
        ["--repo", "o/r", "--pr", "x", "--list"],
        ["--repo", "o/r", "--pr", "7", "--comment", "-1", "--body-file", "x"],
    ],
)
def test_usage_errors(gh: Gh, argv: list[str]) -> None:
    """Usage errors exit with 2 before any gh call.

    Args:
        gh: The gh stub.
        argv: Command-line arguments.
    """
    with pytest.raises(SystemExit) as exc:
        pr_reply.main(argv)
    assert exc.value.code == 2
    assert gh.calls() == []


# Entry point


def test_entry_point_runs_the_module(gh: Gh, body: Path) -> None:
    """The bin/ entry point runs the module, prints to stdout and passes the exit status on."""
    result = subprocess.run(
        [sys.executable, str(ENTRY), "--repo", "o/r", "--pr", "7", "--list"],
        capture_output=True,
        text=True,
        check=False,
        env=gh.env(),
    )
    assert result.returncode == 0
    assert result.stdout.splitlines()[1] == "101\tsourcery-ai\tbot\tsrc/app.py:12"


def test_entry_point_errors_go_to_stderr(gh: Gh, tmp_path: Path) -> None:
    """Errors go to stderr."""
    result = subprocess.run(
        [
            sys.executable,
            str(ENTRY),
            *("--repo", "o/r", "--pr", "7", "--comment", "1", "--body-file"),
            str(tmp_path / "missing.md"),
        ],
        capture_output=True,
        text=True,
        check=False,
        env=gh.env(),
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "refused body file" in result.stderr


def test_main_prints_to_stdout(gh: Gh, capsys: pytest.CaptureFixture[str]) -> None:
    """Without output functions, main prints to stdout and stderr."""
    assert pr_reply.main(["--repo", "o/r", "--pr", "7", "--list"]) == 0
    assert "sourcery-ai" in capsys.readouterr().out
    assert (
        pr_reply.main(["--repo", "o/r", "--pr", "7", "--comment", "1", "--body-file", "/nope"]) == 1
    )
    assert "refused" in capsys.readouterr().err
