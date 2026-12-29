"""Tests of the profile gate on ``gh api``: endpoint spellings and GraphQL.

No test runs gh or calls GitHub: the gate only reads the command line, the
files it names and the local git configuration.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import profile_gate as pg
import profile_gate_api as pga

Result = tuple[str, str] | None

MERGE = "mutation { mergePullRequest(input: {}) { x } }"


def run(command: str, cwd: Path, config: Path) -> Result:
    """Run the hook on a command.

    Args:
        command: The Bash command.
        cwd: The working directory.
        config: The profiles file.

    Returns:
        The verdict and the reason, or None for no objection.
    """
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(cwd),
        "session_id": "s1",
    }
    out = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(config)})
    if not out:
        return None
    spec = json.loads(out)["hookSpecificOutput"]
    return spec["permissionDecision"], spec["permissionDecisionReason"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("repos/o/r/pulls/1/merge", "repos/o/r/pulls/1/merge"),
        ("/repos/o/r/pulls/1/merge/", "repos/o/r/pulls/1/merge"),
        ("//repos//o/r/pulls//1/merge//", "repos/o/r/pulls/1/merge"),
        ("repos/o/r/pulls/1/merge?x=1", "repos/o/r/pulls/1/merge"),
        ("repos/o/r/pulls/1/merge/#x", "repos/o/r/pulls/1/merge"),
        ("https://api.github.com/repos/o/r/merges", "repos/o/r/merges"),
        ("HTTPS://API.GITHUB.COM/repos/o/r/merges", "repos/o/r/merges"),
        ("http://ghe.example.com/api/v3/repos/o/r/merges", "repos/o/r/merges"),
        ("/api/v3/repos/o/r/merges", "repos/o/r/merges"),
        ("repos/o/r/./pulls/1/x/../merge", "repos/o/r/pulls/1/merge"),
        ("../repos/o/r/merges", "repos/o/r/merges"),
        ("https://ghe.example.com/api/graphql", "api/graphql"),
        ("graphql/", "graphql"),
        ("https://api.github.com", ""),
    ],
)
def test_gh_endpoint(value: str, expected: str) -> None:
    """Endpoints are normalised as GitHub routes them."""
    assert pga.gh_endpoint(value) == expected


@pytest.mark.parametrize(
    "args",
    [
        # Trailing and repeated slashes (#55)
        "-X PUT repos/upstream-org/tool/pulls/1/merge/",
        "-X PUT repos/upstream-org/tool/pulls/1/merge//",
        "-X PUT //repos/upstream-org/tool/pulls//1/merge",
        "repos/upstream-org/tool/merges/ -f base=main -f head=x",
        "-X POST repos/upstream-org/tool/branches/main/rename/ -f new_name=x",
        "-X PUT repos/upstream-org/tool/pulls/1/update-branch/",
        "-X PUT repos/upstream-org/tool/contents/README.md/ --input body.json",
        # Full URLs, query strings, fragments, dot segments
        "-X PUT HTTPS://api.github.com/repos/upstream-org/tool/pulls/1/merge",
        "-X PUT https://ghe.example.com/api/v3/repos/upstream-org/tool/pulls/1/merge/",
        "-X PUT /api/v3/repos/upstream-org/tool/pulls/1/merge",
        "-X PUT repos/upstream-org/tool/pulls/1/merge/?x=1",
        "-X PUT repos/upstream-org/tool/pulls/1/merge#x",
        "-X PUT repos/upstream-org/tool/pulls/1/./merge",
        "-X PUT repos/upstream-org/tool/issues/../pulls/1/merge",
        # Writes that weren't gated before
        "-X POST repos/upstream-org/tool/merge-upstream -f branch=main",
        # A file named graphql is still a file
        "-X PUT repos/upstream-org/tool/contents/graphql -f content=x",
    ],
)
def test_endpoint_spellings_gated(tmp_path: Path, profiles_list: Path, args: str) -> None:
    """Every spelling of a gated endpoint gets the repository's verdict."""
    result = run(f"gh api {args}", tmp_path, profiles_list)
    assert result is not None, args
    assert result[0] == "deny", args


@pytest.mark.parametrize(
    "endpoint",
    [
        "graphql",
        "/graphql",
        "graphql/",
        "//graphql",
        "GraphQL",
        "graphql#x",
        "https://api.github.com/graphql",
        "HTTPS://API.GITHUB.COM/graphql/",
        "https://ghe.example.com/api/graphql",
        "api/graphql",
        "/api/graphql",
    ],
)
def test_graphql_endpoint_spellings(tmp_path: Path, profiles_list: Path, endpoint: str) -> None:
    """GraphQL is recognised at every endpoint spelling."""
    result = run(f"gh api {endpoint} -f query='{MERGE}'", tmp_path, profiles_list)
    assert result is not None, endpoint
    assert result[0] == "deny", endpoint
    assert "mergePullRequest" in result[1], endpoint
    read = f"gh api {endpoint} -f query='{{ viewer {{ login }} }}'"
    assert run(read, tmp_path, profiles_list) is None, endpoint


@pytest.mark.parametrize(
    "mutation", ["enqueuePullRequest", "updatePullRequestBranch", "revertPullRequest"]
)
def test_more_graphql_mutations_ask(tmp_path: Path, profiles_list: Path, mutation: str) -> None:
    """Mutations that merge through the queue or write branches ask."""
    command = f"gh api graphql -f query='mutation {{ {mutation}(input: {{}}) {{ x }} }}'"
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert mutation in result[1]


@pytest.mark.parametrize(
    "command",
    [
        'gh api /graphql -f query="$(cat merge.graphql)"',
        'gh api api/graphql -f query="$Q"',
        "gh api https://api.github.com/graphql -F query=@-",
        'gh api graphql -f "$FIELD"',
        "gh api graphql -F query=@missing.graphql",
    ],
)
def test_unreadable_graphql_queries_ask(tmp_path: Path, profiles_list: Path, command: str) -> None:
    """A GraphQL query the gate can't read may hold a mutation: ask."""
    result = run(command, tmp_path, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command


def test_file_named_graphql_body_is_checked(tmp_path: Path, profiles_list: Path) -> None:
    """A write to a file named graphql has its body checked as a query too."""
    endpoint = "repos/you/kit/contents/graphql"
    # On feat: without a branch the write goes to the default branch, denied
    command = f"gh api -X PUT {endpoint} -f branch=feat -f content=x"
    assert run(command, tmp_path, profiles_list) is None
    result = run(f"gh api -X PUT {endpoint} --input missing.json", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"


def test_graphql_json_escapes(tmp_path: Path, profiles_list: Path) -> None:
    """A JSON body that spells the mutation with escapes asks."""
    (tmp_path / "q.json").write_text('{"query": "mutation { \\u006dergePullRequest }"}')
    result = run("gh api graphql --input q.json", tmp_path, profiles_list)
    assert result is not None
    assert "mergePullRequest" in result[1]


@pytest.mark.parametrize(
    "command",
    [
        'gh api -X "$M" repos/upstream-org/tool/pulls/1/merge',
        'gh api -X PUT "$(echo repos/upstream-org/tool/pulls/1/merge)"',
        'gh api -X PUT "repos/upstream-org/$NAME/pulls/1/merge"',
        "gh api --hostname $H -X PUT repos/upstream-org/tool/pulls/1/merge",
    ],
)
def test_unexpanded_words_ask(tmp_path: Path, profiles_list: Path, command: str) -> None:
    """Words the gate can't expand may turn into flags, methods or targets: ask."""
    result = run(command, tmp_path, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command
    assert "isn't expanded" in result[1], command


def test_unexpanded_text_values_pass(tmp_path: Path, profiles_list: Path) -> None:
    """Field values, headers and filters from variables can't change the target.

    Body files from variables (``-F body=@"$F"``, ``--input "$IN"``) are denied since
    #123 (test_profile_gate_api_denies.py): the gate can't tell which folder they are in.
    """
    command = (
        'gh api -X POST repos/upstream-org/tool/issues -f title="$TITLE" -F body="$B" '
        '-H "Accept: $A" --jq "$JQ" --template "$T"'
    )
    assert run(command, tmp_path, profiles_list) is None


def test_known_variables_expand(tmp_path: Path, profiles_list: Path) -> None:
    """A variable set earlier in the command is expanded, not asked about."""
    command = "r=upstream-org/tool; gh api -X PUT repos/$r/pulls/1/merge/"
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"
    assert "repos/upstream-org/tool/pulls/1/merge" in result[1]


def test_pr_base_change_through_any_spelling() -> None:
    """A PATCH of a PR's base is seen at every spelling, also with an unexpanded key."""
    ctx = pg.Context(cwd=None)
    for args in (
        ["-X", "PATCH", "repos/upstream-org/tool/pulls/1/", "-f", "base=main"],
        ["-X", "PATCH", "/repos/upstream-org/tool/pulls/1?x", "-f", "$K=main"],
    ):
        actions = pg.api_actions(pg.gh_api, args, ctx, pg.GH_API_VALUE_OPTIONS)
        assert [type(a) for a in actions] == [pg.PullEdit], args


# Second review round of #69


@pytest.mark.parametrize(
    "command",
    [
        "gh api -X POST 'graphql?query=mutation{mergePullRequest(input:{}){x}}'",
        "gh api -X POST 'https://api.github.com/graphql?query=x'",
        "gh api 'graphql?x=1' -f query='{ viewer { login } }'",
        "glab api -X POST 'graphql?query=mutation%7BmergeRequestAccept%7D'",
    ],
)
def test_graphql_query_string_asks(tmp_path: Path, profiles_list: Path, command: str) -> None:
    """A GraphQL URL with a query string may carry the query there: ask."""
    result = run(command, tmp_path, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command


def test_glab_unexpanded_graphql_field_key_asks(tmp_path: Path, profiles_list: Path) -> None:
    """A glab GraphQL field whose name isn't expanded may be the query: ask."""
    command = 'glab api graphql -f "$K=mutation { mergeRequestAccept }"'
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"


def test_create_linked_branch_asks(tmp_path: Path, profiles_list: Path) -> None:
    """The mutation createLinkedBranch creates a ref: ask."""
    command = "gh api graphql -f query='mutation { createLinkedBranch(input: {}) { x } }'"
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert "createLinkedBranch" in result[1]


@pytest.mark.parametrize(
    ("body", "edits"),
    [
        ('{"base": "main"}', True),
        ('{"title": "x"}', False),
        ("not json", True),
        ('["base"]', True),
        (None, True),
    ],
)
def test_pr_base_change_through_input(tmp_path: Path, body: str | None, edits: bool) -> None:
    """A PATCH of a PR with --input counts as a base change unless its body has no base."""
    if body is not None:
        (tmp_path / "b.json").write_text(body)
    ctx = pg.Context(cwd=tmp_path)
    args = ["-X", "PATCH", "repos/upstream-org/tool/pulls/1", "--input", "b.json"]
    actions = pg.api_actions(pg.gh_api, args, ctx, pg.GH_API_VALUE_OPTIONS)
    assert [type(a) for a in actions] == ([pg.PullEdit] if edits else [])


@pytest.mark.parametrize(
    "args",
    [
        # Gated on main before .. was resolved: still gated
        "-X PUT /repos/upstream-org/tool/contents/a/..",
        "-X DELETE repos/upstream-org/tool/git/refs/..",
        "-X PUT repos/upstream-org/tool/contents/..",
        # Percent-encoded and case variants
        "-X PUT repos/upstream-org/tool/pulls/1/m%65rge",
        "-X PUT repos/upstream-org/tool/pulls/1/x/%2e%2e/merge",
        "-X PUT repos/upstream-org/tool/Pulls/1/merge",
        "-X PUT Repos/upstream-org/tool/pulls/1/MERGE",
        "-X PUT API/V3/repos/upstream-org/tool/pulls/1/merge",
        # Creates the release's tag
        "-X POST repos/upstream-org/tool/releases -f tag_name=v1",
    ],
)
def test_round_two_spellings_gated(tmp_path: Path, profiles_list: Path, args: str) -> None:
    """Raw, resolved and decoded spellings all count: the strictest wins."""
    result = run(f"gh api {args}", tmp_path, profiles_list)
    assert result is not None, args
    assert result[0] == "deny", args


def test_encoded_slash_in_owner_still_asks(tmp_path: Path, profiles_list: Path) -> None:
    """Decoding %2F must not shift the owner/repo parts past the gate."""
    result = run("gh api -X PUT repos/a%2Fb/c/pulls/1/merge", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"


def test_large_graphql_file_asks(tmp_path: Path, profiles_list: Path) -> None:
    """A query file too large to read whole may hide a mutation at its end: ask."""
    (tmp_path / "big.graphql").write_text("#" * 1_000_001 + "\nmutation { mergePullRequest }")
    result = run("gh api graphql -F query=@big.graphql", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"


def test_json_escapes_outside_valid_json(tmp_path: Path, profiles_list: Path) -> None:
    """Escapes in a body that isn't valid JSON (e.g. with comments) are decoded too."""
    body = '// c\n{"query": "mutation { \\u006dergePullRequest }"}'
    (tmp_path / "q.json").write_text(body)
    result = run("gh api graphql --input q.json", tmp_path, profiles_list)
    assert result is not None
    assert "mergePullRequest" in result[1]


# Third review round of #69


@pytest.mark.parametrize(
    "command",
    [
        "gh api graphql -F query=@/dev/stdin",
        "gh api graphql --input /dev/stdin",
        "glab api graphql --input /dev/stdin",
        "gh api graphql -F query=@.",
    ],
)
def test_graphql_query_from_special_file_asks(
    tmp_path: Path, profiles_list: Path, command: str
) -> None:
    """A query from something other than a regular file (stdin, a directory) asks."""
    result = run(command, tmp_path, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command


def test_graphql_query_from_fifo_asks(tmp_path: Path, profiles_list: Path) -> None:
    """A FIFO would block the hook: ask instead of reading it."""
    os.mkfifo(tmp_path / "q.graphql")
    result = run("gh api graphql -F query=@q.graphql", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"


@pytest.mark.parametrize("name", ["-", "fifo", "/dev/stdin"])
def test_pr_base_change_through_special_input(tmp_path: Path, name: str) -> None:
    """An --input body from stdin, a FIFO or a file named - counts as a base change."""
    (tmp_path / "-").write_text("{}")
    os.mkfifo(tmp_path / "fifo")
    ctx = pg.Context(cwd=tmp_path)
    args = ["-X", "PATCH", "repos/upstream-org/tool/pulls/1", "--input", name]
    assert [type(a) for a in pg.api_actions(pg.gh_api, args, ctx, pg.GH_API_VALUE_OPTIONS)] == [
        pg.PullEdit
    ]


def test_graphql_base_change_asks(tmp_path: Path, profiles_list: Path) -> None:
    """The mutation updatePullRequest asks when it changes the base, not for other edits."""
    base = 'mutation { updatePullRequest(input: {baseRefName: "main"}) { x } }'
    result = run(f"gh api graphql -f query='{base}'", tmp_path, profiles_list)
    assert result is not None
    assert "updatePullRequest" in result[1]
    title = 'mutation { updatePullRequest(input: {title: "x"}) { x } }'
    assert run(f"gh api graphql -f query='{title}'", tmp_path, profiles_list) is None


def test_publishing_a_release_is_gated(tmp_path: Path, profiles_list: Path) -> None:
    """Publishing a draft release creates its tag: gated like creating one."""
    command = "gh api -X PATCH repos/upstream-org/tool/releases/123 -F draft=false"
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"


def test_graphql_query_not_utf8_asks(tmp_path: Path, profiles_list: Path) -> None:
    """A query file that isn't UTF-8 text can't be checked: ask."""
    (tmp_path / "q.graphql").write_bytes(b"\xff\xfe mutation")
    result = run("gh api graphql -F query=@q.graphql", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"
