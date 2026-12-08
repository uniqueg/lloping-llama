"""Tests of the profile gate's protected-branch check for ``gh api`` writes.

Ref updates (``git/refs``) and contents writes (``contents/<path>``) to a
repository's default branch or a protected branch are denied in every
profile, as ``git push`` is. Most tests run with the GitHub lookup failing
(see conftest), so the fallback branches (``main``, ``master``, ``dev``,
``release/*``) count as protected; the lookup tests replace ``gh_read`` with
a fake, so no test calls gh or the network.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import git
from test_profile_gate_branches import PROFILES, commit, run, verdict

import profile_gate as pg

REFS = "repos/you/tool/git/refs"
CONTENTS = "repos/you/tool/contents/README.md"
ORIGIN = "git@github.com:you/tool.git"


@pytest.fixture
def config(tmp_path: Path) -> Path:
    """Write the profiles file of these tests.

    Args:
        tmp_path: The test's directory.

    Returns:
        The file's path.
    """
    path = tmp_path / "profiles.yaml"
    path.write_text(PROFILES, encoding="utf-8")
    return path


def write(directory: Path, name: str, text: str) -> None:
    """Write a body file for ``--input``.

    Args:
        directory: The working directory of the command.
        name: The file name.
        text: The file's content.
    """
    (directory / name).write_text(text, encoding="utf-8")


# git/refs


@pytest.mark.parametrize(
    "args",
    [
        f"-X PATCH {REFS}/heads/main -f sha=abc",
        f"-XPATCH {REFS}/heads/main -f sha=abc",
        f"--method PATCH {REFS}/heads/dev -F sha=abc -F force=true",
        f"--method=patch {REFS}/heads/release/1.0 --raw-field sha=abc",
        f"-X PATCH /{REFS}/heads/main/ -f sha=abc",
        f"-X PATCH {REFS}/heads/ma%69n -f sha=abc",
        f"-X PATCH {REFS}/HEADS/master -f sha=abc",
        f"-X PATCH {REFS}/heads/main --input sha.json",
        f"-X DELETE {REFS}/heads/main",
        f"-X DELETE https://api.github.com/{REFS}/heads/dev",
        f"{REFS} -f ref=refs/heads/main -f sha=abc",
        f"-X POST {REFS} --raw-field ref=refs/heads/master --raw-field sha=abc",
        f"{REFS} --field ref=refs/heads/main -F sha=abc",
        f"{REFS} -f ref=refs/heads/feat -f ref=refs/heads/main -f sha=abc",
        f"{REFS} -f ref=heads/main -f sha=abc",
        f"{REFS} -f ref=main -f sha=abc",
        f"{REFS} --input ref-main.json",
        f"{REFS} -f ref=refs/heads/feat --input ref-main.json",
        f"{REFS} -F ref=@ref.txt -f sha=abc",
    ],
    ids=[
        "patch",
        "patch-cluster",
        "method-dev",
        "method-eq-release",
        "trailing-slash",
        "percent-encoded",
        "heads-upper",
        "patch-input",
        "delete",
        "delete-url",
        "post-ref",
        "post-raw-field",
        "post-field",
        "post-two-refs",
        "post-heads-ref",
        "post-bare-ref",
        "post-input",
        "post-field-and-input",
        "post-ref-file",
    ],
)
def test_ref_updates_of_protected_branches_are_denied(
    tmp_path: Path, config: Path, args: str
) -> None:
    """Creating, moving or deleting a protected branch through git/refs is denied."""
    write(tmp_path, "sha.json", '{"sha": "abc"}')
    write(tmp_path, "ref-main.json", '{"ref": "refs/heads/main", "sha": "abc"}')
    write(tmp_path, "ref.txt", "refs/heads/main\n")
    result = run(f"gh api {args}", tmp_path, config)
    assert verdict(result) == "deny", args
    assert result is not None
    assert "never" in result[1], args


@pytest.mark.parametrize(
    "args",
    [
        f"-X PATCH {REFS}/heads/feat -f sha=abc",
        f"-X PATCH {REFS}/heads/feat --input sha.json",
        f"-X DELETE {REFS}/heads/feat",
        f"-X DELETE {REFS}/tags/v1",
        f"{REFS} -f ref=refs/heads/feat -f sha=abc",
        f"{REFS} -f ref=refs/tags/main -f sha=abc",
        f"{REFS} -f ref=refs/notes/main -f sha=abc",
        f"{REFS} --input ref-feat.json",
        f"{REFS}/heads/main",
        f"-X GET {REFS}/heads/main",
    ],
)
def test_ref_updates_of_other_branches_pass(tmp_path: Path, config: Path, args: str) -> None:
    """Feature branches, tags, other refs and reads pass."""
    write(tmp_path, "sha.json", '{"sha": "abc"}')
    write(tmp_path, "ref-feat.json", '{"ref": "refs/heads/feat", "sha": "abc"}')
    assert run(f"gh api {args}", tmp_path, config) is None, args


def test_deny_names_the_branch(tmp_path: Path, config: Path) -> None:
    """The reason names the call, the branch and what to do instead."""
    assert run(f"gh api -X DELETE {REFS}/heads/main", tmp_path, config) == (
        "deny",
        f"profile-gate: gh api DELETE {REFS}/heads/main to you/tool updates main, the default "
        "branch or a protected branch: never push to these; push a feature branch and open a PR",
    )


# contents


@pytest.mark.parametrize(
    "args",
    [
        f"-X PUT {CONTENTS} -f message=x -f content=eA==",
        f"--method PUT {CONTENTS} -f message=x -f content=eA== -f branch=main",
        f"-XPUT {CONTENTS} -F branch=dev -f message=x",
        f"-X PUT {CONTENTS} --raw-field branch=release/2 -f message=x",
        f"-X PUT {CONTENTS} --field branch=master -f message=x",
        f"-X PUT {CONTENTS} -f branch=feat -f branch=main -f message=x",
        f"-X DELETE {CONTENTS} -f message=x -f sha=abc",
        f"-X DELETE {CONTENTS} -f message=x -f sha=abc -f branch=main",
        f"-X PUT {CONTENTS} --input put.json",
        f"-X PUT {CONTENTS} --input put-main.json",
        f"-X PUT {CONTENTS} --input put-twice.json",
        f"-X DELETE {CONTENTS} --input put.json",
        # With --input, gh sends the fields as query parameters: the body counts
        f"-X PUT {CONTENTS} -f branch=feat --input put.json",
        f"-X PUT {CONTENTS} -F branch=@branch.txt -f message=x",
        "-X PUT repos/you/tool/contents/docs/a/b.md -f message=x",
    ],
    ids=[
        "put-no-branch",
        "put-main",
        "put-cluster-dev",
        "put-raw-release",
        "put-field-master",
        "put-two-branches",
        "delete-no-branch",
        "delete-main",
        "input-no-branch",
        "input-main",
        "input-duplicate-key",
        "delete-input-no-branch",
        "field-and-input-no-branch",
        "branch-file",
        "nested-path",
    ],
)
def test_contents_writes_to_protected_branches_are_denied(
    tmp_path: Path, config: Path, args: str
) -> None:
    """Contents writes without a branch (the default branch) or to a protected one are denied."""
    write(tmp_path, "put.json", '{"message": "x", "content": "eA=="}')
    write(tmp_path, "put-main.json", '{"message": "x", "branch": "main"}')
    write(tmp_path, "put-twice.json", '{"branch": "feat", "branch": "main"}')
    write(tmp_path, "branch.txt", "main\n")
    result = run(f"gh api {args}", tmp_path, config)
    assert verdict(result) == "deny", args


def test_contents_without_branch_names_the_default_branch(tmp_path: Path, config: Path) -> None:
    """A contents write without a branch says it writes to the default branch."""
    result = run(f"gh api -X PUT {CONTENTS} -f message=x", tmp_path, config)
    assert result is not None
    assert "updates the default branch (no branch given)" in result[1]


@pytest.mark.parametrize(
    "args",
    [
        f"-X PUT {CONTENTS} -f branch=feat -f message=x -f content=eA==",
        f"-X DELETE {CONTENTS} -F branch=feat -f message=x -f sha=abc",
        f"-X PUT {CONTENTS} --input put-feat.json",
        f"-X PUT {CONTENTS} -F branch=@branch.txt -f message=x",
        f"{CONTENTS}",
        f"{CONTENTS} -X GET -f ref=main",
    ],
)
def test_contents_writes_to_other_branches_pass(tmp_path: Path, config: Path, args: str) -> None:
    """Contents writes to feature branches and reads pass."""
    write(tmp_path, "put-feat.json", '{"message": "x", "branch": "feat"}')
    write(tmp_path, "branch.txt", "feat\n")
    assert run(f"gh api {args}", tmp_path, config) is None, args


# Targets the gate can't read


@pytest.mark.parametrize(
    ("args", "why"),
    [
        pytest.param(
            f"-X PUT {CONTENTS} --input missing.json", "isn't a regular file", id="missing-input"
        ),
        pytest.param(f"-X PUT {CONTENTS} --input -", "from stdin", id="stdin"),
        pytest.param(f"-X PUT {CONTENTS} --input list.json", "isn't a JSON object", id="json-list"),
        pytest.param(f"-X PUT {CONTENTS} --input broken.json", "isn't JSON", id="broken-json"),
        pytest.param(
            f"-X PUT {CONTENTS} --input null-branch.json",
            "branch in 'null-branch.json' isn't a branch name",
            id="null-branch",
        ),
        pytest.param(
            f'-X PUT {CONTENTS} -f branch="$B" -f message=x',
            "'$B' isn't expanded",
            id="variable-value",
        ),
        pytest.param(
            f"-X PUT {CONTENTS} -f branch= -f message=x", "'' isn't expanded", id="empty-value"
        ),
        pytest.param(
            f'-X PUT {CONTENTS} -f "$K=main" -f message=x',
            "field '$K=main' isn't expanded",
            id="variable-name",
        ),
        pytest.param(
            f"-X PUT {CONTENTS} -F branch=@missing.txt",
            "cannot read 'missing.txt'",
            id="missing-file-value",
        ),
        pytest.param(
            f"-X PUT {CONTENTS} -F branch=null", "null isn't a branch name", id="json-null"
        ),
        pytest.param(
            f"-X PUT {CONTENTS} -F branch=true", "true isn't a branch name", id="json-true"
        ),
        pytest.param(f"-X PUT {CONTENTS} -F branch=12", "12 isn't a branch name", id="json-number"),
        pytest.param(f"{REFS} -f sha=abc", "no ref field", id="post-without-ref"),
        pytest.param(
            f'{REFS} -f ref="$REF" -f sha=abc', "'$REF' isn't expanded", id="variable-ref"
        ),
        pytest.param(
            f"{REFS} --input missing.json", "isn't a regular file", id="refs-missing-input"
        ),
        pytest.param(
            f"{REFS} --input null-branch.json",
            "ref in 'null-branch.json' isn't a branch name",
            id="null-ref",
        ),
        pytest.param(
            f"-X PATCH {REFS} -f sha=abc", "no ref in the endpoint", id="patch-without-ref"
        ),
        pytest.param(f"-X DELETE {REFS}", "no ref in the endpoint", id="delete-without-ref"),
    ],
)
def test_unreadable_targets_ask(tmp_path: Path, config: Path, args: str, why: str) -> None:
    """A branch the gate can't read asks, like an unclear git push target, and says why."""
    write(tmp_path, "list.json", "[1]")
    write(tmp_path, "broken.json", "{")
    write(tmp_path, "null-branch.json", '{"branch": null, "ref": 1}')
    result = run(f"gh api {args}", tmp_path, config)
    assert verdict(result) == "ask", args
    assert result is not None
    assert "cannot tell which branch" in result[1], args
    assert why in result[1], args


def test_contributors_keep_their_reason(tmp_path: Path, config: Path) -> None:
    """In a contributor repository the profile's deny comes first."""
    result = run("gh api -X DELETE repos/upstream-org/tool/git/refs/heads/main", tmp_path, config)
    assert result is not None
    assert result[0] == "deny"
    assert "contributors push to their fork only" in result[1]


# Placeholders and the clone


def test_placeholders(make_repo: Callable[..., Path], config: Path) -> None:
    """{owner}/{repo} resolve to the clone's repository, {branch} to its branch."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    endpoint = "repos/{owner}/{repo}/git/refs/heads"
    assert verdict(run(f"gh api -X PATCH {endpoint}/main -f sha=a", repo, config)) == "deny"
    assert run(f"gh api -X PATCH {endpoint}/{{branch}} -f sha=a", repo, config) is None
    contents = "repos/{owner}/{repo}/contents/a"
    assert run(f"gh api -X PUT {contents} -F branch={{branch}}", repo, config) is None
    # -f sends {branch} as it is
    result = run(f"gh api -X PUT {contents} -f branch={{branch}}", repo, config)
    assert verdict(result) is None
    git(repo, "checkout", "-q", "-b", "main")
    assert verdict(run(f"gh api -X PATCH {endpoint}/{{branch}} -f sha=a", repo, config)) == "deny"
    assert verdict(run(f"gh api -X PUT {contents} -F branch={{branch}}", repo, config)) == "deny"
    git(repo, "checkout", "-q", "--detach")
    result = run(f"gh api -X PATCH {endpoint}/{{branch}} -f sha=a", repo, config)
    assert verdict(result) == "ask"
    result = run(f"gh api -X PUT {contents} -F branch={{branch}}", repo, config)
    assert verdict(result) == "ask"


def test_remote_head_of_the_clone_counts(make_repo: Callable[..., Path], config: Path) -> None:
    """The default branch the clone records for the repository's remote is protected."""
    repo = make_repo(fork="git@github.com:me/tool.git", origin=ORIGIN)
    commit(repo)
    git(repo, "update-ref", "refs/remotes/origin/trunk", "HEAD")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    assert verdict(run(f"gh api -X DELETE {REFS}/heads/trunk", repo, config)) == "deny"
    # Another repository's call doesn't see this clone's HEAD
    other = "repos/you/other/git/refs/heads/trunk"
    assert run(f"gh api -X DELETE {other}", repo, config) is None


# GitHub lookups


def test_github_lookup_counts(
    tmp_path: Path, config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The API's default branch and protection count, as for git push."""

    def gh_read(endpoint: str, jq: str) -> tuple[bool, str]:
        if endpoint == "repos/you/tool":
            return True, "trunk"
        if endpoint.endswith("/rules/branches/stable"):
            return True, "pull_request"
        if "/rules/branches/" in endpoint:
            return True, ""
        return True, "false"

    monkeypatch.setattr(pg, "gh_read", gh_read)
    assert verdict(run(f"gh api -X DELETE {REFS}/heads/trunk", tmp_path, config)) == "deny"
    command = f"gh api {REFS} -f ref=refs/heads/stable -f sha=a"
    assert verdict(run(command, tmp_path, config)) == "deny"
    # The lookup works, so the fallback names don't count
    assert run(f"gh api -X PUT {CONTENTS} -f branch=main", tmp_path, config) is None


def test_by_id_routes_ask(tmp_path: Path, config: Path) -> None:
    """repositories/<id>/... names no repository: it asks, as before."""
    result = run("gh api -X DELETE repositories/1/git/refs/heads/feat", tmp_path, config)
    assert verdict(result) == "ask"


@pytest.mark.parametrize(
    "args",
    [
        f"-X PATCH {REFS}/heads/:branch -f sha=a",
        "-X PATCH repos/:owner/:repo/git/refs/heads/:branch -f sha=a",
        f"{REFS} -F ref=refs/heads/:branch -f sha=a",
        f"-X PUT {CONTENTS} -F branch=:branch -f message=m",
    ],
)
def test_legacy_branch_placeholder(make_repo: Callable[..., Path], config: Path, args: str) -> None:
    """Gh fills in :branch like {branch}, in the endpoint and in -F values."""
    repo = make_repo(origin=ORIGIN, initial="main")
    commit(repo)
    assert verdict(run(f"gh api {args}", repo, config)) == "deny", args
    git(repo, "checkout", "-q", "-b", "feat")
    assert run(f"gh api {args}", repo, config) is None, args


def test_legacy_placeholder_is_a_whole_word(make_repo: Callable[..., Path], config: Path) -> None:
    """:branches isn't the placeholder :branch."""
    repo = make_repo(origin=ORIGIN, initial="main")
    commit(repo)
    assert run(f"gh api -X PATCH {REFS}/heads/:branches -f sha=a", repo, config) is None


@pytest.mark.parametrize(
    "args",
    [
        f"-X PUT '{CONTENTS}?branch=main' -f branch=feat -f message=x",
        f"-X PUT '{CONTENTS}?ref=dev' -f branch=feat -f message=x",
        f"-X PUT {CONTENTS} -f branch=refs/heads/main -f message=x",
        f"-X PUT {CONTENTS} -f branch=heads/main -f message=x",
        f"'{REFS}?ref=refs/heads/main' -f ref=refs/heads/feat -f sha=a",
    ],
)
def test_query_strings_and_full_refs_count(tmp_path: Path, config: Path, args: str) -> None:
    """Branches in the endpoint's query string and full refs in branch fields count."""
    assert verdict(run(f"gh api {args}", tmp_path, config)) == "deny", args


def test_query_string_placeholders(make_repo: Callable[..., Path], config: Path) -> None:
    """Placeholders in the query string are filled in; other parameters don't count."""
    repo = make_repo(origin=ORIGIN, initial="main")
    commit(repo)
    command = f"gh api -X PUT '{CONTENTS}?x=main&branch=:branch' -f branch=feat"
    assert verdict(run(command, repo, config)) == "deny"
    git(repo, "checkout", "-q", "-b", "feat")
    assert run(command, repo, config) is None
    git(repo, "checkout", "-q", "--detach")
    assert verdict(run(command, repo, config)) == "ask"


def test_query_string_branch_alone_still_writes_default(tmp_path: Path, config: Path) -> None:
    """A branch in the query string doesn't stand in for the body's branch."""
    result = run(f"gh api -X PUT '{CONTENTS}?branch=feat' -f message=x", tmp_path, config)
    assert result is not None
    assert "the default branch (no branch given)" in result[1]


# Words the shell expands


@pytest.mark.parametrize(
    "args",
    [
        f"-X PUT {CONTENTS} -f message=m -f content=Zg== -fbranch={{feat,main}}",
        f"-X POST {REFS} -f sha=abc -fref=refs/heads/{{feat,main}}",
        f"-X PUT {CONTENTS} -f branch=feat -f{{message=m,branch=main}}",
        f"-X PUT {CONTENTS} -f message=m -f branch=ma?n",
        f"-X PUT {CONTENTS} -f message=m -f branch=ma*",
        f"-X PUT {CONTENTS} -f message=m -f branch=[m]ain",
        f"-X PUT {CONTENTS} -f branch=feat -f bra?ch=main",
        f"-X PATCH {REFS}/heads/{{feat,main}} -f sha=abc",
        f"-X PATCH {REFS}/heads/ma* -f sha=abc",
        f"-X PATCH {REFS}/heads/ma[i]n -f sha=abc",
        "-X POST repos/you/tool/merges -f head=x -f base=ma?n",
    ],
    ids=[
        "brace-branch",
        "brace-ref",
        "brace-fields",
        "glob-question",
        "glob-star",
        "glob-bracket",
        "glob-in-name",
        "brace-endpoint",
        "star-endpoint",
        "bracket-endpoint",
        "glob-base",
    ],
)
def test_shell_expansions_ask(tmp_path: Path, config: Path, args: str) -> None:
    """Brace expansions and globs that may name another branch ask."""
    result = run(f"gh api {args}", tmp_path, config)
    assert verdict(result) == "ask", args
    assert result is not None
    assert "the shell may expand" in result[1], args


def test_endpoint_glob_that_matches_a_file_asks(tmp_path: Path, config: Path) -> None:
    """A ? in the endpoint is a query unless the shell finds a file it matches."""
    command = f"gh api -X PATCH {REFS}/heads/ma?n -f sha=abc"
    assert run(command, tmp_path, config) is None
    target = tmp_path / REFS / "heads" / "main"
    target.parent.mkdir(parents=True)
    target.touch()
    result = run(command, tmp_path, config)
    assert verdict(result) == "ask"
    assert result is not None
    assert "the shell may expand" in result[1]


@pytest.mark.parametrize(
    "args",
    [
        f"-X PUT {CONTENTS} -f branch=feat -f message=why?",
        f"-X PUT {CONTENTS} -f branch=feat -f message=a*b",
        f"-X PUT '{CONTENTS}?x=1' -f branch=feat -f message=m",
    ],
)
def test_globs_in_other_values_pass(tmp_path: Path, config: Path, args: str) -> None:
    """Globs in values that name no branch, and query strings, pass."""
    assert run(f"gh api {args}", tmp_path, config) is None, args


def test_expansions_still_deny_protected_branches(tmp_path: Path, config: Path) -> None:
    """A protected branch the gate can read still denies."""
    command = f"gh api -X PUT {CONTENTS} -f branch=main -f branch=ma?n -f message=m"
    assert verdict(run(command, tmp_path, config)) == "deny"


# Earlier commands of the same line


@pytest.mark.parametrize(
    "command",
    [
        f"cp other.json f.json && gh api -X PUT {CONTENTS} --input f.json",
        f"ln -sf other.json f.json; gh api -X PUT {CONTENTS} --input f.json",
        f"printf main > b.txt && gh api -X PUT {CONTENTS} -F branch=@b.txt -f message=m",
        f"cat other.json | gh api -X PUT {CONTENTS} --input f.json",
        f"gh api -X PUT {CONTENTS} --input f.json -f x=\"$(cp other.json f.json)\"",
        f"true; gh api {REFS} --input ref.json",
    ],
)
def test_files_after_earlier_commands_ask(tmp_path: Path, config: Path, command: str) -> None:
    """A branch read from a file that an earlier command may change asks."""
    write(tmp_path, "f.json", '{"message": "x", "branch": "feat"}')
    write(tmp_path, "other.json", '{"message": "x", "branch": "main"}')
    write(tmp_path, "ref.json", '{"ref": "refs/heads/feat", "sha": "abc"}')
    write(tmp_path, "b.txt", "feat\n")
    result = run(command, tmp_path, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "an earlier command" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        f"gh api -X PUT {CONTENTS} --input f.json",
        f"git status; gh api -X PUT {CONTENTS} -f branch=feat -f message=m",
        f"git status; gh api -X PATCH {REFS}/heads/feat --input f.json",
        # Commands after the call run after gh has read the file
        f"gh api -X PUT {CONTENTS} --input f.json && git checkout -q -B main",
        f"gh api -X PUT {CONTENTS} --input f.json; git status # done",
    ],
)
def test_literal_targets_after_earlier_commands_pass(
    tmp_path: Path, config: Path, command: str
) -> None:
    """Branches named literally, or files that name no branch, pass."""
    write(tmp_path, "f.json", '{"message": "x", "branch": "feat"}')
    assert run(command, tmp_path, config) is None, command


def test_file_naming_a_protected_branch_denies_after_earlier_commands(
    tmp_path: Path, config: Path
) -> None:
    """What the file names now still counts."""
    write(tmp_path, "f.json", '{"message": "x", "branch": "main"}')
    command = f"git status && gh api -X PUT {CONTENTS} --input f.json"
    assert verdict(run(command, tmp_path, config)) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "git checkout -q -B main && "
        "gh api -X PATCH 'repos/{owner}/{repo}/git/refs/heads/{branch}' -f sha=a",
        "git switch -c main; gh api -X PUT repos/{owner}/{repo}/contents/a -F 'branch={branch}'",
        "git switch -c main; gh api -X PUT repos/{owner}/{repo}/contents/a -F branch=:branch",
        "git switch -c main; gh api -X PUT 'repos/{owner}/{repo}/contents/a?branch=:branch' "
        "-f branch=feat",
    ],
)
def test_current_branch_after_earlier_commands_asks(
    make_repo: Callable[..., Path], config: Path, command: str
) -> None:
    """The current branch may change before gh fills it in."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    git(repo, "checkout", "-q", "-b", "feat")
    result = run(command, repo, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "an earlier command" in result[1], command


# Merges, fork syncs and renames


@pytest.mark.parametrize(
    "args",
    [
        "-X POST repos/you/tool/merges -f base=main -f head=feat",
        "repos/you/tool/merges -f base=dev -f head=feat",
        "repos/you/tool/merges -f base=refs/heads/main -f head=feat",
        "repos/you/tool/merges --input merge-main.json",
        "-X POST repos/you/tool/merge-upstream -f branch=main",
        "repos/you/tool/merge-upstream -F branch=master",
        "-X POST repos/you/tool/branches/main/rename -f new_name=x",
        "-X POST repos/you/tool/branches/feat/rename -f new_name=main",
        "-X POST repos/you/tool/branches/release%2F1/rename -f new_name=x",
    ],
    ids=[
        "merge-main",
        "merge-dev-implied-post",
        "merge-full-ref",
        "merge-input",
        "sync-main",
        "sync-master-field",
        "rename-from-main",
        "rename-to-main",
        "rename-encoded-release",
    ],
)
def test_merges_syncs_and_renames_of_protected_branches_are_denied(
    tmp_path: Path, config: Path, args: str
) -> None:
    """Merges into, fork syncs of and renames from or to a protected branch are denied."""
    write(tmp_path, "merge-main.json", '{"base": "main", "head": "feat"}')
    result = run(f"gh api {args}", tmp_path, config)
    assert verdict(result) == "deny", args
    assert result is not None
    assert "never push to these" in result[1], args


@pytest.mark.parametrize(
    "args",
    [
        "repos/you/tool/merges -f base=feat -f head=other",
        "-X POST repos/you/tool/merge-upstream -f branch=feat",
        "-X POST repos/you/tool/branches/feat/rename -f new_name=feat2",
    ],
)
def test_merges_syncs_and_renames_of_other_branches_pass(
    tmp_path: Path, config: Path, args: str
) -> None:
    """Merges, syncs and renames of feature branches pass in owner-sole repositories."""
    assert run(f"gh api {args}", tmp_path, config) is None, args


@pytest.mark.parametrize(
    "args",
    [
        "repos/you/tool/merges -f head=feat",
        "-X POST repos/you/tool/merge-upstream",
        "-X POST repos/you/tool/branches/feat/rename",
    ],
)
def test_merges_syncs_and_renames_without_a_branch_ask(
    tmp_path: Path, config: Path, args: str
) -> None:
    """Without the field that names the branch, the gate asks."""
    result = run(f"gh api {args}", tmp_path, config)
    assert verdict(result) == "ask", args
    assert result is not None
    assert "cannot tell which branch" in result[1], args


def test_renames_and_query_placeholders_on_a_detached_head_ask(
    make_repo: Callable[..., Path], config: Path
) -> None:
    """{branch} in a rename path or a ref update's query on a detached HEAD asks."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    git(repo, "checkout", "-q", "-b", "feat")
    rename = "gh api -X POST repos/you/tool/branches/{branch}/rename -f new_name=feat2"
    assert run(rename, repo, config) is None
    git(repo, "checkout", "-q", "--detach")
    for command in [rename, f"gh api -X PATCH '{REFS}/heads/feat?ref={{branch}}' -f sha=a"]:
        result = run(command, repo, config)
        assert verdict(result) == "ask", command
        assert result is not None
        assert "detached HEAD" in result[1], command


@pytest.mark.parametrize(
    ("command", "compound"),
    [
        pytest.param("gh api repos/you/tool", False, id="single"),
        pytest.param("bash -c 'gh api repos/you/tool'", False, id="single-shell-string"),
        pytest.param("bash -c 'git status; gh api repos/you/tool'", True, id="shell-string"),
        pytest.param("for b in a; do gh api repos/you/tool; done", True, id="loop-body"),
        pytest.param("gh api repos/you/tool | cat", True, id="pipeline"),
        pytest.param("gh api repos/you/tool -f x=$(true)", True, id="substitution"),
    ],
)
def test_shell_compound(tmp_path: Path, command: str, compound: bool) -> None:
    """Shell.compound records whether the line runs more than one simple command."""
    shell = pg.Shell()
    pg.actions_in(command, tmp_path, shell=shell)
    assert shell.compound is compound


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            f"bash -c 'git status; gh api -X PUT {CONTENTS} --input f.json'", id="shell-string"
        ),
        pytest.param(
            f"for f in f.json; do gh api -X PUT {CONTENTS} --input f.json; done", id="loop-body"
        ),
    ],
)
def test_files_in_compound_shell_strings_and_loops_ask(
    tmp_path: Path, config: Path, command: str
) -> None:
    """Several commands in a shell string or a loop body count as earlier commands."""
    write(tmp_path, "f.json", '{"message": "x", "branch": "feat"}')
    result = run(command, tmp_path, config)
    assert verdict(result) == "ask", command
    assert result is not None
    assert "an earlier command" in result[1], command


@pytest.mark.parametrize(
    "args",
    [
        pytest.param("repos/you/tool/merges -f base=feat --input b.json", id="merge"),
        pytest.param(
            "-X POST repos/you/tool/merge-upstream -f branch=feat --input b.json", id="sync"
        ),
        pytest.param(
            "-X POST repos/you/tool/branches/feat/rename --input b.json -f new_name=feat2",
            id="rename",
        ),
    ],
)
def test_routes_without_a_default_never_write_the_default_branch(
    tmp_path: Path, config: Path, args: str
) -> None:
    """A body without the key writes no default branch where the route has none."""
    write(tmp_path, "b.json", '{"head": "other"}')
    assert run(f"gh api {args}", tmp_path, config) is None, args
    write(tmp_path, "b.json", '{"head": "main", "base": "main", "branch": "main"}')
    result = run(f"gh api {args.replace('feat2', 'main')}", tmp_path, config)
    assert verdict(result) == "deny", args
    assert result is not None
    assert "the default branch (no branch given)" not in result[1], args


@pytest.mark.parametrize(
    ("args", "hint"),
    [
        pytest.param("repos/you/tool/merges -f head=feat", "-f base=<branch>", id="merge"),
        pytest.param("-X POST repos/you/tool/merge-upstream", "-f branch=<branch>", id="sync"),
        pytest.param(
            "-X POST repos/you/tool/branches/feat/rename", "-f new_name=<branch>", id="rename"
        ),
        pytest.param(f"-X PUT {CONTENTS} -F branch=null", "-f branch=<branch>", id="contents"),
        pytest.param(f"{REFS} -f sha=abc", "-f ref=refs/heads/<branch>", id="refs-post"),
        pytest.param(f"-X DELETE {REFS}", "git/refs/heads/<branch>", id="refs-path"),
    ],
)
def test_ask_names_the_route_field(tmp_path: Path, config: Path, args: str, hint: str) -> None:
    """The ask says which field names the branch for the route."""
    result = run(f"gh api {args}", tmp_path, config)
    assert verdict(result) == "ask", args
    assert result is not None
    assert hint in result[1], args


# Brace expansions and globs outside field values


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(f"-X{{PATCH,PATCH}} {REFS}/heads/main -f sha=a -f force=true", id="method"),
        pytest.param(
            f"--method={{PUT,PUT}} {CONTENTS} -f branch=main -f message=m", id="method-long"
        ),
        pytest.param(f"-X PU? {CONTENTS} -f branch=feat -f message=m", id="method-glob"),
        pytest.param(
            f"-X PUT {CONTENTS} -f message=m -f branch=feat {{-fbranch=main,-fx=y}}",
            id="positional-fields",
        ),
        pytest.param(
            f"-X PUT {CONTENTS} -f branch=feat {{--input,main.json}}", id="positional-input"
        ),
        pytest.param(
            f"-X PUT {{{CONTENTS},-fbranch=main}} -f branch=feat -f message=m", id="endpoint-field"
        ),
        pytest.param(f"-X PUT {CONTENTS} -f branch=feat --input {{a,main}}.json", id="input"),
        pytest.param("-X{PUT,PUT} repos/upstream-org/x/pulls/1/merge", id="pull-merge"),
    ],
)
def test_expansions_outside_field_values_ask(tmp_path: Path, config: Path, args: str) -> None:
    """A brace expansion in a method, option value, --input or positional asks."""
    result = run(f"gh api {args}", tmp_path, config)
    assert verdict(result) == "ask", args
    assert result is not None
    assert "may expand" in result[1], args


def test_jq_and_header_braces_pass(tmp_path: Path, config: Path) -> None:
    """Braces in text options such as --jq stay text."""
    assert run("gh api repos/you/tool --jq '{a, b}' -H 'X-A: {1,2}'", tmp_path, config) is None


# Git aliases and xargs


@pytest.mark.parametrize(
    ("prefix", "alias"),
    [
        pytest.param(
            "git switch -q main && ",
            "!gh api -X PUT repos/{owner}/{repo}/contents/a -F branch={branch} -f message=m",
            id="current-branch",
        ),
        pytest.param(
            "echo main > b.txt && ",
            "!gh api -X PUT repos/you/tool/contents/a -F branch=@b.txt -f message=m",
            id="file",
        ),
    ],
)
def test_shell_aliases_keep_earlier_commands(
    make_repo: Callable[..., Path], config: Path, prefix: str, alias: str
) -> None:
    """A git ! alias after other commands of the line counts them as earlier commands."""
    repo = make_repo(origin=ORIGIN)
    commit(repo)
    git(repo, "branch", "main")
    git(repo, "checkout", "-q", "-b", "feat")
    git(repo, "config", "alias.gapi", alias)
    (repo / "b.txt").write_text("feat\n", encoding="utf-8")
    assert run("git gapi", repo, config) is None
    result = run(f"{prefix}git gapi", repo, config)
    assert verdict(result) == "ask"
    assert result is not None
    assert "an earlier command" in result[1]


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            f"echo main | xargs -I@ gh api -X PATCH {REFS}/heads/@ -f sha=abc", id="endpoint"
        ),
        pytest.param(
            f"echo main | xargs -I BR gh api -X PUT {CONTENTS} -f branch=BR -f message=m",
            id="field",
        ),
        pytest.param(
            f"echo main | xargs -i gh api -X PUT {CONTENTS} -f branch={{}} -f message=m",
            id="default-replace",
        ),
        pytest.param(
            f"echo main | xargs --replace=BR gh api -X PUT {CONTENTS} -f branch=BR -f message=m",
            id="long-replace",
        ),
        pytest.param(f"echo main | xargs -I@ git push {ORIGIN} @", id="git-push"),
    ],
)
def test_xargs_replace_strings_ask(tmp_path: Path, config: Path, command: str) -> None:
    """Words that xargs fills in from its input can't be read: ask."""
    assert verdict(run(command, tmp_path, config)) == "ask", command


def test_xargs_without_replace_string_in_gated_words_passes(tmp_path: Path, config: Path) -> None:
    """A replace string that no word holds changes nothing."""
    command = f"echo x | xargs -I@ gh api -X PUT {CONTENTS} -f branch=feat -f message=m"
    assert run(command, tmp_path, config) is None


@pytest.mark.parametrize(
    ("arg", "rest", "replace"),
    [
        pytest.param("-I", ["BR"], "BR", id="separate"),
        pytest.param("-I", [], "", id="missing-value"),
        pytest.param("-I@", [], "@", id="attached"),
        pytest.param("-i", [], "{}", id="default"),
        pytest.param("-iBR", [], "BR", id="short-attached"),
        pytest.param("--replace", [], "{}", id="long-default"),
        pytest.param("--replace=BR", [], "BR", id="long"),
        pytest.param("-n", ["1"], "", id="other"),
    ],
)
def test_xargs_replace(arg: str, rest: list[str], replace: str) -> None:
    """The replace string comes from -I, -i and --replace in all their spellings."""
    assert pg.xargs_replace(arg, rest) == replace
