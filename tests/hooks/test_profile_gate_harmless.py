"""Tests of the profile gate on harmless commands that must not ask (#103).

The gate stops well-meaning agents from pushing or merging to protected
branches by mistake; it is no defence against deliberate obfuscation. Every
ask blocks the session, so commands that agents run every day must pass:
pushes after commands that can't switch the branch, ``gh api`` and
``glab api`` reads and comment writes with variables, ``$(...)`` in double
quotes, ``--help`` and pushes to local repositories. The asks and denies
that stay are pinned next to them.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import git

import profile_gate as pg
import profile_gate_api as pga
import profile_gate_switch as pgs

Result = tuple[str, str] | None

PROFILES = """\
version: 1
unknown: ask
repositories:
  - match: you/*
    profile: owner-sole
  - match: upstream-org/*
    profile: contributor
"""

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


@pytest.fixture
def repo(make_repo: Callable[..., Path]) -> Path:
    """Create a clone on branch ``feature`` with one commit and a GitHub origin.

    Args:
        make_repo: The repository factory.

    Returns:
        The clone's path.
    """
    path = make_repo(origin=ORIGIN)
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    git(path, *identity, "commit", "-q", "--allow-empty", "-m", "x")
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


# 1. Pushes after commands that can't change the current branch


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git status; git push origin HEAD", id="status"),
        pytest.param("git push -u origin HEAD 2>&1 | tail -5", id="pipe-tail"),
        pytest.param("git push -q origin HEAD 2>&1 | grep -v '^remote:'", id="pipe-grep"),
        pytest.param("git push origin HEAD | cat", id="pipe-cat"),
        pytest.param("cd . && git push", id="cd"),
        pytest.param("sleep 1; git push -u origin HEAD", id="sleep"),
        pytest.param("git add -A && git commit -qm x && git push -u origin HEAD", id="commit"),
        pytest.param("git log -1 --oneline; git push origin feature", id="log-branch"),
        pytest.param("git diff HEAD~1 | grep -n x | head; git push -u origin HEAD", id="diff"),
        pytest.param("while false; do sleep 1; done; git push origin HEAD", id="wait-loop"),
        pytest.param("for b in a; do git push origin HEAD; done", id="loop-body"),
        pytest.param("git fetch -q origin && git push origin HEAD", id="fetch"),
        pytest.param("echo $(git rev-parse HEAD); git push origin HEAD", id="substitution"),
        pytest.param("git branch --show-current; git push origin HEAD", id="branch-show"),
        pytest.param("git status; git push origin HEAD:feature HEAD", id="mixed-refspecs"),
        pytest.param("git status; git push origin feature:feature feature", id="after-literal"),
        pytest.param("git commit -qF .git/msg && git push origin HEAD", id="commit-msg-in-git"),
        pytest.param("function f { git push origin HEAD; }", id="function-alone"),
        pytest.param("trap 'git push origin HEAD' EXIT", id="trap-alone"),
        pytest.param("git status & git push origin HEAD", id="background"),
        pytest.param("git reset -q HEAD~1 && git push origin HEAD", id="reset"),
        pytest.param("git pull -q && git push origin HEAD", id="pull"),
        pytest.param("git merge -q origin/main && git push origin HEAD", id="merge"),
        pytest.param("git stash list; git stash && git push origin HEAD", id="stash"),
        pytest.param("git am x.patch && git push origin HEAD", id="am"),
        pytest.param("git cherry-pick abc && git push origin HEAD", id="cherry-pick"),
        pytest.param("git config user.email t@example.com && git push", id="config-user"),
        pytest.param("git config --get remote.origin.url && git push", id="config-get"),
        pytest.param("git config --list | grep push; git push", id="config-list"),
        pytest.param("git checkout -- a.txt && git push origin HEAD", id="checkout-file"),
        pytest.param("git checkout HEAD~1 -- a b; git push origin HEAD", id="checkout-files"),
        pytest.param(
            "git push origin HEAD 2>&1 | tail -3 && git checkout -q main", id="then-checkout"
        ),
        pytest.param("git fetch origin main && git push origin HEAD", id="fetch-branch"),
        pytest.param(
            "git -C . commit -q -F msg.txt && git -C . push -u origin HEAD 2>&1 | tail -1",
            id="agent-commit-push",
        ),
    ],
)
def test_pushes_after_harmless_commands_pass(repo: Path, config: Path, command: str) -> None:
    """Commands that can't switch the branch or change push settings don't count."""
    assert run(command, repo, config) is None, command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git checkout -q -B main && git push origin HEAD", id="checkout"),
        pytest.param("git switch -C main; git push origin @", id="switch"),
        pytest.param("git branch -m main && git push origin HEAD", id="branch-move"),
        pytest.param("git branch -fM x main; git push origin HEAD", id="branch-cluster"),
        pytest.param("git branch -u origin/main && git push", id="branch-upstream"),
        pytest.param("git branch main && git push --all origin", id="branch-all"),
        pytest.param("git rebase main && git push origin HEAD", id="rebase"),
        pytest.param("git symbolic-ref HEAD refs/heads/main; git push origin HEAD", id="symref"),
        pytest.param("git update-ref refs/heads/feature HEAD; git push origin feature", id="uref"),
        pytest.param("git config push.default upstream && git push", id="config"),
        pytest.param("git config --unset branch.feature.merge; git push", id="config-unset"),
        pytest.param("git config alias.p '!git push' && git push", id="config-alias"),
        pytest.param("git -c core.x=y checkout main && git push origin HEAD", id="checkout-c"),
        pytest.param("git checkout -b x && git push origin HEAD", id="checkout-b"),
        pytest.param("git fetch origin main:feature && git push origin HEAD", id="fetch-refspec"),
        pytest.param("git worktree add ../w main && git push origin HEAD", id="worktree"),
        pytest.param("git bisect start && git push origin HEAD", id="bisect"),
        pytest.param("git co main && git push origin HEAD", id="alias"),
        pytest.param("gh pr checkout 5 && git push origin HEAD", id="gh-pr-checkout"),
        pytest.param("glab mr checkout 5 && git push origin HEAD", id="glab-mr-checkout"),
        pytest.param("bash x.sh && git push origin HEAD", id="bash-script"),
        pytest.param("sh -c 'cd .' && git push origin HEAD", id="sh-c"),
        pytest.param('eval "$CMD"; git push origin HEAD', id="eval"),
        pytest.param("python3 tool.py && git push origin HEAD", id="python"),
        pytest.param("./release.sh && git push origin HEAD", id="script"),
        pytest.param("make release && git push origin HEAD", id="make"),
        pytest.param("$RUN; git push origin HEAD", id="unknown-command"),
        pytest.param("cp x .git/config && git push origin feature", id="git-file"),
        pytest.param("echo 'ref: refs/heads/main' > .git/HEAD; git push", id="git-file-write"),
        pytest.param("git push origin HEAD & git checkout -q -B main", id="alongside"),
        pytest.param("git push origin HEAD | git checkout -q -B main", id="pipeline"),
        pytest.param(
            "for b in a b; do git push origin HEAD; git checkout -q -B main; done", id="loop"
        ),
        pytest.param(
            "function f { git push origin HEAD; }; git checkout -q -B main; f", id="function"
        ),
        pytest.param("trap 'git push origin HEAD' EXIT; git checkout -q -B main", id="trap"),
        pytest.param("X=$(git checkout -q -B main) git push origin HEAD", id="in-substitution"),
    ],
)
# config-alias and checkout-c are denied by the option checks (alias.*, -c) first
@pytest.mark.usefixtures("no_option_checks")
def test_pushes_after_branch_changers_ask(repo: Path, config: Path, command: str) -> None:
    """A command that can switch the branch or change push settings before the push counts."""
    result = run(command, repo, config)
    assert result is not None, command
    assert result[0] == "ask", command
    assert "an earlier command in the same line may change" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("{ git push origin HEAD; } | git checkout -q -B main", id="group-piped"),
        pytest.param("git push origin HEAD | { git checkout -q -B main; }", id="pipe-into-group"),
        pytest.param("( git push origin HEAD ) & git checkout -q -B main", id="subshell-job"),
        pytest.param(
            "if true; then git push origin HEAD; fi | git checkout -q -B main", id="block-piped"
        ),
    ],
)
def test_switchers_next_to_groups_ask(repo: Path, config: Path, command: str) -> None:
    """A pipe or & next to a group, subshell or block counts every command of the line."""
    result = run(command, repo, config)
    assert result is not None, command
    assert result[0] == "ask", command


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param("git checkout main", True, id="checkout"),
        pytest.param("git -c k=v checkout main", True, id="checkout-c"),
        pytest.param("git checkout -b x", True, id="checkout-b"),
        pytest.param("git checkout -- a.txt", False, id="checkout-file"),
        pytest.param("git checkout main --", True, id="checkout-empty-file-part"),
        pytest.param("git checkout HEAD -- a.txt", False, id="checkout-tree-file"),
        pytest.param("git switch main", True, id="switch"),
        pytest.param("git rebase main", True, id="rebase"),
        pytest.param("git bisect start", True, id="bisect"),
        pytest.param("git worktree add ../w", True, id="worktree"),
        pytest.param("git branch x", True, id="branch-create"),
        pytest.param("git branch --contains abc", False, id="branch-contains"),
        pytest.param("git branch --show-current", False, id="branch-show"),
        pytest.param("git remote -v", False, id="remote-v"),
        pytest.param("git remote show origin", False, id="remote-show"),
        pytest.param("git remote set-url origin x", True, id="remote-set-url"),
        pytest.param("git stash list", False, id="stash-list"),
        pytest.param("git stash", False, id="stash"),
        pytest.param("git reset --hard x", False, id="reset"),
        pytest.param("git pull", False, id="pull"),
        pytest.param("git merge x", False, id="merge"),
        pytest.param("git cherry-pick x", False, id="cherry-pick"),
        pytest.param("git am x.patch", False, id="am"),
        pytest.param("git config --get push.default", False, id="config-get"),
        pytest.param("git config --get-all remote.origin.push", False, id="config-get-all"),
        pytest.param("git config --list", False, id="config-list"),
        pytest.param("git config user.name x", False, id="config-user"),
        pytest.param("git config push.default upstream", True, id="config-push"),
        pytest.param("git config --global url.x.insteadOf y", True, id="config-url"),
        pytest.param("git config includeIf.gitdir:x.path y", True, id="config-include"),
        pytest.param("git config -e", True, id="config-edit"),
        pytest.param("git config --edit --global", True, id="config-edit-long"),
        pytest.param("git branch --contains=abc", False, id="branch-contains-joined"),
        pytest.param("git branch --sort=-committerdate", False, id="branch-sort-joined"),
        pytest.param("git config -f branch.cfg user.name x", False, id="config-file"),
        pytest.param("git config --file x.cfg push.default y", True, id="config-file-push"),
        pytest.param("git fetch origin main", False, id="fetch"),
        pytest.param("git fetch origin main:x", True, id="fetch-refspec"),
        pytest.param("git fetch --depth 1 origin main", False, id="fetch-depth"),
        pytest.param("git fetch --depth 1 origin main:x", True, id="fetch-depth-refspec"),
        pytest.param("git fetch git@github.com:o/r.git", False, id="fetch-scp-url"),
        pytest.param("git co main", True, id="alias"),
        pytest.param(".venv/bin/pytest -q", True, id="path-command"),
        pytest.param("python3.12 x.py", True, id="python"),
        pytest.param("uv run pytest", False, id="uv-run"),
        pytest.param("gh pr checkout 5", True, id="gh-pr-checkout"),
        pytest.param("gh pr view 5", False, id="gh-pr-view"),
        pytest.param("cp x .git/config", True, id="git-path"),
        pytest.param("git commit -F .git/msg", False, id="git-reads-git-path"),
    ],
)
def test_may_switch(command: str, expected: bool) -> None:
    """Which commands may switch the branch or change push settings (``may_switch``)."""
    assert pgs.may_switch(command.split()) is expected


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("echo main | xargs git push origin", id="pipe"),
        pytest.param("xargs git push origin < branches.txt", id="file"),
        pytest.param("xargs -n1 git push origin < branches.txt", id="n1"),
    ],
)
def test_xargs_input_of_a_push_asks(repo: Path, config: Path, command: str) -> None:
    """An xargs without a replace string appends its input: the push asks."""
    result = run(command, repo, config)
    assert result is not None, command
    assert result[0] == "ask", command
    assert "an argument isn't expanded" in result[1], command


def test_api_writes_of_the_current_branch_follow_the_same_rule(repo: Path, config: Path) -> None:
    """A gh api write of ``{branch}`` asks only after a command that may switch the branch."""
    api = "gh api -X PATCH repos/{owner}/{repo}/git/refs/heads/{branch} -f sha=abc"
    assert run(f"git status; {api}", repo, config) is None
    result = run(f"git checkout -q -B x; {api}", repo, config)
    assert result is not None
    assert "an earlier command in the same line may change the current branch" in result[1]


def test_protected_branches_still_deny(make_repo: Callable[..., Path], config: Path) -> None:
    """A push the gate reads as a protected branch denies, in a pipeline too."""
    path = make_repo(initial="main", origin=ORIGIN)
    result = run("git push -u origin HEAD 2>&1 | tail -5", path, config)
    assert result is not None
    assert result[0] == "deny"


# 2. $(...) and backquotes in double quotes


@pytest.mark.parametrize(
    "command",
    [
        pytest.param('echo "$(gh api x --jq \'"\\(.a)#\\(.b)"\')"', id="issue-103"),
        pytest.param(
            'for i in docs/1; do echo "$i: $(gh api repos/o/${i%/*}/issues/${i#*/} '
            '--jq \'[.[]|"\\(.repository_url|split("/")[-1])#\\(.number)"]|join(" ")\')"; '
            "done",
            id="blocker-loop",
        ),
        pytest.param('echo "`gh api x --jq \'"\\(.a)#\\(.b)"\'`"', id="backquotes"),
        pytest.param(
            "python3 -c \"s='run \\`git push\\` or \\`gh api *merge*\\` \\$(x)'\"",
            id="escaped-backquotes",
        ),
        pytest.param('echo "a $((1 + 2)) b" | gh api x --jq "#\\(.a)"', id="arithmetic"),
    ],
)
def test_substitutions_in_double_quotes_are_read(
    tmp_path: Path, config: Path, command: str
) -> None:
    """Quotes inside ``$(...)`` or backquotes in double quotes nest, as in the shell."""
    assert run(command, tmp_path, config) is None, command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            'echo "$(gh api -X PUT repos/upstream-org/tool/pulls/1/merge --jq \'"#\\(.a)"\')"',
            id="merge",
        ),
        pytest.param("echo \"$(git push origin HEAD:'main') # \\(x)#\"", id="push"),
        pytest.param("echo \"`git push origin HEAD:'main'`\"", id="push-backquotes"),
        pytest.param(
            "echo \"$(echo 'a\"b')\" && $'\\x67it' push origin HEAD:main", id="ansi-c-after"
        ),
    ],
)
def test_gated_commands_in_double_quoted_substitutions_are_checked(
    repo: Path, config: Path, command: str
) -> None:
    """A gated command inside ``"$(...)"`` is still read."""
    assert run(command, repo, config) is not None, command


def test_decode_quotes_tracks_substitutions_in_double_quotes() -> None:
    """A double quote inside ``"$(...)"`` doesn't end the outer quotes for ``$'...'``."""
    decoded = pg.decode_quotes("echo \"$(echo 'a\"b')\" && $'\\x67it' push")
    assert decoded == "echo \"$(echo 'a\"b')\" && 'git' push"
    decoded = pg.decode_quotes("echo \"`echo 'a\"b'`\" && $'\\x67it' push")
    assert decoded == "echo \"`echo 'a\"b'`\" && 'git' push"


def test_join_continuations_tracks_substitutions_in_double_quotes() -> None:
    """A ``#`` in single quotes inside ``"$(...)"`` is text, and the line is joined."""
    command = 'echo "$(x --jq \'"\\(.a)#\\(.b)"\')" \\\ny'
    assert pg.join_continuations(command) == 'echo "$(x --jq \'"\\(.a)#\\(.b)"\')" y'
    text, masked, _ = pg.split_heredocs("echo \"$(x '#)' )\"")
    assert masked == "echo \"$(x '  ' )\""
    assert text == "echo \"$(x '#)' )\""


# 3. gh api and glab api calls with variables


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("gh api repos/$R/issues/$N/dependencies/blocked_by --jq .", id="get"),
        pytest.param('gh api "$EP"', id="get-whole-endpoint"),
        pytest.param("gh api $FLAGS repos/upstream-org/tool/pulls/1/merge", id="get-flags"),
        pytest.param("gh api repos/$REPO/issues", id="get-repo"),
        pytest.param("gh api -X GET repos/$R/pulls/$N/merge", id="explicit-get"),
        pytest.param(
            "gh api repos/upstream-org/tool/pulls/9/comments/$ID/replies -F body=@reply.md",
            id="reply",
        ),
        pytest.param(
            "gh api -X POST repos/$O/$R/pulls/$N/comments/$ID/replies -f body=x", id="reply-vars"
        ),
        pytest.param("gh api -X POST repos/$R/issues/$N/comments -F body=@c.md", id="comment"),
        pytest.param("gh api -X PATCH repos/$R/issues/$N -f state=closed", id="close-issue"),
        pytest.param(
            "gh api -X POST repos/$R/issues/$N/dependencies/blocked_by -F issue_id=$ID",
            id="blocked-by",
        ),
        pytest.param("gh api $R/$1/replies -F body=$2 --jq .id", id="reply-leading-variable"),
        pytest.param("glab api --hostname $h projects/$p/pipelines/29130", id="glab-get"),
        pytest.param("glab api -X POST projects/$p/issues/$n/notes -f body=x", id="glab-note"),
    ],
)
def test_api_calls_that_cant_reach_a_gated_route_pass(
    tmp_path: Path, config: Path, command: str
) -> None:
    """Reads, and writes whose endpoint can't be a gated route, pass with variables."""
    for name in ("reply.md", "c.md"):
        # Real body files: the guards deny missing or empty ones (#170)
        (tmp_path / name).write_text("A body of some length.\n", encoding="utf-8")
    assert run(command, tmp_path, config) is None, command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("gh api -X PUT repos/$R/pulls/$N/merge", id="merge"),
        pytest.param("gh api -X PUT repos/$O/$R/pulls/$N/merge", id="merge-owner-repo"),
        pytest.param("gh api -X PATCH repos/$R/git/refs/heads/$B -f sha=x", id="ref"),
        pytest.param("gh api repos/o/$R/git/refs -f ref=refs/heads/main -f sha=x", id="ref-post"),
        pytest.param("gh api -X PUT repos/o/r/contents/$P -f branch=x", id="contents"),
        pytest.param('gh api -X "$M" repos/o/r/pulls/1/merge', id="method"),
        pytest.param('gh api -X PUT "$U"', id="whole-endpoint"),
        pytest.param('gh api -X PUT "$R/pulls/$N/merge"', id="leading-variable"),
        pytest.param("gh api -X PUT $R/contents/x -f b=x", id="leading-variable-contents"),
        pytest.param("gh api --hostname $H -X PUT repos/o/r/pulls/1/merge", id="hostname"),
        pytest.param("gh api -X PATCH repos/$R/pulls/$N -f base=main", id="base"),
        pytest.param("glab api -X PUT projects/$P/merge_requests/$N/merge", id="glab-merge"),
        pytest.param('glab api -X "$M" projects/team%2Fapp/merge_requests/1/merge', id="glab-m"),
    ],
)
def test_api_writes_that_may_reach_a_gated_route_ask(
    tmp_path: Path, config: Path, command: str
) -> None:
    """A write whose endpoint may be a gated route, with variables in it, asks."""
    result = run(command, tmp_path, config)
    assert result is not None, command
    assert result[0] == "ask", command
    assert "isn't expanded" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            "gh api repos/upstream-org/tool/pulls/$(gh pr view --json number -q .number)/merge"
            " -X PUT",
            id="merge",
        ),
        pytest.param(
            "gh api repos/you/tool/git/refs/heads/$(git branch --show-current) -X PATCH"
            " -f sha=x -F force=true",
            id="ref",
        ),
        pytest.param("gh api repos/upstream-org/tool/pulls/`cat n`/merge -X PUT", id="backquotes"),
        pytest.param("gh api repos/upstream-org/tool/pulls/$(cat n)", id="method-after-cut"),
        pytest.param(
            "glab api projects/team%2Fapp/merge_requests/$(cat n)/merge -X PUT", id="glab"
        ),
        pytest.param(
            "glab api projects/team%2Fapp/merge_requests/`cat n`/merge -X PUT",
            id="glab-backquotes",
        ),
    ],
)
def test_api_endpoints_cut_at_a_substitution_ask(
    tmp_path: Path, config: Path, command: str
) -> None:
    """An unquoted substitution cuts the words: the endpoint and method are unknown."""
    result = run(command, tmp_path, config)
    assert result is not None, command
    assert result[0] == "ask", command
    assert "isn't expanded" in result[1], command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("gh api repos/o/r/issues/$(cat n)/comments -f body=x", id="comment"),
        pytest.param("gh api repos/o/r/issues/`cat n` --jq .title", id="issue-backquotes"),
        pytest.param("gh api users/$(cat n)", id="outside-repos"),
    ],
)
def test_api_endpoints_cut_where_no_route_starts_pass(
    tmp_path: Path, config: Path, command: str
) -> None:
    """A cut endpoint whose known part can't start a gated route passes."""
    assert run(command, tmp_path, config) is None, command


U = pga.UNEXPANDED


@pytest.mark.parametrize(
    ("endpoint", "methods", "expected"),
    [
        pytest.param(f"repos/o/r/pulls/{U}/merge", frozenset({"PUT"}), True, id="merge"),
        pytest.param(f"repos/o/r/pulls/{U}/merge", frozenset({"OPTIONS"}), False, id="no-rule"),
        pytest.param(f"user/{U}", frozenset({"PUT"}), False, id="outside-repos"),
        pytest.param("repos/o/r/" + "/".join([U] * 5), None, True, id="many-parts"),
        pytest.param(f"repos/{U}/issues/{U}/comments", frozenset({"POST"}), False, id="comment"),
    ],
)
def test_may_be_route(endpoint: str, methods: frozenset[str] | None, expected: bool) -> None:
    """Unexpanded parts are tried as any one path part of a gated route."""
    assert pga.may_be_route(endpoint, methods, pg.API_RULES) is expected


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        pytest.param("repos/$(echo o/r)/pulls", f"repos/{U}/pulls", id="substitution"),
        pytest.param("a/${X}/`b`/$1/$@", f"a/{U}/{U}/{U}/{U}", id="parameters"),
        pytest.param("a/$(echo b", f"a/{U}", id="unbalanced"),
    ],
)
def test_mark_unexpanded(word: str, expected: str) -> None:
    """Each expansion becomes one ``UNEXPANDED`` mark."""
    assert pga.mark_unexpanded(word) == expected


# 4. --help


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("glab -R team/app mr merge --help 2>&1 | head -5", id="glab-merge"),
        pytest.param("glab mr create --help", id="glab-create"),
        pytest.param("glab api --help", id="glab-api"),
        pytest.param("gh pr merge --help", id="gh-merge"),
        pytest.param("gh api -h", id="gh-api"),
        pytest.param("git push --help", id="git-push"),
        pytest.param("git push -h", id="git-push-short"),
    ],
)
def test_help_needs_no_target(tmp_path: Path, config: Path, command: str) -> None:
    """A ``--help`` call prints help: no repository is looked up."""
    assert run(command, tmp_path, config) is None, command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("gh pr merge 1 --repo upstream-org/tool --body -h", id="body"),
        pytest.param("gh pr merge 1 --repo upstream-org/tool -- --help", id="after-dashes"),
        pytest.param("git push origin HEAD:main -o --help", id="push-option"),
    ],
)
def test_help_as_a_value_is_checked(repo: Path, config: Path, command: str) -> None:
    """A ``-h`` or ``--help`` that is an option's value or after ``--`` runs the command."""
    assert run(command, repo, config) is not None, command


# 5. Pushes to local repositories


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git push file:///srv/r.git HEAD:main", id="file-url"),
        pytest.param("git push file://localhost/srv/r.git HEAD:main", id="file-url-host"),
        pytest.param("git push FILE://localhost/srv/r.git main", id="file-url-upper"),
        pytest.param("git push ../r.git HEAD:main", id="relative-path"),
        pytest.param("git push /srv/r.git main", id="absolute-path"),
    ],
)
def test_pushes_to_local_repositories_pass(repo: Path, config: Path, command: str) -> None:
    """A filesystem path or ``file://`` URL can't reach a forge's protected branch."""
    assert run(command, repo, config) is None, command


def test_local_remote_names_pass(repo: Path, config: Path) -> None:
    """A remote whose URL is a ``file://`` URL is local too."""
    git(repo, "remote", "add", "backup", "file://localhost/srv/b.git")
    assert run("git push backup HEAD:main", repo, config) is None


# 6. Here-document bodies that aren't shell code


def test_heredoc_of_another_command_is_data(repo: Path, config: Path) -> None:
    """A Python body after ``. env.sh;`` on the same line is data, not shell code."""
    command = "git status; . ./env.sh; python3 - <<'EOF'\nprint({1,2}, 'merge')\nEOF"
    assert run(command, repo, config) is None


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("cat <<'EOF' | bash\ngit push origin HEAD:main\nEOF", id="pipe-to-shell"),
        pytest.param(". /dev/stdin <<'EOF'\ngit push origin HEAD:main\nEOF", id="dot"),
        pytest.param("true; bash 2>&1 <<'EOF'\ngit push origin HEAD:main\nEOF", id="shell"),
        pytest.param("<<'EOF' bash\ngit push origin HEAD:main\nEOF", id="leading-redirection"),
    ],
)
def test_heredocs_read_by_a_shell_are_checked(repo: Path, config: Path, command: str) -> None:
    """A body that a shell, ``source`` or ``.`` reads is checked as commands."""
    result = run(command, repo, config)
    assert result is not None, command
    assert result[0] == "deny", command


# 7. Round-2 review: words cut by a substitution, gh's default repository


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("git push origin `echo main`", id="refspec"),
        pytest.param("git push -u origin `cat .base-branch`", id="refspec-u"),
        pytest.param("git push origin HEAD `echo main`", id="second-refspec"),
        pytest.param("git push `echo origin` main", id="remote"),
        pytest.param("git push origin `echo HEAD:main`", id="destination"),
        pytest.param("git checkout main -- && git push origin HEAD", id="checkout-empty-files"),
    ],
)
def test_pushes_with_backquoted_arguments_ask(repo: Path, config: Path, command: str) -> None:
    """A backquoted push argument isn't expanded, wherever it stands."""
    result = run(command, repo, config)
    assert result is not None, command
    assert result[0] == "ask", command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("echo `git rev-parse HEAD` && git push origin HEAD:feature", id="echo"),
        pytest.param("git push origin HEAD:feature # `x`", id="comment"),
    ],
)
def test_backquotes_elsewhere_pass(repo: Path, config: Path, command: str) -> None:
    """Backquotes outside the push's arguments don't make it ask."""
    assert run(command, repo, config) is None, command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            "gh api repos/upstream-org/tool/pulls/5/merge -f sha=$(git rev-parse HEAD) -X PUT",
            id="field",
        ),
        pytest.param(
            "gh api repos/upstream-org/tool/pulls/5/merge -f a=b -f sha=`x` --method PUT",
            id="field-backquotes",
        ),
        pytest.param(
            "glab api projects/team%2Fapp/merge_requests/5/merge -f sha=$(git rev-parse HEAD)"
            " -X PUT",
            id="glab",
        ),
    ],
)
def test_api_calls_cut_in_a_field_ask_on_gated_routes(
    tmp_path: Path, config: Path, command: str
) -> None:
    """A cut field value hides the method: a gated route asks for any method."""
    result = run(command, tmp_path, config)
    assert result is not None, command
    assert result[0] == "ask", command


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        pytest.param("gh api repos/o/r/issues/5/comments -f body=$(cat f)", None, id="comment"),
        pytest.param(
            'gh api repos/upstream-org/tool/pulls/5/merge -f sha="$(x)" -X PUT',
            "deny",
            id="quoted-field",
        ),
    ],
)
def test_api_calls_with_fields_follow_the_route(
    tmp_path: Path, config: Path, command: str, expected: str | None
) -> None:
    """A cut field on a route that isn't gated passes; a quoted one is read as usual."""
    result = run(command, tmp_path, config)
    assert (result and result[0]) == expected, command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            "gh pr merge $(gh pr list --repo upstream-org/tool --json number -q '.[0].number')"
            " --repo upstream-org/tool --squash",
            id="substitution",
        ),
        pytest.param("gh pr merge `cat n` --repo upstream-org/tool --squash", id="backquotes"),
        pytest.param(
            "gh repo set-default upstream-org/tool && gh pr merge 5 --squash", id="set-default"
        ),
        pytest.param(
            "git config remote.origin.gh-resolved base && gh pr merge 5 --squash", id="gh-resolved"
        ),
    ],
)
def test_gh_merges_with_hidden_targets_ask(repo: Path, config: Path, command: str) -> None:
    """A cut word may hide --repo; a default set earlier in the line isn't read yet."""
    result = run(command, repo, config)
    assert result is not None, command
    assert result[0] == "ask", command


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("gh pr merge 5 --squash", id="plain"),
        pytest.param('gh pr merge "$(cat n)" --repo you/tool --squash', id="quoted"),
        pytest.param("gh repo set-default --view && gh pr merge 5 --squash", id="view-default"),
        pytest.param(
            "gh pr merge 5 --repo you/tool --squash --match-head-commit $(git rev-parse HEAD)",
            id="repo-before-cut",
        ),
    ],
)
def test_gh_merges_with_known_targets_pass(repo: Path, config: Path, command: str) -> None:
    """Merges in an owner-sole repository whose target the gate reads pass."""
    assert run(command, repo, config) is None, command
