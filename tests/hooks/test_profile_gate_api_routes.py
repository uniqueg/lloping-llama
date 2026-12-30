"""Tests of the profile gate on ``gh api`` writes it doesn't know and on releases (#198).

No test runs gh or calls GitHub: the gate only reads the command line, the
files it names and the local git configuration.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_profile_gate_gh_api import run

import profile_gate_api as pga


def verdict(command: str, cwd: Path, config: Path) -> str | None:
    """Run the hook on a command.

    Args:
        command: The Bash command.
        cwd: The working directory.
        config: The profiles file.

    Returns:
        The verdict, or None for no objection.
    """
    result = run(command, cwd, config)
    return result and result[0]


@pytest.fixture
def work(tmp_path: Path) -> Path:
    """Write body files into the working directory, which is an allowed folder.

    Args:
        tmp_path: The test's directory.

    Returns:
        The directory.
    """
    for name, text in {
        "n.md": "A note of some length.",
        "b.json": '{"body": "x"}',
        "draft.json": '{"draft": false}',
        "list.json": "[]",
    }.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


# Routes


@pytest.mark.parametrize(
    "args",
    [
        "-X PUT repos/you/r/pulls/5/merge-async",
        "-X PUT agents/repos/you/r/pulls/5/agent-merge",
        "-X PUT repos/you/r/agents/secrets/X -f encrypted_value=x",
        "-X PUT orgs/o/agents/secrets/X -f encrypted_value=x",
        "repos/you/r/agents/variables -f name=x",
        "repos/you/r/secret-scanning/push-protection-bypasses -f reason=x",
        "-X PUT orgs/o/copilot-spaces/1/collaborators/user/x",
        "orgs/o/attestations/delete-request -f x=y",
        "-X POST repos/you/r/actions/runs/1/deployment_protection_rule",
        "-X POST repos/you/r/actions/runs/1/pending_deployments -f state=approved",
        "-X PATCH user/memberships/orgs/o -f state=active",
        "-X PATCH user/repository_invitations/1",
        "-X PATCH repos/you/r/code-scanning/default-setup -f state=configured",
        "-X PUT repos/you/r/immutable-releases",
        "-X PUT repositories/1/interaction-limits -f limit=x",
        "-X POST credentials/revoke -f x=y",
        "repos/you/r -f visibility=public",
        "-X PUT repositories/1 -F private=false",
        "orgs/o -f default_repository_permission=write",
        "repos/you/r/releases/assets/1 -f name=x",
        "-X POST app-manifests/abc/conversions",
        "-X PUT orgs/o/copilot/content_exclusion -f x=y",
        "-X PUT orgs/o/copilot/code-review/runner -f x=y",
        "-X PATCH repos/you/r/code-scanning/ai-scan -f x=y",
        "-X PATCH repos/you/r/check-suites/preferences -f x=y",
        "orgs/o/actions/hosted-runners -f name=x",
        "-X PUT repos/you/r/actions/cache/storage-limit -F x=1",
        # Routes that GitHub doesn't have (yet)
        "-X POST repos/you/r/new/merge-queue -f x=y",
        "-X PATCH repos/you/r/contents-secrets",
        "-X PUT enterprises/e/new-hooks/1",
        "-X POST users/u/new/access -f x=y",
        "-X PUT repos/you/r/actions/workflows/ci.yml/secrets/x",
        "-X PUT repos/you/r/deploy_keys",
        "-X PATCH repos/you/r/properties/values -f x=y",
        "-X PATCH orgs/you/properties/schema -f x=y",
        "-X PUT repos/you/r/actions/workflows/ci.yml/disable",
    ],
)
def test_sensitive_writes_are_denied(tmp_path: Path, profiles_list: Path, args: str) -> None:
    """Writes to merges, protection, secrets, access and settings are denied, known or not."""
    assert verdict(f"gh api {args}", tmp_path, profiles_list) == "deny"


@pytest.mark.parametrize(
    "args",
    [
        "-X PUT repos/you/r/contents/hooks/merge.py -f branch=feat -f content=x",
        "-X PATCH repos/you/r/labels/merge-tool -f color=x",
        "-X PATCH repos/you/r/labels/a%2Fsecrets -f color=x",
        "-X PATCH repos/you/r/git/refs/heads/merge-hooks -f sha=x",
        "repos/you/r/branches/feat-hooks/rename -f new_name=secrets-docs",
        "repos/you/r/actions/workflows/secrets-scan.yml/dispatches -f ref=main",
        "repos/you/r/commits/merge-tool/comments -f body=x",
        "repos/you/r/statuses/abc -f state=success",
        "repos/you/r/issues -f title='merge the secrets hooks' -f body=environment",
        "repos/you/merge-tool/issues -f title=x",
        "repos/you/secrets-docs/issues/1/labels -f 'labels[]=hooks'",
        "-X PUT user/starred/you/merge-tool",
        "orgs/hooks-org/packages/container/merge-tool/restore",
        "repos/you/r/pulls/1/requested_reviewers -f 'reviewers[]=x'",
        "repos/you/r/issues/1/sub_issues -F sub_issue_id=1",
        "-X PATCH repos/you/r/pulls/1 -f body='deletes the environment'",
        "-X POST repos/you/r/actions/runs/1/rerun-failed-jobs",
        "repos/you/r/releases/generate-notes -f tag_name=v1",
        # Unknown parts
        "repos/$R/labels -f name=secrets",
        "repos/$R/issues -f title=x",
        '"repos/$(cat r)/issues" -f title=x',
        "repos/$R",
        "repos/$R/pulls -f base=main -f head=x",
        "$X/labels -f name=x",
        "-X PATCH repos/$R/labels/secrets-docs -f color=x",
        "repos/$O/merge-tool/issues -f title=x",
        "'$R/issues/1/comments' -f body=x",
        '"$R/actions/workflows/secrets.yml/dispatches" -f ref=main',
        '"$API/repos/you/merge-tool/issues" -f title=x',
        '"$API/repos/$R/issues/1/comments" -f body=x',
        '-X PUT "$API/repos/you/r/contents/x" -f branch=feat -f content=x',
        # Reads
        "repos/you/r/agents/secrets",
        '"$API/repos/you/r/hooks"',
        "-X GET repos/you/r/new/merge-queue",
        "-X HEAD repos/you/r/new/merge-queue",
    ],
)
def test_names_and_everyday_calls_pass(tmp_path: Path, profiles_list: Path, args: str) -> None:
    """Names of files, branches, labels, workflows and repositories say nothing about a route."""
    assert verdict(f"gh api {args}", tmp_path, profiles_list) is None


@pytest.mark.parametrize(
    "args",
    [
        '"repos/$R" -f visibility=public',
        '"repos/you/$R" -f visibility=public',
        '"repositories/$I" -f visibility=public',
        '"orgs/$O" -f default_repository_permission=write',
        "-X POST repos/$O/$R/new/secrets-x -f x=y",
        "-X POST repos/$R/secrets-x -f x=y",
        "-X POST repos/you/r/new/$X/secrets-x -f x=y",
        '-X POST "$X/new/secrets-x" -f x=y',
        "-X PUT orgs/$O/copilot-spaces/$N/collaborators/user/x",
        # The variable holds the server and a part of the repository's path
        '-X PUT "$API/you/r/pulls/5/merge"',
        '-X POST "$API"repos/you/r/hooks -f a=b',
        '-X PUT "$API/you/r/contents/hooks/x.py" -f branch=feat',
        '"$RUN/pending_deployments" -f state=approved',
        '-X PUT "`cat f`/repos/you/r/collaborators/x"',
    ],
)
def test_sensitive_writes_with_unknown_parts_ask(
    tmp_path: Path, profiles_list: Path, args: str
) -> None:
    """A write that may be a sensitive one asks where a part of its endpoint isn't known."""
    assert verdict(f"gh api {args}", tmp_path, profiles_list) == "ask"


# The method, the route below the repository, and the fields
WRITES = [
    ("-X PUT", "/pulls/5/merge", ""),
    ("-X PUT", "/collaborators/x", ""),
    ("-X POST", "/rulesets", ""),
    ("-X PUT", "/branches/main/protection", ""),
    ("-X PUT", "/actions/secrets/X", ""),
    ("-X PUT", "/contents/x", "-f branch=main"),
    ("-X PATCH", "/git/refs/heads/main", "-f sha=x"),
    ("", "/releases", "-f tag_name=v1"),
]


@pytest.mark.parametrize(
    "endpoint",
    [
        "$API/repos/you/r",
        "${API}repos/you/r",
        "$A/$B/repos/you/r",
        "$API/api/v3/repos/you/r",
        "$P://api.github.com/repos/you/r",
        "$(jq -r .url f)/repos/you/r",
        "$API//repos/you/r",
    ],
)
@pytest.mark.parametrize(("method", "route", "fields"), WRITES)
def test_leading_variables_hide_no_write(
    tmp_path: Path, profiles_list: Path, endpoint: str, method: str, route: str, fields: str
) -> None:
    """An endpoint behind an unknown server address is checked without it."""
    command = f'gh api {method} "{endpoint}{route}" {fields}'
    assert verdict(command, tmp_path, profiles_list) == "deny", command


@pytest.mark.parametrize(("method", "route", "fields"), WRITES)
def test_a_server_address_set_in_the_line(
    tmp_path: Path, profiles_list: Path, method: str, route: str, fields: str
) -> None:
    """So is one whose address an earlier command of the line sets."""
    command = f'U=https://x && gh api {method} "$U/repos/you/r{route}" {fields}'
    assert verdict(command, tmp_path, profiles_list) == "deny", command


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        ("repos/o/r", None),
        ("", None),
        ("/$X", None),
        ("$X/issues/1", None),
        ("$X/README.md/issues", None),
        ("$X?a=repos/o", None),
        ("$X/graphql", "graphql"),
        ("/${X:-$(a)}/Orgs/o?x=1", "Orgs/o?x=1"),
        ("$(a", None),
        ("$X:8080/api/v3/user/keys", "user/keys"),
    ],
)
def test_without_leading_variables(endpoint: str, expected: str | None) -> None:
    """Only variables and the rest of an address go, and only before a known first part."""
    assert pga.without_leading_variables(endpoint) == expected


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("--method GET -X PUT repos/you/r/pulls/5/merge", "deny"),
        ("-X PUT --method GET repos/you/r/pulls/5/merge", "deny"),
        ("--method GET -X PUT repos/you/r/contents/x -f branch=main", "deny"),
        ("--method GET -X DELETE repos/you/r/labels/x", "deny"),
        ('-X "$M" --method PUT repos/you/r/pulls/5/merge', "deny"),
        ('--method DELETE -X "$M" repos/you/r/labels/x', "deny"),
        ('-X "$M" --method PUT repos/you/r/contents/x -f branch=main', "deny"),
        ('-X GET --method "$M" repos/you/r/pulls/5/merge', "ask"),
        ("-X GET --method GET repos/you/r/pulls/5/merge", None),
        ("-X POST --method PATCH repos/you/r/issues/1 -f title=x", None),
    ],
)
def test_every_method_counts(
    tmp_path: Path, profiles_list: Path, args: str, expected: str | None
) -> None:
    """A call that names several methods is checked for each of them."""
    assert verdict(f"gh api {args}", tmp_path, profiles_list) == expected


def test_every_glab_method_counts(tmp_path: Path, profiles_list: Path) -> None:
    """The same holds for ``glab api``, and so does an unknown server address."""
    config = profiles_list
    merge = "gitlab.example.com --method PUT"
    endpoint = "projects/team%2Fproject/merge_requests/1/merge"
    for args in (f"{merge} -X GET {endpoint}", f'{merge} "$API/{endpoint}"'):
        assert verdict(f"glab api --hostname {args}", tmp_path, config) == "deny", args


# Releases


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("repos/you/r/releases -f tag_name=v1", "deny"),
        ("-X POST repositories/1/releases --input b.json", "deny"),
        ("'https://uploads.github.com/repos/you/r/releases/1/assets?name=x' --input n.md", "deny"),
        ("-X PATCH repos/you/r/releases/assets/1 -f name=x", "deny"),
        ("-X PATCH repos/you/r/releases/1 -F draft=false", "deny"),
        # Without -X, gh sends a POST
        ("repos/you/r/releases/1 -F draft=false", "deny"),
        ("-X PATCH repos/you/r/releases/1 -f make_latest=true -F body=@n.md", "deny"),
        ("-X PATCH 'repos/you/r/releases/1?draft=false' -f name=x", "deny"),
        ("-X PATCH 'repos/{owner}/{repo}/releases/1' -F draft=false", "deny"),
        ("-X PATCH repos/you/r/releases/1 --input draft.json", "ask"),
        ("-X PATCH repos/you/r/releases/1 --input list.json", "ask"),
        ("-X PATCH repos/you/r/releases/1 --input -", "ask"),
        ('-X PATCH repos/you/r/releases/1 -f "$K=x"', "ask"),
        ("-X PATCH repos/you/r/releases/1 -F dr{aft,x}=false", "ask"),
        ('-X PATCH repos/you/r/releases/1 -f "$K=x" -F draft=false', "deny"),
        ("-X PATCH repos/upstream-org/x/releases/1 --input -", "deny"),
        ("-X PATCH repos/you/r/releases/1 -F body=@n.md", None),
        ("-X PATCH repos/you/r/releases/1 -F body=@n.md -f name=draft", None),
        ("-X PATCH repos/you/r/releases/1 --input b.json", None),
        ("-X PATCH repos/upstream-org/x/releases/1 -F body=@n.md", "deny"),
        ("repos/you/r/releases/tags/v1", None),
    ],
)
def test_releases(work: Path, profiles_list: Path, args: str, expected: str | None) -> None:
    """Creating and publishing releases and their files is denied; notes go by the profile."""
    assert verdict(f"gh api {args}", work, profiles_list) == expected


def test_a_release_body_that_the_line_may_write(work: Path, profiles_list: Path) -> None:
    """An ``--input`` body asks after another command, which may write it first."""
    edit = "gh api -X PATCH repos/you/r/releases/1"
    line = f"cp draft.json b.json; {edit}"
    assert verdict(f"{line} --input b.json", work, profiles_list) == "ask"
    assert verdict(f"{line} -F body=@n.md", work, profiles_list) is None


# Doubts beside a denial


@pytest.mark.parametrize(
    "write",
    [
        "-X PUT repos/you/r/pulls/5/merge",
        "-X DELETE repos/you/r/labels/x",
        "-X PATCH repos/you/r -f visibility=public",
        "-X PUT repos/you/r/actions/secrets/X -f encrypted_value=x",
        "-X PUT repos/you/r/contents/x -f branch=main",
        "-X POST repos/you/r/releases -f tag_name=v1",
        "-X PATCH repos/you/r/releases/1 -F draft=false",
        "-X POST repos/you/r/new/merge-queue -f x=y",
    ],
)
@pytest.mark.parametrize(
    "line",
    [
        '{} -f x="$(date)"',
        '{} -X "$M"',
        '{} --method "$M"',
        '{} "$MORE"',
        "$X; {}",
        'eval "$X"; {}',
        "gh api -X PATCH repos/you/r/releases/2 --input list.json; {}",
        "gh api -X POST repos/$O/$R/new/secrets-x -f x=y; {}",
        "{}; gh api -X POST repos/$O/$R/new/secrets-x -f x=y",
        '{} | gh api -X PUT "$API/you/r/pulls/5/merge" --input -',
    ],
)
def test_a_doubt_hides_no_denial(work: Path, profiles_list: Path, line: str, write: str) -> None:
    """A line with a part that the gate can't read is still denied for a denied write in it."""
    command = line.replace("{}", f"gh api {write}")
    assert verdict(command, work, profiles_list) == "deny", command
