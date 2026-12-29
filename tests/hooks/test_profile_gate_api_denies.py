"""Tests of the profile gate's hard denies of ``gh api`` writes (#123).

Every protection of the substring deny globs that settings used to carry
(``gh api *merge*``, ``*DELETE*``, ``*protection*``, ``*rulesets*``,
``*collaborators*``, ``*secrets*``, ``*hooks*``, ``*environments*``,
``*--input*``, ``*=@/home/*``, ``*=@~*``, ``*=@.*``, ...) has a denied case
here, by method and endpoint instead of by word; the globs' false positives
(reads, reply bodies in a work folder, words in other paths) pass.

The repositories are ``you/*`` (``owner-sole``), so the profile itself has no
objection: every deny comes from the new checks. No test runs gh or calls
GitHub.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import profile_gate as pg
import profile_gate_api as pga

Result = tuple[str, str] | None


def run(command: str, cwd: Path, config: Path, environ: dict[str, str] | None = None) -> Result:
    """Run the hook on a command.

    Args:
        command: The Bash command.
        cwd: The working directory.
        config: The profiles file.
        environ: More environment variables for the hook.

    Returns:
        The verdict and the reason, or None for no objection.
    """
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(cwd),
        "session_id": "s1",
    }
    out = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(config), **(environ or {})})
    if not out:
        return None
    spec = json.loads(out)["hookSpecificOutput"]
    return spec["permissionDecision"], spec["permissionDecisionReason"]


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make a work folder the only allowed root for body files.

    Args:
        tmp_path: The test's directory.
        monkeypatch: Pytest's monkeypatch.

    Returns:
        The work folder.
    """
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv(pg.FILE_ROOTS_ENV, str(work))
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.setattr(pg, "CLAUDE_TMP", tmp_path / "claude-tmp")
    return work


# REST writes, by intent of the glob that covered them


@pytest.mark.parametrize(
    "args",
    [
        # *merge*, *Merge*: merges
        "-X PUT repos/you/r/pulls/1/merge",
        "--method PUT repos/you/r/pulls/1/merge -f merge_method=squash",
        "--method=put repos/you/r/pulls/1/merge",
        "-XPUT repos/you/r/pulls/1/merge",
        "repos/you/r/merges -f base=main -f head=feat",
        "-X POST repos/you/r/merge-upstream -f branch=main",
        "-X PUT https://api.github.com/repos/you/r/pulls/1/merge",
        # *DELETE*, *delete*: deletes, any endpoint
        "-X DELETE repos/you/r/git/refs/heads/feat",
        "--method DELETE repos/you/r",
        "-X delete repos/you/r/issues/1/labels/bug",
        "-X DELETE repos/you/r/releases/1",
        "-X DELETE orgs/o/members/someone",
        "-X DELETE user/keys/1",
        # *protection*: branch and tag protection
        "-X PUT repos/you/r/branches/main/protection --input p.json",
        "-X DELETE repos/you/r/branches/main/protection",
        "-X POST repos/you/r/branches/main/protection/enforce_admins",
        "-X PATCH repos/you/r/branches/main/protection/required_pull_request_reviews",
        "-X POST repos/you/r/tags/protection -f pattern=v*",
        # *rulesets*
        "-X POST repos/you/r/rulesets --input r.json",
        "-X PUT repos/you/r/rulesets/5 -f enforcement=disabled",
        "-X POST orgs/o/rulesets --input r.json",
        # *environments*: environments, their secrets and variables
        "-X PUT repos/you/r/environments/release",
        "-X PUT repos/you/r/environments/release/secrets/TOKEN -f encrypted_value=x",
        "-X POST repos/you/r/environments/release/variables -f name=A -f value=b",
        "-X POST repos/you/r/environments/release/deployment-branch-policies -f name=x",
        # *secrets*: Actions, Dependabot and Codespaces secrets and variables
        "-X PUT repos/you/r/actions/secrets/TOKEN -f encrypted_value=x",
        "-X PUT repos/you/r/dependabot/secrets/TOKEN -f encrypted_value=x",
        "-X PUT repos/you/r/codespaces/secrets/TOKEN -f encrypted_value=x",
        "-X POST repos/you/r/actions/variables -f name=A -f value=b",
        "-X PATCH repos/you/r/actions/variables/A -f value=b",
        "-X PUT orgs/o/actions/secrets/TOKEN -f encrypted_value=x",
        "-X PUT orgs/o/actions/secrets/X/repositories/1",
        "-X PUT orgs/o/actions/variables/X/repositories/1",
        "-X PUT orgs/o/actions/permissions/repositories/1",
        "-X POST orgs/o/hooks/1/deliveries/1/attempts",
        "-X POST orgs/o/actions/runners/registration-token",
        "-X POST repos/you/r/actions/runners/registration-token",
        "-X PUT repos/you/r/actions/oidc/customization/sub -F use_default=false",
        "-X PUT orgs/o/security-managers/teams/t",
        "-X PUT orgs/o/organization-roles/teams/t/1",
        "-X POST orgs/o/personal-access-token-requests/1 -f action=approve",
        "-X PUT user/codespaces/secrets/x -f encrypted_value=x",
        "-X POST repos/you/r/actions/runners/generate-jitconfig -f name=x",
        "-X PUT orgs/o/actions/runner-groups/1/repositories/2",
        "-X POST orgs/o/organization-roles -f name=x",
        "-X PUT user/installations/1/repositories/2",
        "-X PUT repos/you/r/actions/permissions -F enabled=false",
        # *collaborators*: collaborators, invitations, teams, members
        "-X PUT repos/you/r/collaborators/someone -f permission=admin",
        "-X PATCH repos/you/r/invitations/1 -f permissions=admin",
        "-X PUT orgs/o/teams/t/repos/you/r -f permission=admin",
        "-X PUT orgs/o/memberships/someone -f role=admin",
        "-X PUT orgs/o/outside_collaborators/someone",
        "-X PUT teams/1/repos/you/r",
        # *hooks*: webhooks
        "-X POST repos/you/r/hooks -f name=web",
        "-X PATCH repos/you/r/hooks/1 -f active=true",
        "-X POST repos/you/r/hooks/1/tests",
        "-X POST orgs/o/hooks -f name=web",
        # Deploy keys and the user's keys
        "-X POST repos/you/r/keys -f key=ssh-ed25519",
        "-X POST user/keys -f key=ssh-ed25519",
        "-X POST user/gpg_keys -f armored_public_key=x",
        "-X POST user/ssh_signing_keys -f key=ssh-ed25519",
        # Repository and organisation settings, transfers
        "-X PATCH repos/you/r -f visibility=public",
        "-X PATCH repos/you/r -F private=false",
        "repos/you/r/transfer -f new_owner=elsewhere",
        "-X PUT repos/you/r/vulnerability-alerts",
        "-X PATCH orgs/o -f default_repository_permission=admin",
        "-X PATCH repositories/123 -f visibility=public",
        "-X PUT repositories/123/collaborators/someone",
    ],
)
def test_admin_writes_are_denied(tmp_path: Path, profiles_list: Path, args: str) -> None:
    """Writes the old globs blocked are denied by method and endpoint, in any profile."""
    result = run(f"gh api {args}", tmp_path, profiles_list)
    assert result is not None, args
    assert result[0] == "deny", (args, result)
    assert "never" in result[1], (args, result)


@pytest.mark.parametrize(
    "args",
    [
        # Reads that the *merge* glob denied (mergeable state before a merge)
        "repos/you/r/pulls/1 --jq .mergeable_state",
        "repos/you/r/pulls/1/merge",
        'graphql -f query=\'{ repository(owner:"you", name:"r") '
        "{ pullRequest(number: 1) { mergeStateStatus mergeable } } }'",
        # Reads of environments, rulesets, protection, collaborators, hooks, secrets
        "repos/you/r/environments",
        "repos/you/r/environments/release/secrets",
        "repos/you/r/rulesets",
        "repos/you/r/rules/branches/main",
        "repos/you/r/branches/main/protection",
        "repos/you/r/collaborators",
        "repos/you/r/hooks",
        "repos/you/r/actions/secrets",
        "-X GET repos/you/r/collaborators/someone/permission",
        # Words of the globs in other paths
        "repos/you/r/contents/src/hooks/useThing.ts",
        "-X GET repos/you/r/contents/docs/environments.md",
        # Writes that stay open: comments, issues, labels, reviews
        "repos/you/r/issues/1/comments -f body=ok",
        "-X PATCH repos/you/r/issues/1 -f state=closed",
        "repos/you/r/issues/1/labels -f 'labels[]=bug'",
        "repos/you/r/pulls/1/comments/9/replies -f body='deleted the merge'",
        "-X PATCH repos/you/r/pulls/1 -f title=x",
    ],
)
def test_reads_and_ordinary_writes_pass(tmp_path: Path, profiles_list: Path, args: str) -> None:
    """Reads and ordinary writes that the globs caught by word pass."""
    assert run(f"gh api {args}", tmp_path, profiles_list) is None, args


@pytest.mark.parametrize(
    "args",
    [
        "-X $METHOD repos/you/r/issues/1",
        '--method "$M" orgs/o/hooks',
        "-X POST $ORG_URL/hooks",
        "-X PUT orgs/$ORG/actions/secrets/TOKEN -f encrypted_value=x",
        "-X PATCH user/$WHAT -f x=y",
    ],
)
def test_unexpanded_writes_that_may_be_denied_ask(
    tmp_path: Path, profiles_list: Path, args: str
) -> None:
    """A method or endpoint the gate can't expand asks where it may be a denied write."""
    result = run(f"gh api {args}", tmp_path, profiles_list)
    assert result is not None, args
    assert result[0] == "ask", (args, result)


def test_unexpanded_comment_endpoint_passes(tmp_path: Path, profiles_list: Path) -> None:
    """A comment through variables can't be a denied write and passes."""
    command = "gh api repos/you/r/issues/$N/comments -f body=ok"
    assert run(command, tmp_path, profiles_list) is None


# GraphQL mutations


@pytest.mark.parametrize(
    "mutation",
    [
        "addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $id, body: $b})",
        "resolveReviewThread(input: {threadId: $id})",
        "unresolveReviewThread(input: {threadId: $id})",
        "addBlockedBy(input: {issueId: $a, blockingIssueId: $b})",
        "removeBlockedBy(input: {issueId: $a, blockingIssueId: $b})",
        "addSubIssue(input: {issueId: $a, subIssueId: $b})",
        "updateProjectV2ItemFieldValue(input: {projectId: $p, itemId: $i, fieldId: $f, value: $v})",
        "addProjectV2ItemById(input: {projectId: $p, contentId: $c})",
    ],
)
def test_allowed_mutations_pass(tmp_path: Path, profiles_list: Path, mutation: str) -> None:
    """Review-thread replies and the issue and board mutations the rules use pass."""
    query = f"mutation($id: ID!) {{ r: {mutation} {{ clientMutationId }} }}"
    command = f"gh api graphql -f query='{query}' -f id=X"
    assert run(command, tmp_path, profiles_list) is None, mutation


@pytest.mark.parametrize(
    "mutation",
    [
        "mergePullRequest",
        "enablePullRequestAutoMerge",
        "mergeBranch",
        "enqueuePullRequest",
        "deleteRef",
        "deleteIssue",
        "deleteProjectV2Item",
        "deleteRepository",
        "createBranchProtectionRule",
        "updateBranchProtectionRule",
        "deleteBranchProtectionRule",
        "createRepositoryRuleset",
        "updateRepositoryRuleset",
        "updateRepository",
        "updateProjectV2Field",
        "updateTeamsRepository",
        "deleteIssueComment",
        "transferRepository",
    ],
)
def test_other_mutations_are_denied(tmp_path: Path, profiles_list: Path, mutation: str) -> None:
    """Every mutation outside the allowed ones is denied, merges and deletes included."""
    query = f"mutation {{ {mutation}(input: {{}}) {{ clientMutationId }} }}"
    result = run(f"gh api graphql -f query='{query}'", tmp_path, profiles_list)
    assert result is not None, mutation
    assert result[0] == "deny", (mutation, result)
    assert mutation in result[1], (mutation, result)


def test_ref_mutations_still_ask(tmp_path: Path, profiles_list: Path) -> None:
    """Ref changes the gate checked before still ask (their repository is a node ID)."""
    query = "mutation { createRef(input: {}) { ref { name } } }"
    result = run(f"gh api graphql -f query='{query}'", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"
    assert "createRef" in result[1]


@pytest.mark.parametrize(
    "query",
    [
        # A second mutation behind an allowed one
        "mutation { resolveReviewThread(input: {}) { x } deleteIssue(input: {}) { x } }",
        # Aliases, comments and a named operation with variables
        "mutation M($a: ID!) @x { ok: resolveReviewThread(input: {}) { x }\n"
        "# resolveReviewThread\n  gone: deleteRef(input: {}) { x } }",
        # A query followed by a mutation in the same document
        "query { viewer { login } } mutation { updateRepository(input: {}) { x } }",
        # Escapes in a JSON body (see test_mutation_in_json_body)
        "mutation { mergePullRequest(input: {}) { x } }",
    ],
)
def test_hidden_mutations_are_denied(tmp_path: Path, profiles_list: Path, query: str) -> None:
    """A denied mutation anywhere in the document is found."""
    result = run(f"gh api graphql -f query='{query}'", tmp_path, profiles_list)
    assert result is not None, query
    assert result[0] == "deny", (query, result)


def test_mutation_in_json_body(tmp_path: Path, profiles_list: Path, roots: Path) -> None:
    """A mutation spelt with JSON escapes in an --input body is found."""
    body = roots / "q.json"
    body.write_text('{"query": "\\u006dutation { deleteIssue(input: {}) { x } }"}')
    result = run(f"gh api graphql --input {body}", tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"
    assert "deleteIssue" in result[1]


@pytest.mark.parametrize(
    "query",
    [
        "mutation { ...F }",
        "mutation { resolveReviewThread(input: {}) { x }",
        "mutation { 'x' }",
    ],
)
def test_unreadable_mutations_ask(tmp_path: Path, profiles_list: Path, query: str) -> None:
    """A mutation whose fields the gate can't read asks."""
    result = run(f'gh api graphql -f query="{query}"', tmp_path, profiles_list)
    assert result is not None, query
    assert result[0] == "ask", (query, result)


def test_queries_pass(tmp_path: Path, profiles_list: Path) -> None:
    """Queries pass, also with words like mutation or delete in strings and names."""
    query = '{ search(query: "mutation deleteRef", type: ISSUE, first: 1) { issueCount } }'
    assert run(f"gh api graphql -f query='{query}'", tmp_path, profiles_list) is None


# File arguments


@pytest.mark.parametrize(
    "template",
    [
        "gh api repos/you/r/issues/1/comments -F body=@{path}",
        "gh api repos/you/r/issues/1/comments --field body=@{path}",
        "gh api -X PATCH repos/you/r/issues/1 --input {path}",
        "gh api graphql -F query=@{path}",
    ],
)
def test_body_files_in_allowed_roots_pass(
    tmp_path: Path, profiles_list: Path, roots: Path, template: str
) -> None:
    """Body files in an allowed root pass (reply bodies in a work folder)."""
    body = roots / "clone" / ".git" / "reply-deleted-merge.md"
    body.parent.mkdir(parents=True)
    body.write_text("{ viewer { login } }")
    assert run(template.format(path=body), tmp_path, profiles_list) is None


def test_relative_body_file_in_a_root(tmp_path: Path, profiles_list: Path, roots: Path) -> None:
    """A relative path counts from the command's working directory."""
    (roots / "reply.md").write_text("A reply of some length.")
    command = "gh api repos/you/r/issues/1/comments -F body=@reply.md"
    assert run(command, roots, profiles_list) is None
    assert run(command, tmp_path, profiles_list) is not None


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "/root/.netrc",
        "~/.ssh/id_ed25519",
        "{home}/.config/gh/hosts.yml",
        "{work}/../secret.md",
        "{work}/.env",
        "{work}/clone/.ssh/x.md",
        "{work}/link.md",
    ],
)
def test_body_files_elsewhere_are_denied(
    tmp_path: Path, profiles_list: Path, roots: Path, path: str
) -> None:
    """Files outside the allowed roots, hidden ones and symlinks out of them are denied."""
    home = tmp_path / "home"
    (home / ".config" / "gh").mkdir(parents=True)
    (home / ".config" / "gh" / "hosts.yml").write_text("token")
    (tmp_path / "secret.md").write_text("x")
    (roots / ".env").write_text("x")
    (roots / "link.md").symlink_to(tmp_path / "secret.md")
    filled = path.format(home=home, work=roots)
    for command in (
        f"gh api repos/you/r/issues/1/comments -F body=@{filled}",
        f"gh api -X GET search/issues -F q=@{filled}",
        f"gh api -X PATCH repos/you/r/issues/1 --input {filled}",
    ):
        result = run(command, tmp_path, profiles_list, {"HOME": str(home)})
        assert result is not None, command
        assert result[0] == "deny", (command, result)


@pytest.mark.parametrize(
    "path",
    [
        "$BODY",
        "$(mktemp)",
        '"$F"',
        "$D/r.md",
        "{roots}/$SUB/r.md",
        "{roots}/.$i",
        "/var/landing-$i.md",
    ],
)
def test_body_files_in_unknown_folders_are_denied(
    tmp_path: Path, profiles_list: Path, roots: Path, path: str
) -> None:
    """A body file whose folder the gate can't tell or check is denied."""
    path = path.format(roots=roots)
    for option in (f"-F body=@{path}", f"--input {path}"):
        command = f"gh api -X PATCH repos/you/r/issues/1 {option}"
        result = run(command, tmp_path, profiles_list)
        assert result is not None, command
        assert result[0] == "deny", (command, result)


@pytest.mark.parametrize("path", ["{roots}/$i.md", "{roots}/r-${{a[1]}}.md", "r$i.md"])
def test_unexpanded_file_names_in_allowed_folders_pass(
    tmp_path: Path, profiles_list: Path, roots: Path, path: str
) -> None:
    """A loop's file name in a folder the gate can check passes (``$D/$i.md``)."""
    path = path.format(roots=roots)
    command = f"gh api repos/you/r/issues/1/comments -F body=@{path}"
    assert run(command, roots, profiles_list) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "gh api repos/you/r/issues/1/comments -F body=@-",
        "gh api repos/you/r/issues/1/comments -f body=@not-a-file",
        "gh api -X PATCH repos/you/r/issues/1 --input -",
    ],
)
def test_stdin_and_raw_fields_pass(
    tmp_path: Path, profiles_list: Path, roots: Path, command: str
) -> None:
    """Stdin bodies and raw fields (``-f``, never read as files) pass."""
    assert run(command, tmp_path, profiles_list) is None, command


def test_default_roots(
    tmp_path: Path, profiles_list: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the variable, only Claude Code's temporary folder is a root, not $TMPDIR."""
    monkeypatch.delenv(pg.FILE_ROOTS_ENV, raising=False)
    tmp = tmp_path / "tmp"
    claude = tmp_path / "claude-tmp"
    for folder in (tmp, claude):
        folder.mkdir()
        (folder / "b.md").write_text("A body of some length.")
    monkeypatch.setenv("TMPDIR", str(tmp))
    monkeypatch.setattr(pg, "CLAUDE_TMP", claude)
    command = "gh api repos/you/r/issues/1/comments -F body=@{}/b.md"
    assert run(command.format(claude), tmp_path, profiles_list) is None
    result = run(command.format(tmp), tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"


def test_file_roots_expand_the_home_folder(
    tmp_path: Path, profiles_list: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Roots in the variable may start with ``~/`` and are colon-separated."""
    home = tmp_path / "home"
    (home / "clones").mkdir(parents=True)
    (home / "clones" / "b.md").write_text("A body of some length.")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(pg.FILE_ROOTS_ENV, "::/nowhere:~/clones")
    command = f"gh api repos/you/r/issues/1/comments -F body=@{home}/clones/b.md"
    assert run(command, tmp_path, profiles_list) is None


@pytest.mark.parametrize(
    "args",
    [
        "user/$(cat n)",
        "-X POST orgs/o/$(cat n)",
        "-X PUT orgs/$O/hooks/$(cat n)",
        "-X PATCH $URL",
    ],
)
def test_cut_admin_endpoints_ask(tmp_path: Path, profiles_list: Path, args: str) -> None:
    """A substitution that cuts an organisation or user endpoint may hide a denied write."""
    result = run(f"gh api {args}", tmp_path, profiles_list)
    assert result is not None, args
    assert result[0] == "ask", (args, result)


@pytest.mark.parametrize(
    "args",
    [
        "users/$(cat n)",
        "-X POST orgs/o/$X/issues/1/comments -f body=x",
        "-X POST $R/$1/replies -f body=x",
    ],
)
def test_harmless_unexpanded_endpoints_pass(tmp_path: Path, profiles_list: Path, args: str) -> None:
    """Unexpanded endpoints that can't be a denied route pass."""
    assert run(f"gh api {args}", tmp_path, profiles_list) is None, args


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("mutation { a(input: {}) @include(if: true) { x } b @skip(if: false) }", ["a", "b"]),
        ("query Q($a: Int = 1) @x { a } mutation { m(i: [1, 2]) }", ["m"]),
        ("fragment F on Q { a } subscription { s }", []),
        ("mutation { a @x { y } }", ["a"]),
        ('mutation { m(s: """block "quoted" text""") { x } }', ["m"]),
        ("mutation(\\$id: ID!) { m(input: {threadId: \\$id}) { x } }", ["m"]),
        ("mutation(PRRT_kw-x: ID!) { m(input: {threadId: PRRT_kw-x}) { x } }", ["m"]),
    ],
)
def test_mutation_fields(text: str, names: list[str]) -> None:
    """The top-level fields of every mutation are read, aliases, directives and all."""
    assert pga.mutation_fields(text) == names


@pytest.mark.parametrize(
    "text",
    [
        "mutation { a(input: {) }",
        "mutation { a(input: {}",
        "mutation M",
        "foo { a }",
        "mutation { a } }",
        "mutation { a - b }",
    ],
)
def test_unreadable_documents(text: str) -> None:
    """Documents the gate can't read raise, so that the call asks."""
    with pytest.raises(ValueError, match=r"\w"):
        pga.mutation_fields(text)


def test_graphql_mutations_of_batches_and_broken_queries() -> None:
    """JSON batches are read item by item; broken queries without mutations don't count."""
    batch = json.dumps([1, {"query": "mutation { deleteIssue }"}])
    assert pga.graphql_mutations(batch) == (["deleteIssue"], "")
    assert pga.graphql_mutations("{ a ") == ([], "")
    assert pga.graphql_mutations('"x"') == ([], "")
    names, doubt = pga.graphql_mutations("mutation { ...F }")
    assert names == []
    assert "cannot read the GraphQL mutation" in doubt


def test_relative_body_file_without_a_working_directory() -> None:
    """A relative body file asks where the working directory is unknown."""
    args = ["repos/you/r/issues/1/comments", "-F", "body=@b.md"]
    actions = pg.api_actions(pg.gh_api, args, pg.Context(cwd=None), pg.GH_API_VALUE_OPTIONS)
    assert [type(a) for a in actions] == [pg.Asked]
    assert isinstance(actions[0], pg.Asked)
    assert "is relative" in actions[0].reason


def test_relative_roots_are_ignored(
    tmp_path: Path, profiles_list: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative entry in the roots variable allows nothing."""
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.setattr(pg, "CLAUDE_TMP", tmp_path / "claude-tmp")
    monkeypatch.setenv(pg.FILE_ROOTS_ENV, "work")
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "b.md").write_text("A body of some length.")
    command = "gh api repos/you/r/issues/1/comments -F body=@work/b.md"
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "deny"
    assert "gh api sends only files in" in result[1]


def test_glob_in_a_body_file_asks(tmp_path: Path, profiles_list: Path, roots: Path) -> None:
    """A body file the shell may expand asks."""
    command = f"gh api repos/you/r/issues/1/comments -F body=@{roots}/*.md"
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"
    assert "may expand" in result[1]


def test_resolving_threads_in_a_loop_passes(tmp_path: Path, profiles_list: Path) -> None:
    """A loop's value in place of a GraphQL variable doesn't make the mutation unreadable."""
    query = "mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { id } } }"
    command = f"for id in PRRT_kw-a PRRT_kw-b; do gh api graphql -f query='{query}' -f id=$id; done"
    assert run(command, tmp_path, profiles_list) is None


@pytest.mark.parametrize(
    "args",
    [
        "-X DELETE repos/you/r/issues/comments/$(cat id)",
        "-X DELETE user/packages/container/img/versions/$(cat id)",
        "-X DELETE repos/you/r/labels/bug --jq .x $(true)",
        "--method DELETE repos/you/r/issues/comments/1 --jq .x `true`",
    ],
)
def test_deletes_beside_substitutions_are_denied(
    tmp_path: Path, profiles_list: Path, args: str
) -> None:
    """A DELETE given literally is denied, whatever a substitution on the line hides."""
    result = run(f"gh api {args}", tmp_path, profiles_list)
    assert result is not None, args
    assert result[0] == "deny", (args, result)


@pytest.mark.parametrize(
    "fields",
    [
        "-f i[pullRequestId]=x -f i[baseRefName]=main",
        "-F i=@{roots}/i.json",
    ],
)
def test_base_changes_through_graphql_variables_ask(
    tmp_path: Path, profiles_list: Path, roots: Path, fields: str
) -> None:
    """A PR edit with its input in variables may change the base: it asks."""
    (roots / "i.json").write_text('{"pullRequestId": "x", "baseRefName": "main"}')
    query = "mutation($i: UpdatePullRequestInput!) { updatePullRequest(input: $i) { x } }"
    command = f"gh api graphql -f query='{query}' {fields.format(roots=roots)}"
    result = run(command, tmp_path, profiles_list)
    assert result is not None
    assert result[0] == "ask"
    assert "base" in result[1]


def test_values_put_in_single_quotes_dont_hide_a_mutation(
    tmp_path: Path, profiles_list: Path
) -> None:
    """In single quotes gh sends $c as it is: a value that closes a string hides nothing."""
    value = '"}) {clientMutationId} } query { viewer { login } } #'
    for name, verdict in (("mergePullRequest", "deny"), ("updateRef", "ask")):
        query = (
            'mutation { addComment(input:{subjectId:"I_1", body:"$c"}) {clientMutationId} '
            f'{name}(input:{{pullRequestId:"PR_1"}}) {{clientMutationId}} }}'
        )
        command = f"c='{value}'; gh api graphql -f query='{query}'"
        result = run(command, tmp_path, profiles_list)
        assert result is not None, name
        assert result[0] == verdict, (name, result)
        # In double quotes, the shell puts the value in: the parser finds no
        # merge, the name in the text still asks
        quoted = query.replace('"', '\\"')
        result = run(f"c='{value}'; gh api graphql -f query=\"{quoted}\"", tmp_path, profiles_list)
        assert result is not None, name
        assert result[0] == "ask", (name, result)


def test_base_named_only_in_text_passes(tmp_path: Path, profiles_list: Path) -> None:
    """A PR edit whose title or body names baseRefName changes no base."""
    query = (
        'mutation { updatePullRequest(input:{pullRequestId:"P", title:"fix baseRefName"}) '
        "{ clientMutationId } }"
    )
    assert (
        run(f"gh api graphql -f query='{query}' -f note=baseRefName", tmp_path, profiles_list)
        is None
    )
    query = "mutation($i: UpdatePullRequestInput!) { updatePullRequest(, input: $i) { x } }"
    result = run(f"gh api graphql -f query='{query}' -F i=@x.json", tmp_path, profiles_list)
    assert result is not None
