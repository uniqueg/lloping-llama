"""Tests of the profile gate on GitLab: git remotes, glab commands and hosts.

No test runs glab or calls a GitLab instance: the gate only reads the command
line and the local git configuration.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import REAL_SSH_HOSTNAME

import profile_gate as pg

Result = tuple[str, str] | None

PROFILES = """\
version: 1
unknown: ask
repositories:
  - match: git.example.org/team/app
    profile: owner-shared
    co_owners: [erin]
  - match: git.example.org/team/sub/deep
    profile: owner-sole
  - match: git.example.org/sandbox/*
    profile: owner-sole
  - match: git.example.org/upstream/*
    profile: contributor
  - match: git.example.org/guarded/app
    profile: owner-sole
    merge_asks: {who: erin, paths: [hooks/]}
  - match: you/*
    profile: owner-sole
  - match: upstream-org/*
    profile: contributor
"""

APP = "https://git.example.org/team/app"
UPSTREAM = "git@git.example.org:upstream/tool.git"


@pytest.fixture
def profiles(tmp_path: Path) -> Path:
    """Write a profiles file with GitLab and GitHub entries.

    Args:
        tmp_path: The test's directory.

    Returns:
        The file's path.
    """
    path = tmp_path / "profiles.yaml"
    path.write_text(PROFILES, encoding="utf-8")
    return path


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


def verdict(result: Result) -> str | None:
    """Get the verdict of a result.

    Args:
        result: A result of ``run``.

    Returns:
        ``deny``, ``ask`` or None.
    """
    return result[0] if result else None


# git push to GitLab remotes


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("git@git.example.org:team/app.git", None),
        ("https://git.example.org/team/app.git", None),
        ("ssh://git@git.example.org:2222/team/sub/deep.git", None),
        ("git@git.example.org:sandbox/mine.git", None),
        (UPSTREAM, "deny"),
        ("https://GIT.example.org/Upstream/Tool/", "deny"),
        # GitHub regressions
        ("git@github.com:upstream-org/tool.git", "deny"),
        ("git@github.com:you/tool.git", None),
        ("github-work:you/tool.git", None),
        ("github.com-work:upstream-org/tool.git", "deny"),
    ],
)
def test_push_by_host_qualified_profile(
    make_repo: Callable[..., Path], profiles: Path, url: str, expected: str | None
) -> None:
    """GitLab remotes, subgroups included, map to host-qualified entries."""
    repo = make_repo(origin=url)
    assert verdict(run("git push origin feature", repo, profiles)) == expected


def test_unknown_repo_on_known_host_asks_once(
    make_repo: Callable[..., Path], profiles: Path
) -> None:
    """A repository on a host that profiles.yaml lists is an unknown repository."""
    repo = make_repo(origin="git@git.example.org:other/sub/thing.git")
    assert run("git push origin x", repo, profiles) == (
        "ask",
        f"profile-gate: git.example.org/other/sub/thing has no profile; record one in "
        f"{profiles}, then go on",
    )
    assert run("git push origin x", repo, profiles) is None


@pytest.mark.parametrize(
    "url",
    [
        "git@gitlab.other.org:you/tool.git",
        "https://gitlab.other.org/group/sub/tool.git",
        "ssh://server/srv/git/tool.git",
        "unlisted-alias:you/tool.git",
    ],
)
def test_unknown_host_is_contributor(
    make_repo: Callable[..., Path], profiles: Path, url: str
) -> None:
    """Hosts without entries get contributor rights, not a GitHub owner/repo profile."""
    repo = make_repo(origin=url)
    result = run("git push origin x", repo, profiles)
    assert verdict(result) == "deny"
    assert result is not None
    assert "(contributor)" in result[1]
    assert "unknown host" in result[1]


def test_unknown_host_merge_is_denied(tmp_path: Path, profiles: Path) -> None:
    """A merge on an unknown host is denied like a contributor's."""
    result = run("glab mr merge 1 -R https://gitlab.other.org/you/tool", tmp_path, profiles)
    assert verdict(result) == "deny"
    assert result is not None
    assert "don't merge" in result[1]


# glab mr merge


@pytest.mark.parametrize(
    "command",
    [
        f"glab mr merge 5 -R {APP}",
        f"glab mr accept 5 --repo {APP}",
        f"glab mr merge 5 --repo={APP}",
        f"glab mr -R {APP} merge 5",
        "glab mr merge 5 -R git@git.example.org:team/app.git",
        f"glab mr merge {APP}/-/merge_requests/5",
        f"glab mr merge -y -s -d 5 -R{APP}",
    ],
)
def test_glab_merge_by_profile(tmp_path: Path, profiles: Path, command: str) -> None:
    """`glab mr merge` applies the owner-shared profile of the GitLab project."""
    assert run(command, tmp_path, profiles) == (
        "ask",
        "profile-gate: glab mr merge in git.example.org/team/app (owner-shared): merging "
        "needs consensus with erin",
    )


def test_glab_merge_profiles(tmp_path: Path, profiles: Path) -> None:
    """owner-sole projects merge freely; contributor projects deny."""
    sandbox = "https://git.example.org/sandbox/x"
    assert run(f"glab mr merge 1 -R {sandbox}", tmp_path, profiles) is None
    assert verdict(run(f"glab mr merge 1 -R {UPSTREAM}", tmp_path, profiles)) == "deny"
    # A URL selector and --repo both count
    command = f"glab mr merge {APP}/-/merge_requests/1 -R {sandbox}"
    assert verdict(run(command, tmp_path, profiles)) == "ask"


def test_glab_merge_default_repo(make_repo: Callable[..., Path], profiles: Path) -> None:
    """Without --repo, every remote of the working directory counts."""
    repo = make_repo(origin="git@git.example.org:team/app.git", local="../elsewhere")
    assert verdict(run("glab mr merge", repo, profiles)) == "ask"
    both = make_repo("both", origin="git@git.example.org:sandbox/x.git", upstream=UPSTREAM)
    assert verdict(run("glab mr merge 3", both, profiles)) == "deny"
    assert verdict(run("cd both && glab mr merge 3", both.parent, profiles)) == "deny"
    assert verdict(run("bash -c 'glab mr merge 3'", both, profiles)) == "deny"


def test_glab_merge_without_remotes_asks(tmp_path: Path, profiles: Path) -> None:
    """Outside a repository and without --repo, the gate can't tell the project."""
    result = run("glab mr merge 1", tmp_path, profiles)
    assert result == ("ask", "profile-gate: cannot tell which repository glab targets")


def test_glab_repo_without_host(
    make_repo: Callable[..., Path],
    profiles: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--repo without a host takes it from GITLAB_HOST, else the remotes and gitlab.com."""
    # No host anywhere: gitlab.com, an unknown host
    result = run("glab mr merge 1 -R team/app", tmp_path, profiles)
    assert result is not None
    assert "gitlab.com/team/app" in result[1]
    assert "a full URL in --repo, or GITLAB_HOST" in result[1]
    assert result[0] == "deny"
    # The working directory's GitLab host counts, and so does glab's default
    repo = make_repo(origin="git@git.example.org:sandbox/x.git", gh="git@github.com:you/x.git")
    result = run("glab mr merge 1 -R team/app", repo, profiles)
    assert result is not None
    assert "gitlab.com/team/app" in result[1]
    assert result[0] == "deny"
    # glab api takes the working directory's host
    command = "glab api -X PUT projects/team%2Fapp/merge_requests/1/merge"
    assert verdict(run(command, repo, profiles)) == "ask"
    # A plain assignment without export doesn't reach glab
    command = "GITLAB_HOST=git.example.org; glab mr merge 1 -R sandbox/x"
    assert verdict(run(command, tmp_path, profiles)) == "deny"
    command = "declare -x GITLAB_HOST=git.example.org; glab mr merge 1 -R sandbox/x"
    assert run(command, tmp_path, profiles) is None
    command = "declare -r GITLAB_HOST=git.example.org; glab mr merge 1 -R sandbox/x"
    assert verdict(run(command, tmp_path, profiles)) == "deny"
    # GITLAB_HOST (a URL or a host), also as a prefix of the command
    command = "GITLAB_HOST=https://git.example.org:8443/ glab mr merge 1 -R team/app"
    assert verdict(run(command, tmp_path, profiles)) == "ask"
    monkeypatch.setenv("GL_HOST", "git.example.org")
    assert verdict(run("glab mr merge 1 -R team/app", tmp_path, profiles)) == "ask"
    # Exported earlier in the command line; an unknown value asks
    command = "export GITLAB_HOST=git.example.org; glab mr merge 1 -R sandbox/x"
    assert run(command, tmp_path, profiles) is None
    result = run("GITLAB_HOST=$(pick) glab mr merge 1 -R team/app", tmp_path, profiles)
    assert result == (
        "ask",
        "profile-gate: cannot tell the GitLab host: GITLAB_HOST isn't expanded",
    )


def test_glab_repo_group_paths(tmp_path: Path, profiles: Path) -> None:
    """GROUP/NAMESPACE/REPO and HOST/GROUP/REPO readings both count."""
    env = "GITLAB_HOST=git.example.org "
    assert run(env + "glab mr merge 1 -R team/sub/deep", tmp_path, profiles) is None
    # Read as a host-qualified name too: the contributor entry wins
    command = env + "glab mr merge 1 -R git.example.org/upstream/tool"
    assert verdict(run(command, tmp_path, profiles)) == "deny"


@pytest.mark.parametrize("value", ["app", "123", "https://git.example.org/app"])
def test_glab_unreadable_repo_asks(tmp_path: Path, profiles: Path, value: str) -> None:
    """A --repo or --head value that names no project (e.g. a project ID) asks."""
    for command in (f"glab mr merge 1 -R {value}", f"glab mr create --fill -H {value}"):
        result = run(command, tmp_path, profiles)
        assert result is not None, command
        assert result[0] == "ask", command
        assert "cannot read the repository" in result[1], command


def test_glab_merge_is_auto_by_default() -> None:
    """`glab mr merge` waits for the pipeline unless --auto-merge=false."""
    ctx = pg.Context(None)
    url = "-R https://git.example.org/team/app"
    for args, auto in [("", True), ("--auto-merge", True), ("--auto-merge=false", False)]:
        actions = pg.glab_actions(f"glab mr merge 3 {url} {args}".split(), ctx)
        assert len(actions) == 1
        action = actions[0]
        assert isinstance(action, pg.PullMerge)
        assert (action.auto, action.gitlab, action.pr) == (auto, True, "3"), args


def test_glab_merge_guarded_paths_ask(tmp_path: Path, profiles: Path) -> None:
    """Guarded paths on GitLab always ask: the gate can't list an MR's files."""
    result = run("glab mr merge 4 -R https://git.example.org/guarded/app", tmp_path, profiles)
    assert result == (
        "ask",
        "profile-gate: glab mr merge in git.example.org/guarded/app (owner-sole): cannot "
        "list the files of GitLab merge request !4; PRs that touch guarded paths wait for erin",
    )


# glab mr create, rebase, for


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("--draft --title x --description y", None),
        ("--fill --push=false", None),
        ("-f --push=0", None),
        ("--fill", "deny"),
        ("-f", "deny"),
        ("-fy --draft", "deny"),
        ("--push", "deny"),
        ("--push=true --draft", "deny"),
        ("--fill=false --push", "deny"),
        ("--create-source-branch -s x -b main", "deny"),
        ("-t x --fill -R https://git.example.org/sandbox/x", "deny"),
    ],
)
def test_glab_create_pushes(
    make_repo: Callable[..., Path], profiles: Path, args: str, expected: str | None
) -> None:
    """`glab mr create` pushes with --push or --fill (unless --push=false)."""
    repo = make_repo(origin=UPSTREAM)
    result = run(f"glab mr create {args}", repo, profiles)
    assert verdict(result) == expected
    if result:
        assert "glab mr create" in result[1]


def test_glab_create_head_repo(make_repo: Callable[..., Path], profiles: Path) -> None:
    """With --head, the push goes to the head project only."""
    repo = make_repo(origin=UPSTREAM)
    head = "https://git.example.org/sandbox/fork"
    command = f"glab mr create --fill -H {head} -R {UPSTREAM} -b main"
    assert run(command, repo, profiles) is None
    command = f"glab mr create --fill --head {UPSTREAM} -b main"
    assert verdict(run(command, repo, profiles)) == "deny"


def test_glab_create_with_repo_outside_a_clone(tmp_path: Path, profiles: Path) -> None:
    """Outside a clone, a push to --repo still counts; without --repo, the gate asks."""
    result = run("glab mr create --fill", tmp_path, profiles)
    assert result == ("ask", "profile-gate: cannot tell which repository glab targets")
    assert run(f"glab mr create --fill -R {APP}", tmp_path, profiles) is None
    assert verdict(run(f"glab mr create --fill -R {UPSTREAM}", tmp_path, profiles)) == "deny"


def test_glab_create_auto_merge(tmp_path: Path, profiles: Path) -> None:
    """--auto-merge merges later: the target project's merge rules apply."""
    result = run(f"glab mr create --draft --auto-merge -R {APP}", tmp_path, profiles)
    assert result is not None
    assert result[0] == "ask"
    assert "glab mr create --auto-merge" in result[1]
    assert run(f"glab mr create --auto-merge=false -R {APP}", tmp_path, profiles) is None


@pytest.mark.parametrize(
    "command",
    [
        "glab mr rebase 3",
        f"glab mr rebase {UPSTREAM.replace('git@git.example.org:', 'https://git.example.org/')}"
        "/-/merge_requests/3",
        "glab mr for 7 -b main",
        "glab release create v1.0 --ref main -N notes",
        "glab stack sync",
    ],
)
def test_glab_branch_changes(tmp_path: Path, profiles: Path, command: str) -> None:
    """`glab mr rebase` and `glab mr for` change branches of the project."""
    result = run(f"{command} -R {UPSTREAM}", tmp_path, profiles)
    assert verdict(result) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "glab mr view 1",
        "glab mr list -R team/app",
        "glab ci status",
        "glab ci view",
        "glab mr update 1 --ready",
        "glab mr approve 1",
        "glab",
        "glab --version",
        "glab api projects/team%2Fapp/merge_requests",
        "glab api user",
        "glab api -X POST projects/team%2Fapp/issues -f title=x",
        "glab api",
    ],
)
def test_other_glab_commands_pass(
    make_repo: Callable[..., Path], profiles: Path, command: str
) -> None:
    """Reads and other glab commands pass."""
    repo = make_repo(origin=UPSTREAM)
    assert run(command, repo, profiles) is None


# glab api


@pytest.mark.parametrize(
    "args",
    [
        "-X PUT projects/upstream%2Ftool/merge_requests/1/merge",
        "--method put projects/upstream%2ftool/merge_requests/1/merge",
        "-X POST projects/upstream%2Ftool/merge_requests/1/merge_when_pipeline_succeeds",
        "-X PUT projects/upstream%2Ftool/merge_requests/1/rebase",
        "projects/upstream%2Ftool/repository/branches -f branch=x -f ref=main",
        "-X DELETE projects/upstream%2Ftool/repository/branches/x",
        "-X DELETE projects/upstream%2Ftool/repository/merged_branches",
        "projects/upstream%2Ftool/repository/tags -F tag_name=v1 -F ref=main",
        "-X PUT projects/upstream%2Ftool/repository/files/a%2Fb.txt --input body.json",
        "projects/upstream%2Ftool/repository/commits --input body.json",
        "projects/upstream%2Ftool/repository/commits/abc/cherry_pick -f branch=main",
        "-X PUT projects/upstream%2Ftool/repository/submodules/lib -f commit_sha=abc",
        "--form a=b /projects/upstream%2Ftool/repository/branches",
        "-X PUT https://git.example.org/api/v4/projects/upstream%2Ftool/merge_requests/1/merge",
        "-X PUT projects/:id/merge_requests/1/merge",
        "-X PUT projects/:fullpath/merge_requests/1/merge",
        "-X PUT 'projects/:namespace%2F:repo/merge_requests/1/merge'",
    ],
)
def test_glab_api_gated(make_repo: Callable[..., Path], profiles: Path, args: str) -> None:
    """`glab api` writes to refs, files and merges apply the project's profile."""
    repo = make_repo(origin=UPSTREAM)
    result = run(f"glab api --hostname git.example.org {args}", repo, profiles)
    assert verdict(result) == "deny", args


def test_glab_api_merge_by_profile(tmp_path: Path, profiles: Path) -> None:
    """A merge through glab api asks in an owner-shared project."""
    command = (
        "glab api --hostname git.example.org -X PUT projects/team%2Fapp/merge_requests/2/merge"
    )
    result = run(command, tmp_path, profiles)
    assert result is not None
    assert result[0] == "ask"
    assert "consensus with erin" in result[1]


def test_glab_api_unresolvable_asks(tmp_path: Path, profiles: Path) -> None:
    """Project IDs and custom placeholders can't be resolved: the gate asks."""
    for endpoint in (
        "projects/123/merge_requests/1/merge",
        "projects/:proj/merge_requests/1/merge",
    ):
        result = run(f"glab api -X PUT {endpoint}", tmp_path, profiles)
        assert result is not None
        assert result[0] == "ask", endpoint
        assert "cannot tell which repository" in result[1]


def test_glab_api_graphql(tmp_path: Path, profiles: Path) -> None:
    """GitLab GraphQL mutations ask; queries pass."""
    result = run("glab api graphql -f query='mutation { mergeRequestAccept }'", tmp_path, profiles)
    assert result is not None
    assert result[0] == "ask"
    assert "GraphQL mutation" in result[1]
    assert run("glab api graphql -f query='{ currentUser { name } }'", tmp_path, profiles) is None
    (tmp_path / "q.json").write_text('{"query": "mutation { commitCreate }"}', encoding="utf-8")
    assert verdict(run("glab api graphql --input q.json", tmp_path, profiles)) == "ask"


# Regressions from the adversarial review


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://git.example.org/api/graphql",
        "HTTPS://git.example.org/api/graphql",
        "api/graphql",
        "/api/graphql",
    ],
)
def test_glab_graphql_endpoint_forms(tmp_path: Path, profiles: Path, endpoint: str) -> None:
    """Every spelling of the GraphQL endpoint is checked for mutations."""
    result = run(f"glab api {endpoint} -f query='mutation {{ x }}'", tmp_path, profiles)
    assert verdict(result) == "ask", endpoint


def test_glab_graphql_json_escapes(tmp_path: Path, profiles: Path) -> None:
    """JSON escapes in an --input body don't hide a mutation."""
    body = '{"query": "\\u006dutation { mergeRequestAccept }"}'
    (tmp_path / "q.json").write_text(body, encoding="utf-8")
    assert verdict(run("glab api graphql --input q.json", tmp_path, profiles)) == "ask"


@pytest.mark.parametrize(
    "endpoint",
    [
        "HTTPS://git.example.org/api/v4/projects/upstream%2Ftool/merge_requests/1/merge",
        "https://example.org/gitlab/api/v4/projects/upstream%2Ftool/merge_requests/1/merge",
    ],
)
def test_glab_api_url_forms(tmp_path: Path, profiles: Path, endpoint: str) -> None:
    """Upper-case schemes and relative URL roots still reach the REST rules."""
    command = f"glab api -X PUT {endpoint} --hostname git.example.org"
    result = run(command, tmp_path, profiles)
    assert result is not None, endpoint


@pytest.mark.parametrize(
    "args",
    [
        "projects/upstream%2Ftool/repository/changelog -f version=1.0.0",
        "projects/upstream%2Ftool/merge_trains/merge_requests/1 -f sha=abc",
        "projects/upstream%2Ftool/releases -f tag_name=v1 -f ref=main",
    ],
)
def test_glab_api_more_write_routes(tmp_path: Path, profiles: Path, args: str) -> None:
    """Changelog commits, merge trains and releases with new tags are gated."""
    result = run(f"glab api --hostname git.example.org {args}", tmp_path, profiles)
    assert verdict(result) == "deny", args


def test_glab_merge_train_names_the_mr(tmp_path: Path, profiles: Path) -> None:
    """A merge-train merge is a merge of that MR (guarded paths ask by number)."""
    command = (
        "glab api --hostname git.example.org projects/guarded%2Fapp/merge_trains/merge_requests/7"
        " -f sha=abc"
    )
    result = run(command, tmp_path, profiles)
    assert result is not None
    assert "merge request !7" in result[1]


def test_github_alias_remote_is_no_gitlab_host(
    make_repo: Callable[..., Path], profiles: Path
) -> None:
    """A GitHub clone through an SSH alias doesn't lend glab its host."""
    repo = make_repo(origin="git@github-work:you/foo.git")
    result = run("glab mr merge 1 -R you/foo", repo, profiles)
    assert result is not None
    assert "gitlab.com/you/foo" in result[1]
    assert result[0] == "deny"


@pytest.mark.parametrize(
    "command",
    [
        'glab mr create -t x "$(printf -- --push)"',
        "glab mr create -t x $FLAGS",
        'glab mr merge 1 -R "$REPO"',
        'glab mr merge 1 -R "a/$(pick)"',
        'glab api -X "$M" projects/team%2Fapp/merge_requests/1/merge',
        'glab api -X PUT "$(echo projects/team%2Fapp/merge_requests/1/merge)"',
        "glab api --hostname $H -X PUT projects/team%2Fapp/merge_requests/1/merge",
        "glab mr rebase $MR",
    ],
)
def test_glab_unexpanded_words_ask(tmp_path: Path, profiles: Path, command: str) -> None:
    """Words the gate can't expand may turn into flags, methods or targets: ask."""
    result = run(command, tmp_path, profiles)
    assert result is not None, command
    assert result[0] == "ask", command
    assert "isn't expanded" in result[1], command


def test_glab_unexpanded_values_of_text_options_pass(tmp_path: Path, profiles: Path) -> None:
    """Titles and descriptions from variables can't change what is gated."""
    command = 'glab mr create --draft -t "$TITLE" --description "$(cat body.md)" -R team/app'
    assert run(command, tmp_path, profiles) is None


def test_short_option_equals_value(tmp_path: Path, profiles: Path) -> None:
    """-R=value is read as pflag reads it, for glab and gh."""
    env = "GITLAB_HOST=git.example.org "
    assert verdict(run(env + "glab mr merge 1 -R=upstream/tool", tmp_path, profiles)) == "deny"
    command = "glab mr create --fill -H=git@git.example.org:upstream/tool.git"
    assert verdict(run(command, tmp_path, profiles)) == "deny"
    assert verdict(run("gh pr merge 1 -R=upstream-org/tool", tmp_path, profiles)) == "deny"


# Regressions from the second review round


@pytest.mark.parametrize(
    "command",
    [
        'glab api graphql -f query="$(cat merge.graphql)"',
        'glab api graphql -f query="$QUERY"',
        "glab api graphql -F query=`cat merge.graphql`",
        'gh api graphql -f query="$(cat merge.graphql)"',
    ],
)
def test_unexpanded_graphql_queries_ask(tmp_path: Path, profiles: Path, command: str) -> None:
    """A GraphQL query the gate can't expand may hold a mutation: ask."""
    result = run(command, tmp_path, profiles)
    assert result is not None, command
    assert result[0] == "ask", command


def test_graphql_variables_pass(tmp_path: Path, profiles: Path) -> None:
    """GraphQL variables ($id) are no shell expansions."""
    query = "mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { id } } }"
    assert run(f"gh api graphql -f query='{query}' -f id=x", tmp_path, profiles) is None


@pytest.mark.parametrize(
    "command",
    [
        f"glab mr --yes=true merge 5 -R {APP}",
        f"glab mr -y merge 5 -R {APP}",
        "glab --method=PUT --hostname=git.example.org api "
        "projects/team%2Fapp/merge_requests/1/merge",
    ],
)
def test_flags_before_the_subcommand(tmp_path: Path, profiles: Path, command: str) -> None:
    """Flags before the subcommand don't hide it."""
    assert verdict(run(command, tmp_path, profiles)) == "ask", command


def test_gh_flags_before_and_in_clusters(tmp_path: Path, profiles: Path) -> None:
    """`gh` reads flags before the subcommand and -R at the end of a cluster."""
    for command in (
        "gh pr --squash=true merge 5 -R upstream-org/tool",
        "gh pr merge -dR upstream-org/tool 5",
        "gh pr merge -dRupstream-org/tool 5",
        "gh -R upstream-org/tool pr merge 5",
    ):
        assert verdict(run(command, tmp_path, profiles)) == "deny", command
    assert verdict(
        run("gh api -XPUT repos/upstream-org/tool/pulls/1/merge", tmp_path, profiles)
    ) == ("deny")


@pytest.mark.parametrize(
    "endpoint",
    [
        "projects//upstream%2Ftool/merge_requests/1/merge",
        "projects/upstream%2Ftool//merge_requests/1/merge",
        "https://git.example.org/api/v4//projects/upstream%2Ftool/merge_requests/1/merge",
        "'projects/upstream%2Ftool/merge_requests/1/merge#x'",
        "projects/upstream%2Ftool/merge_requests/1/merge.json",
        "projects/upstream%2Ftool/merge_requests/1/merge/",
    ],
)
def test_glab_api_path_variants(tmp_path: Path, profiles: Path, endpoint: str) -> None:
    """Path variants the server normalises still match the REST rules."""
    command = f"glab api --hostname git.example.org -X PUT {endpoint}"
    assert verdict(run(command, tmp_path, profiles)) == "deny", endpoint


@pytest.mark.parametrize(
    "endpoint", ["https://git.example.org/api/graphql/", "api/graphql.json", "graphql/"]
)
def test_glab_graphql_path_variants(tmp_path: Path, profiles: Path, endpoint: str) -> None:
    """GraphQL endpoint variants are still checked for mutations."""
    result = run(f"glab api {endpoint} -f query='mutation {{ x }}'", tmp_path, profiles)
    assert verdict(result) == "ask", endpoint


def test_glab_file_named_graphql_is_gated(tmp_path: Path, profiles: Path) -> None:
    """A write to a file named graphql still gets the project's verdict."""
    endpoint = "projects/upstream%2Ftool/repository/files/graphql"
    command = f"glab api --hostname git.example.org -X PUT {endpoint} -f content=x"
    assert verdict(run(command, tmp_path, profiles)) == "deny"


def test_glab_api_reads_with_unexpanded_words_ask(tmp_path: Path, profiles: Path) -> None:
    """An unexpanded endpoint may split into a method and a route: even reads ask."""
    result = run("glab api projects/$ID/pipelines", tmp_path, profiles)
    assert verdict(result) == "ask"
    assert run("glab api projects/team%2Fapp/pipelines", tmp_path, profiles) is None


def test_glab_unparsable_command_asks(tmp_path: Path, profiles: Path) -> None:
    """A glab merge in a command with unbalanced quotes asks."""
    result = run("glab mr merge 1 'oops", tmp_path, profiles)
    assert result == ("ask", "profile-gate: cannot parse the command")


# Units


@pytest.mark.parametrize(
    ("url", "repo"),
    [
        ("git@git.example.org:a/b/c.git", "git.example.org/a/b/c"),
        ("https://git.example.org/a/b", "git.example.org/a/b"),
        ("https://github.com/a/b/c", None),
        ("git@git.example.org:a.git", None),
    ],
)
def test_repo_from_url_subgroups(url: str, repo: str | None) -> None:
    """GitLab paths may have subgroups; GitHub paths stay owner/repo."""
    assert pg.repo_from_url(url) == repo


@pytest.mark.parametrize(
    ("args", "options", "positionals"),
    [
        (["-fy", "x"], {"-f": [""], "-y": [""]}, ["x"]),
        (["-yRa/b"], {"-y": [""], "-R": ["a/b"]}, []),
        (["-yR", "a/b", "1"], {"-y": [""], "-R": ["a/b"]}, ["1"]),
        (["--push=false", "--", "-f"], {"--push": ["false"]}, ["-f"]),
        (["-R"], {"-R": [""]}, []),
        (["-"], {}, ["-"]),
    ],
)
def test_split_cobra(
    args: list[str], options: dict[str, list[str]], positionals: list[str]
) -> None:
    """Short flag clusters split into flags, with a value flag taking the rest."""
    assert pg.split_cobra(args, {"-R", "--repo"}) == (options, positionals)


@pytest.mark.parametrize(
    ("values", "expected"),
    [([], None), ([""], True), (["true"], True), (["F"], False), (["maybe"], True)],
)
def test_flag_value(values: list[str], expected: bool | None) -> None:
    """Boolean flags read like cobra's; an unreadable value counts as set."""
    assert pg.flag_value(values) is expected


def test_ssh_hostname(monkeypatch: pytest.MonkeyPatch) -> None:
    """`ssh -G` resolves aliases; failures and odd hosts give None."""
    calls: list[list[str]] = []

    def fake_run(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401 - mirrors subprocess.run
        calls.append(args)
        out = "user git\nhostname github.com\nport 22\n" if args[-1] == "work" else ""
        return subprocess.CompletedProcess(args, 0 if out else 255, out, "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert REAL_SSH_HOSTNAME("work") == "github.com"
    assert calls == [["ssh", "-G", "--", "work"]]
    assert REAL_SSH_HOSTNAME("missing") is None
    assert REAL_SSH_HOSTNAME("-oProxyCommand=x") is None
    assert len(calls) == 2

    def no_hostname(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401 - mirrors subprocess.run
        return subprocess.CompletedProcess(args, 0, "user git\n", "")

    monkeypatch.setattr(subprocess, "run", no_hostname)
    assert REAL_SSH_HOSTNAME("work") == "github.com", "answers are cached"
    REAL_SSH_HOSTNAME.cache_clear()
    assert REAL_SSH_HOSTNAME("work") is None

    def broken(*_: Any, **__: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401 - mirrors subprocess.run
        raise OSError("no ssh")

    monkeypatch.setattr(subprocess, "run", broken)
    REAL_SSH_HOSTNAME.cache_clear()
    assert REAL_SSH_HOSTNAME("work") is None


def test_gitlab_host_of() -> None:
    """Host settings may be URLs with ports and paths."""
    assert pg.host_of("https://Git.Example.org:8443/x/") == "git.example.org"
    assert pg.host_of("git.example.org") == "git.example.org"
    assert pg.host_of("") is None
