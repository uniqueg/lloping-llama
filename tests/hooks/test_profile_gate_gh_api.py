"""Tests of the profile gate on ``gh api``: endpoint spellings and GraphQL.

No test runs gh or calls GitHub: the gate only reads the command line, the
files it names and the local git configuration.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import profile_gate as pg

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
    assert pg.gh_endpoint(value) == expected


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
        "graphql?x=1",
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
    assert result[0] == "ask", endpoint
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
        'gh api graphql -F "$(cat field)"',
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
    assert run(f"gh api -X PUT {endpoint} -f content=x", tmp_path, profiles_list) is None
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
        "gh api $FLAGS repos/upstream-org/tool/pulls/1/merge",
        "gh api --hostname $H -X PUT repos/upstream-org/tool/pulls/1/merge",
        "gh api repos/$REPO/issues",
    ],
)
def test_unexpanded_words_ask(tmp_path: Path, profiles_list: Path, command: str) -> None:
    """Words the gate can't expand may turn into flags, methods or targets: ask."""
    result = run(command, tmp_path, profiles_list)
    assert result is not None, command
    assert result[0] == "ask", command
    assert "isn't expanded" in result[1], command


def test_unexpanded_text_values_pass(tmp_path: Path, profiles_list: Path) -> None:
    """Field values, headers, filters and bodies from variables can't change the target."""
    command = (
        'gh api -X POST repos/upstream-org/tool/issues -f title="$TITLE" -F body=@"$F" '
        '-H "Accept: $A" --jq "$JQ" --template "$T" --input "$IN"'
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
        actions = pg.gh_api(args, ctx)
        assert [type(a) for a in actions] == [pg.PullEdit], args
