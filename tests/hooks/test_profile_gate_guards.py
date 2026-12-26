"""Tests of the profile gate's guards against slips that cost others their work (#170).

Three deny checks that run on every Bash command, before the profile checks:
deletes of the shared temporary folder as a whole, cluster tools in subagent
sessions without a kubeconfig of their own, and gh writes with a missing,
empty or blank body file. Each denied form is pinned next to the forms that
must pass, so that the checks add no friction to commands agents write
every day.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import profile_gate as pg
import profile_gate_guards as pgg

Result = tuple[str, str] | None

PROFILES = "version: 1\nunknown: ask\nrepositories:\n  - match: you/*\n    profile: owner-sole\n"
BODY = "A body of more than twenty bytes.\n"


@pytest.fixture
def config(tmp_path: Path) -> Path:
    """Write a profiles file.

    Args:
        tmp_path: The test's directory.

    Returns:
        The file's path.
    """
    path = tmp_path / "profiles.yaml"
    path.write_text(PROFILES, encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def hook_tmpdir(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the hook without a ``$TMPDIR`` of its own, as outside the sandbox.

    Args:
        monkeypatch: Pytest's monkeypatch.
    """
    monkeypatch.delenv("TMPDIR", raising=False)


def run(command: str, cwd: Path, config: Path, agent: str | None = None) -> Result:
    """Run the hook on a command.

    Args:
        command: The Bash command.
        cwd: The working directory.
        config: The profiles file.
        agent: The subagent's ID, or None for the main session.

    Returns:
        The verdict and the reason, or None for no objection.
    """
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(cwd),
        "session_id": "s1",
    }
    if agent is not None:
        payload["agent_id"] = agent
    out = pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(config)})
    if not out:
        return None
    spec = json.loads(out)["hookSpecificOutput"]
    return spec["permissionDecision"], spec["permissionDecisionReason"]


# 1. Deletes of the shared temporary folder


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf $TMPDIR/tmp*",
        'rm -rf "$TMPDIR"/*',
        "rm -rf $TMPDIR",
        'rm -rf "${TMPDIR}/"',
        "rm -rf ${TMPDIR:-/tmp}/*",
        "rm -rf -- $TMPDIR/tmp*",
        "rm -fr $TMP/*",
        "rm -rf /tmp/claude-1000/*",
        "rm -rf /tmp/claude-1000",
        "rm -rf /tmp/claude-*",
        "rm -rf /tmp/*",
        "rm -rf $TMPDIR/{a,}",
        "rm -f $TMPDIR/task-17-*.md",
        "rm -rf $TMPDIR/..",
        "rm -rf $TMPDIR/foo/..",
        "rm -rf /tmp/claude-1000/x/../..",
        "rm -rf /tmp/claude-1000/a/../../claude-1000",
        "cd /tmp && rm -rf ./claude-1000",
        "cd /tmp/claude-1000/adv-x && rm -rf ../*",
        "(cd /repo); cd $TMPDIR && rm -rf tmp*",
        "sudo rm -rf /tmp/*",
        "cd /repo && rm -rf $TMPDIR/tmp*",
        "find $TMPDIR -maxdepth 1 -name 'tmp*' -delete",
        "find -L $TMPDIR/ -name 'tmp*' -delete",
        "find -O3 /tmp -name x -delete",
        "find $TMPDIR -maxdepth 1 -name 'tmp*' -exec rm -rf {} +",
        "find $TMPDIR -name 'tmp*' -execdir /bin/rm -rf {} \\;",
        "find $TMPDIR -maxdepth 1 -name 'tmp*' | xargs rm -rf",
        "find $TMPDIR -maxdepth 1 -name 'tmp*' -print0 |\n  xargs -0 rm -rf",
        "ls -d $TMPDIR/tmp* | xargs -I{} rm -rf {}",
        "cd $TMPDIR && rm -rf tmp*",
        "cd $TMPDIR; rm -rf ./*",
        "pushd /tmp && rm -rf *",
    ],
)
def test_shared_temp_deletes_are_denied(command: str, tmp_path: Path, config: Path) -> None:
    """A delete of the folder itself or of a glob directly in it is denied, with the fix."""
    result = run(command, tmp_path, config)
    assert result is not None
    assert result[0] == "deny"
    assert "delete only the directory you created, by its full name" in result[1]
    assert 'mktemp -d "$TMPDIR/<task>-XXXX"' in result[1]


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf $TMPDIR/review-97-x1y2",
        'rm -rf "$TMPDIR/review-97-x1y2"',
        "rm -rf $TMPDIR/review-97-x1y2/*",
        'rm -rf "$TMPDIR/$name"',
        'rm -rf "$D"',
        "rm -f /tmp/claude-1000/body-170.md",
        "rm -rf /tmp/claude-1000/review-170-ab12",
        "rm -rf /tmp/foo",
        "rm -rf $TMPDIR_OLD/*",
        "rm -rf /tmpx/*",
        "rm -rf build/*",
        "rm -f -- -odd-name",
        "rm -rf *.egg-info",
        "rm -f /tmp/claude-1000/{imp,sec}.json",
        "rm -rf $TMPDIR/x/{a,}",
        "find $TMPDIR/review-97-x1y2 -name '*.pyc' -delete",
        "find $TMPDIR -maxdepth 1 -name 'tmp*'",
        "find $TMPDIR -name 'tmp*' -exec ls {} +",
        "find . ( -name x ) -delete",
        "find $TMPDIR/x -name y | xargs rm",
        "ls $TMPDIR/*; rm -rf $TMPDIR/x",
        "ls $TMPDIR/* | wc -l; echo done | xargs rm -f",
        "cd $TMPDIR/review-1 && rm -rf *",
        "cd $TMPDIR && cd review-1 && rm -rf *",
        "cd && rm -rf tmp*",
        "echo rm -rf $TMPDIR/*",
        "# rm -rf $TMPDIR/*",
        "rm -rf 'unbalanced",
        "cd ~nosuchuser-170 && rm -f a.txt",
        "(cd $TMPDIR && ls); rm -f *.pyc",
        "pushd $TMPDIR; popd; rm -f *.pyc",
        "rm -rf $TMPDIR/x/../y",
    ],
)
def test_named_temp_deletes_pass(command: str, tmp_path: Path, config: Path) -> None:
    """A named folder below the temporary folder, and anything elsewhere, passes."""
    assert run(command, tmp_path, config) is None


def test_relative_glob_in_temp_root_cwd(tmp_path: Path, config: Path) -> None:
    """A relative glob counts where the hook's working directory is the temporary folder."""
    root = Path("/tmp")  # noqa: S108 (never written)
    assert run("rm -rf tmp*", root, config) is not None
    assert run("rm -rf tmp.abc123", root, config) is None
    assert run("rm -rf tmp*", tmp_path, config) is None


def test_hook_tmpdir_counts(tmp_path: Path, config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hook's own ``$TMPDIR`` (e.g. macOS's ``/var/folders/...``) counts as a root."""
    monkeypatch.setenv("TMPDIR", str(tmp_path / "T") + "/")
    assert run(f"rm -rf {tmp_path}/T/*", tmp_path, config) is not None
    assert run(f"rm -rf {tmp_path}/T/review-1", tmp_path, config) is None
    monkeypatch.setenv("TMPDIR", "relative")
    assert run("rm -rf relative/*", tmp_path, config) is None


def test_temp_root_helpers() -> None:
    """The helpers read the folder in its spellings and only as a whole word part."""
    assert pgg.is_temp_root(None) is False
    assert pgg.is_temp_root(Path("/tmp")) is True  # noqa: S108 (never written)
    assert pgg.is_temp_root_word("${TMPDIR}/./") is True
    assert pgg.is_temp_root_word("$TMPDIR/x") is False
    assert pgg.shared_target("~/x/*", in_root=True) is False
    assert pgg.rm_targets(["-rf", "--", "-x", "y"]) == ["-x", "y"]
    assert pgg.find_deletion_roots(["-H", "a", "b", "!", "-name", "x", "-delete"]) == ["a", "b"]
    assert pgg.find_deletion_roots(["a", "-exec"]) == []


# 2. Cluster tools in subagent sessions


@pytest.mark.parametrize(
    "command",
    [
        "kubectl get pods",
        "helm upgrade --install x chart",
        "oc whoami --show-server",
        "k3d cluster create test",
        "/usr/local/bin/kubectl get ns",
        "KUBECONFIG= kubectl get pods",
        "kubectl --kubeconfig= get pods",
        "kubectl get pods --kubeconfig",
        "export KUBECONFIG=/c/.kubeconfig; unset KUBECONFIG; kubectl get pods",
        "export KUBECONFIG=/c/.kubeconfig; env -i PATH=/usr/bin kubectl get pods",
        "kubectl --kube-config /c/.kubeconfig get pods",
        "helm template t chart --validate",
        "kubectl version",
        "kubectl version --client=false",
        "oc version",
        "kubectl create --dry-run=client -f x.yaml",
        "kubectl -n x get pods",
        "cd /c && kubectl create --dry-run=client -f x.yaml -o yaml",
        "timeout 30 kubectl get pods",
        "kubectl -n $NS get pods",
        "command kubectl get pods",
    ],
)
def test_agent_cluster_tools_without_kubeconfig_are_denied(
    command: str, tmp_path: Path, config: Path
) -> None:
    """In a subagent session, a cluster tool needs a kubeconfig of its own; the reason names it."""
    result = run(command, tmp_path, config, agent="a1")
    assert result is not None
    assert result[0] == "deny"
    assert "KUBECONFIG=<clone>/.kubeconfig" in result[1]


@pytest.mark.parametrize(
    "command",
    [
        "KUBECONFIG=/c/.kubeconfig kubectl get pods",
        "KUBECONFIG=$PWD/.kubeconfig kubectl get pods",
        "env KUBECONFIG=/c/.kubeconfig kubectl get pods",
        "env -u FOO KUBECONFIG=/c/.kubeconfig helm list",
        "kubectl --kubeconfig /c/.kubeconfig get pods",
        "kubectl --kubeconfig=/c/.kubeconfig get pods",
        "helm --kube-config /c/.kubeconfig list",
        "helm --kube-config=/c/.kubeconfig list",
        "export KUBECONFIG=/c/.kubeconfig && kubectl apply -f x.yaml",
        "export KUBECONFIG=/c/.kubeconfig\nk3d cluster create t && kubectl get nodes",
        "make deploy",
        "echo kubectl get pods",
        "helm template tesk charts/tesk --namespace tesk",
        "helm lint charts/tesk --strict",
        "helm dependency build deployment",
        "helm version --short",
        "helm",
        "kubectl version --client",
        "oc version --client=true",
        "kubectl get pods --help",
        "k3d version",
        "helm -n tesk template t ./chart",
        "helm --namespace x lint ./chart",
        "kubectl -n x version --client",
        ". ./.agent-env.sh && kubectl get pods",
        "command -v kubectl helm yq",
        "if command -V helm yq; then echo y; fi",
        "X=1",
        'K="--kubeconfig /c/.kubeconfig -n x"; oc $K get pods',
        "for c in a b; do kubectl ${c} get pods; done",
        "kubectx",
    ],
)
def test_agent_cluster_tools_with_kubeconfig_pass(
    command: str, tmp_path: Path, config: Path
) -> None:
    """A prefix, ``env``, an export earlier in the line or the option passes; so do make targets."""
    assert run(command, tmp_path, config, agent="a1") is None


@pytest.mark.parametrize("agent", [None, ""])
def test_main_session_cluster_tools_pass(agent: str | None, tmp_path: Path, config: Path) -> None:
    """Main sessions (no or an empty ``agent_id``) are unchanged."""
    assert run("kubectl get pods", tmp_path, config, agent=agent) is None


# 3. gh writes with a failed body file


@pytest.fixture
def bodies(tmp_path: Path) -> Path:
    """Write body files: a normal, an empty and a tiny one, and a folder.

    Args:
        tmp_path: The test's directory.

    Returns:
        Their folder.
    """
    folder = tmp_path / "bodies"
    folder.mkdir()
    (folder / "ok.md").write_text(BODY, encoding="utf-8")
    (folder / "empty.md").write_text("", encoding="utf-8")
    (folder / "tiny.md").write_text("@dependabot rebase\n", encoding="utf-8")
    (folder / "blank.md").write_text(" \n\n", encoding="utf-8")
    (folder / "big.md").write_text(" " * (pgg.MAX_BLANK_CHECK + 1), encoding="utf-8")
    (folder / "dir.md").mkdir()
    return folder


@pytest.mark.parametrize(
    ("command", "problem"),
    [
        ("gh issue edit 43 --repo you/x --body-file {d}/empty.md", "empty"),
        ("gh issue edit 43 --repo you/x --body-file={d}/empty.md", "empty"),
        ("gh issue create --repo you/x --title t -F {d}/blank.md", "only whitespace"),
        ("gh pr create --draft --repo you/x --title t --body-file {d}/missing.md", "missing"),
        ("gh pr edit 5 --repo you/x -F{d}/empty.md", "empty"),
        ("gh pr comment 5 --repo you/x --body-file {d}/dir.md", "not a regular file"),
        ("gh issue comment 5 --repo you/x -F empty.md", "empty"),
        ("gh -R you/x issue comment 5 -F {d}/empty.md", "empty"),
        ("gh api repos/you/x/issues/5/comments -F body=@{d}/empty.md", "empty"),
        ("gh api repos/you/x/issues/5 -X PATCH --field body=@{d}/blank.md", "only whitespace"),
        ("cd {d} && gh issue comment 5 --repo you/x -F blank.md", "only whitespace"),
        ("gh pr edit 1 --repo you/x --body-file body.md && rm -f pr-body.md", "missing"),
        ("gh pr edit 1 --repo you/x --body-file {d}/empty.md; diff <(echo a) <(echo b)", "empty"),
    ],
)
def test_failed_body_files_are_denied(
    command: str, problem: str, bodies: Path, config: Path
) -> None:
    """A missing, empty or blank body file is denied; the reason says where to look."""
    result = run(command.format(d=bodies), bodies, config)
    assert result is not None
    assert result[0] == "deny"
    assert f"the file is {problem}" in result[1]
    assert "a gh read inside the sandbox has no login" in result[1]


@pytest.mark.parametrize(
    "command",
    [
        "gh issue edit 43 --repo you/x --body-file {d}/ok.md",
        "gh pr create --draft --repo you/x --title t --body-file {d}/ok.md",
        "gh issue comment 5 --repo you/x --body hi",
        "gh pr comment 5 --repo you/x --body-file {d}/tiny.md",
        "gh api repos/you/x/pulls/5/comments/7/replies -F body=@{d}/tiny.md",
        "gh issue comment 5 --repo you/x --body-file {d}/big.md",
        "gh issue comment 5 --repo you/x -b ''",
        "gh issue comment 5 --repo you/x -F -",
        'gh issue comment 5 --repo you/x -F "$F"',
        "gh issue comment 5 --repo you/x -F {d}/*.md",
        "gh issue view 5 --repo you/x --comments",
        "gh pr review 5 --repo you/x -F {d}/empty.md",
        "gh api repos/you/x/issues/5/comments -F body=@{d}/ok.md",
        "gh api repos/you/x/issues/5/comments -f body=@{d}/empty.md",
        "gh api graphql -F query=@{d}/empty.md",
        "printf '%s' x > {d}/new.md && gh issue comment 5 --repo you/x -F {d}/new.md",
        "printf x > {d}/new.md && gh issue comment 5 --repo you/x --body-file={d}/new.md",
        "printf x > ./new.md && gh pr comment 1 --repo you/x -F new.md",
        "python3 render.py --out=new.md && gh pr comment 1 --repo you/x -F new.md",
        "printf x > {d}/new.md && gh api repos/you/x/issues/5/comments -F body=@{d}/new.md",
        "gh pr comment 5 --repo you/x --body-file <(printf 'Fixed in %s.' abc)",
        "(cd /home && ls) && gh pr comment 5 --repo you/x --body-file ok.md",
        "gh issue view 5 --repo you/x --json body -q .body > {d}/empty.md; "
        "gh issue edit 5 --repo you/x --body-file {d}/empty.md",
    ],
)
def test_good_or_unreadable_body_files_pass(command: str, bodies: Path, config: Path) -> None:
    """A normal file, inline text, stdin, a path the gate can't expand or a file the line writes."""
    assert run(command.format(d=bodies), bodies, config) is None


def test_relative_body_file_without_cwd(bodies: Path) -> None:
    """A relative body file passes where the directory can't be told."""
    assert pgg.body_file_denial("gh issue edit", "empty.md", None, "x") is None
    assert pgg.body_file_denial("gh issue edit", "empty.md", bodies, "x") is not None
    assert pg.gh_body_files(["gh", "repo", "view"]) == ("gh repo view", [])
    # A command word the gate can't read: the profile checks ask for it
    assert pg.gh_body_files(["gh", "{issue,pr}", "comment", "-F", "e.md"]) == ("gh", [])


def test_unreadable_body_file_passes(
    bodies: Path, config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file the hook may not look at passes here; the body-file roots check still applies."""

    def refuse(self: Path) -> bool:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "is_file", refuse)
    assert pgg.body_file_denial("gh issue edit", "x.md", bodies, "x") is None


def test_command_that_is_no_string_passes(config: Path) -> None:
    """A malformed hook input (the command isn't a string) passes, as before."""
    payload = {"tool_name": "Bash", "tool_input": {"command": 5}, "cwd": "/"}
    assert pg.main(json.dumps(payload), {pg.CONFIG_ENV: str(config)}) == ""


def test_guard_failure_never_asks(
    tmp_path: Path, config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bug in the guards gives no guard decision, not an ask on a harmless command."""

    def broken(command: str, cwd: Path | None, agent: bool) -> list[str]:
        raise RuntimeError("bug")

    monkeypatch.setattr(pg, "guard_denials", broken)
    assert run("rm -rf build", tmp_path, config) is None


def test_guards_without_profiles_file_do_nothing(tmp_path: Path) -> None:
    """Without the profiles variable the hook, guards included, does nothing."""
    payload = {"tool_name": "Bash", "tool_input": {"command": "rm -rf /tmp/*"}, "cwd": "/"}
    assert pg.main(json.dumps(payload), {}) == ""


def test_guard_deny_wins_over_profile_checks(tmp_path: Path, config: Path) -> None:
    """A guard's deny comes first, also on a line with a gated action."""
    result = run("rm -rf $TMPDIR/*; git push origin HEAD", tmp_path, config)
    assert result is not None
    assert result[0] == "deny"
    assert "rm $TMPDIR/*" in result[1]
