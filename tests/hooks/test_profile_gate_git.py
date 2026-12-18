"""Tests of the profile gate's git option checks (#159).

The overlay's settings used to carry text rules for git (``git -c *``,
``git clone *-qu*``, ``git* worktree add *``, ...), which match anywhere in a
command: a clone into ``claude-plugins-quota2`` asked because of ``-qu``. The
gate now reads git's real options. For every text rule, a command it was meant
to catch still asks or is denied (the same or stricter); the commands that the
rules caught by accident pass.

The repositories are ``you/*`` (``owner-sole``), so the profile itself has no
objection: every verdict comes from the option checks. No test calls GitHub.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from conftest import git

import profile_gate as pg
import profile_gate_git as pgg
from profile_gate_common import GateError

PROFILES = """\
version: 1
unknown: ask
repositories:
  - match: you/*
    profile: owner-sole
"""

ORDER = {None: 0, "ask": 1, "deny": 2}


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
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make a project folder the only write root besides two temporary folders.

    pytest's own folder lies in the system's temporary folder, so both
    temporary folders move into the test's folder.

    Args:
        tmp_path: The test's directory.
        monkeypatch: Pytest's monkeypatch.

    Returns:
        The project folder, a clone of ``you/tool`` on branch ``feature``.
    """
    path = tmp_path / "project"
    path.mkdir()
    git(path, "init", "-q", "-b", "feature")
    git(path, "remote", "add", "origin", "git@github.com:you/tool.git")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(path))
    monkeypatch.delenv(pgg.WRITE_ROOTS_ENV, raising=False)
    # The hook's own $TMPDIR stays unexpanded, as where the hook lacks it
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.setattr(pgg, "CLAUDE_TMP", tmp_path / "claude-tmp")
    monkeypatch.setattr(pgg, "SYSTEM_TMP", tmp_path / "tmp")
    return path


def verdict(command: str, cwd: Path | None, config: Path) -> str | None:
    """Decide a command with the gate.

    Args:
        command: The Bash command.
        cwd: The working directory.
        config: The profiles file.

    Returns:
        ``deny``, ``ask`` or None.
    """
    decision = pg.evaluate(command, cwd, "s1", config)
    return decision.verdict if decision else None


# For every git rule of the overlay's settings and of the kit's settings
# example: a command it is meant to catch, and the verdict it gets now (the
# same as the rule's or stricter)
RULES = [
    # deny rules
    ("git -c *", "git -c core.sshCommand=evil fetch", "deny"),
    ("git -c *", "git -c user.name=a commit -m x", "deny"),
    ("git * -c *=*", "git -C . -c core.hooksPath=/x commit -m x", "deny"),
    ("git * -c *=*", "git --no-pager -c alias.x=!sh x", "deny"),
    ("git *--config*", "git --config-env=core.pager=PAGER log", "deny"),
    ("git *--config*", "git clone --config core.hooksPath=/x url d", "deny"),
    ("git *--exec-path*", "git --exec-path=/x status", "deny"),
    ("git *--exec-path*", "git --exec-path", "deny"),
    ("git *--upload-pack*", "git fetch --upload-pack=evil origin", "deny"),
    ("git *--upload-pack*", "git clone --upload-pack evil url d", "deny"),
    ("git *--upload-pack*", "git pull --upload-pack=evil", "deny"),
    ("git *--upload-pack*", "git ls-remote --upload-pack=evil url", "deny"),
    ("git *--receive-pack*", "git push --receive-pack=evil origin feature", "deny"),
    ("git *--receive-pack*", "git send-pack --receive-pack=evil url", "deny"),
    ("git *--template*", "git clone --template=/x url d", "deny"),
    ("git *--template*", "git init --template /x d", "deny"),
    ("git *--separate-git-dir*", "git clone --separate-git-dir=/x url d", "deny"),
    ("git *--separate-git-dir*", "git init --separate-git-dir /x", "deny"),
    ("git*sshCommand*", "git config core.sshCommand evil", "deny"),
    ("git*sshCommand*", "git config set core.sshCommand evil", "deny"),
    ("git*config *--global*", "git config --global user.name x", "deny"),
    ("git*config *--global*", "git config --global --unset user.name", "deny"),
    ("git*config *--global*", "git config --global --get core.hooksPath", "deny"),
    ("git*config *--global*", "git config get --global user.email", "deny"),
    ("git*config *--system*", "git config --system core.editor x", "deny"),
    ("git*config *--file*", "git config --file /x a.b c", "deny"),
    ("git*config *--file*", "git config --file=/x --list", "deny"),
    ("git*config * -f *", "git config -f /x a.b c", "deny"),
    ("git clone * -u *", "git clone url -u evil d", "deny"),
    ("git push --force*", "git push --force origin feature", "deny"),
    ("git push * --force*", "git push origin feature --force-with-lease", "deny"),
    ("git push -f *", "git push -f origin feature", "deny"),
    ("git push * -f *", "git push origin -f feature", "deny"),
    ("git push * -f", "git push origin feature -f", "deny"),
    ("git push *+*", "git push origin +feature", "deny"),
    ("git push --mirror*", "git push --mirror origin", "deny"),
    ("git push * --mirror*", "git push origin --mirror", "deny"),
    ("git* push *--for*", "git -C . push --forc origin feature", "deny"),
    ("git* push *--for*", "git push --force-if-includes origin feature", "deny"),
    ("git* push -f*", "git -C . push -fu origin feature", "deny"),
    ("git* push *-uf*", "git push -uf origin feature", "deny"),
    ("git* push *-vf*", "git push -vf origin feature", "deny"),
    ("git* push *-qf*", "git push -qf origin feature", "deny"),
    ("git* push *-nf*", "git push -nf origin feature", "deny"),
    ("git* push * -4f*", "git push -4f origin feature", "deny"),
    ("git* push * +*", "git -C . push origin +feature", "deny"),
    ("git* push * '+*", "git push origin '+feature'", "deny"),
    ("git* push *--mir*", "git push --mir origin", "deny"),
    ("git* push * --mi*", "git push origin --mi", "deny"),
    ("git* config *hooksPath*", "git config core.hooksPath /x", "deny"),
    ("git* config *fsmonitor*", "git config core.fsmonitor /x", "deny"),
    ("git* config *alias.*", "git config alias.x '!sh'", "deny"),
    ("git* config *pager*", "git config pager.log evil", "deny"),
    ("git* config *editor*", "git config core.editor evil", "deny"),
    ("git* config *diff.external*", "git config diff.external evil", "deny"),
    ("git* config *textconv*", "git config diff.x.textconv evil", "deny"),
    ("git* config *filter.*", "git config filter.x.clean evil", "deny"),
    ("git* config *helper*", "git config credential.helper evil", "deny"),
    ("git* config *askPass*", "git config core.askPass evil", "deny"),
    ("git* config *.program*", "git config gpg.ssh.program evil", "deny"),
    # the settings example's spellings of the same families
    ("git* clone -vu*", "git clone -vu evil url d", "deny"),
    ("git* clone * -vu*", "git clone url d -vuevil", "deny"),
    ("git* clone -nu*", "git clone -nu evil url d", "deny"),
    ("git* clone * -nu*", "git clone url d -nu evil", "deny"),
    ("git* clone -lc*", "git clone -lc a.b=c url d", "deny"),
    ("git* clone * -lc*", "git clone url d -lca.b=c", "deny"),
    ("git* clone -sc*", "git clone -sc a.b=c url d", "deny"),
    ("git* clone * -sc*", "git clone url d -sc a.b=c", "deny"),
    ("git* push -uvf*", "git push -uvf origin feature", "deny"),
    ("git* push * -uvf*", "git push origin -uvf feature", "deny"),
    ("git* push -vuf*", "git push -vuf origin feature", "deny"),
    ("git* push * -vuf*", "git push origin -vuf feature", "deny"),
    ("git* push -6f*", "git push -6f origin feature", "deny"),
    ("git* push * -6f*", "git push origin -6f feature", "deny"),
    ("git* config *--global*", "git -C . config --global user.name x", "deny"),
    ("git* config *--system*", "git -C . config --system user.name x", "deny"),
    ("git* config *--file*", "git -C . config --file /x a.b c", "deny"),
    ("git* config *askpass*", "git config core.askpass evil", "deny"),
    ("git* config -f *", "git -C . config -f /x a.b c", "deny"),
    ("git* config * -f *", "git config --add -f /x a.b c", "deny"),
    # ask rules
    ("git clone *--u*", "git clone --u=evil url d", "deny"),
    ("git clone *--co*", "git clone --co a.b=c url d", "deny"),
    ("git clone *--te*", "git clone --te=/x url d", "deny"),
    ("git clone *--ref*", "git clone --reference /x url d", "ask"),
    ("git clone *--ref*", "git clone --reference-if-able=/x url d", "ask"),
    ("git clone *--rec*", "git clone --recurse-submodules url d", "ask"),
    ("git clone *--rec*", "git clone --recursive url d", "ask"),
    ("git clone *--sep*", "git clone --sep=/x url d", "deny"),
    ("git clone *--bun*", "git clone --bundle-uri=https://x url d", "ask"),
    ("git clone -c*", "git clone -ca.b=c url d", "deny"),
    ("git clone * -c*", "git clone url d -c a.b=c", "deny"),
    ("git clone -u*", "git clone -uevil url d", "deny"),
    ("git clone * -u*", "git clone url d -uevil", "deny"),
    ("git clone *-qc*", "git clone -qc a.b=c url d", "deny"),
    ("git clone *-qu*", "git clone -qu evil url d", "deny"),
    ("git clone *-vc*", "git clone -vca.b=c url d", "deny"),
    ("git clone *-nc*", "git clone -nc a.b=c url d", "deny"),
    ("git* clone * -lu*", "git clone -lu evil url d", "deny"),
    ("git* clone * -su*", "git clone -su evil url d", "deny"),
    ("git clone *ext::*", "git clone 'ext::sh -c evil' d", "ask"),
    ("git* push *-o *", "git push -o merge_request.create origin feature", "ask"),
    ("git* push *--push-option*", "git push --push-option=ci.skip origin feature", "ask"),
    ("git* push *merge_request.*", "git push origin feature -omerge_request.merge", "ask"),
    ("git -C * clone *", "git -C /elsewhere clone url d", "ask"),
    ("git clone *..*", "git clone url ../../elsewhere", "ask"),
    ("git *--git-dir*", "git --git-dir=/elsewhere/.git log", "ask"),
    ("git *--git-dir*", "git --git-dir /elsewhere/.git log", "ask"),
    ("git *--work-tree*", "git --work-tree=/elsewhere checkout .", "ask"),
    ("git* archive *-o*", "git archive -o /elsewhere/x.tar HEAD", "ask"),
    ("git* archive *--output*", "git archive --output=/elsewhere/x.tar HEAD", "ask"),
    ("git* worktree add *", "git worktree add /elsewhere/wt", "ask"),
    ("git* bundle create *", "git bundle create /elsewhere/x.bundle HEAD", "ask"),
    ("git* format-patch *-o*", "git format-patch -o /elsewhere HEAD~1", "ask"),
    ("git* rebase *--exec*", "git rebase --exec 'make' main", "ask"),
    ("git* rebase *--exe*", "git rebase --exe=make main", "ask"),
    ("git* rebase * -x *", "git rebase -i -x make main", "ask"),
    ("git* rebase -ix *", "git rebase -ix make main", "ask"),
    ("git* bisect run *", "git bisect run ./test.sh", "ask"),
    ("git* difftool*", "git difftool HEAD~1", "ask"),
    ("git* mergetool*", "git mergetool", "ask"),
    ("git* filter-branch*", "git filter-branch --tree-filter 'rm x' HEAD", "ask"),
    ("git* submodule foreach*", "git submodule foreach 'git pull'", "ask"),
]


@pytest.mark.parametrize(("rule", "command", "expected"), RULES)
def test_every_rule_still_catches_its_command(
    project: Path, config: Path, rule: str, command: str, expected: str
) -> None:
    """A command a text rule was meant for gets the rule's verdict or a stricter one."""
    assert verdict(command, project, config) == expected, rule


@pytest.mark.parametrize(
    "command",
    [
        # git clone *-qu*: a folder name that holds -qu
        "git clone --quiet git@github.com:you/claude-plugins.git {root}/claude-plugins-quota2",
        "git clone -q git@github.com:you/x.git {root}/x-qux",
        # git clone * -c*, git clone *--co*: names and flags that start alike
        "git clone -q url {root}/repo-config",
        "git clone url {root}/d --depth 1 --no-checkout",
        # git clone *..*: .. in the source or inside a name
        "git clone -q .. {root}/src-merge",
        "git clone -q ../map/repo {root}/r080",
        "git clone url {root}/a..b",
        # git* archive *-o*, worktree add, bundle, format-patch into the project
        "git archive HEAD -o {root}/x.tar",
        "git archive --format=tar --output {root}/x.tar HEAD",
        "git archive HEAD docs/ --prefix=old/ -o $TMPDIR/x.tar",
        "git worktree add -q ../project/old 2eb30ed",
        "git worktree add {root}/wt",
        "git -C {root} worktree add -b fix wt origin/main",
        "git bundle create {root}/x.bundle HEAD",
        "git bundle create - HEAD",
        "git format-patch -o {root}/patches HEAD~2",
        "git format-patch --stdout HEAD~1",
        # git *--git-dir*, --work-tree: inside the project, and a subcommand's flag
        "git --git-dir={root}/.git log",
        "git --git-dir .git --work-tree . status",
        "git rev-parse --git-dir",
        "git rev-parse --absolute-git-dir --show-toplevel",
        # git -C * init *, -C * clone: inside the project
        "git -C {root} init -q sub",
        "git -C {root} clone -q url sub",
        "git init -q {root}/sub",
        # git * -c *=*: a subcommand's own -c
        "git log -c --format=%H",
        "git show -c --stat HEAD",
        "git switch -c feat/x origin/main",
        "git -C . checkout -b x",
        "git commit -c HEAD --reset-author --date=now",
        # git *--template*, *--config*, *--exec-path*: other subcommands' options
        "git commit --template=msg.txt",
        "git log --grep=--config",
        # git config: local reads and writes of plain keys
        "git config --show-origin --list",
        "git config user.email a@b",
        "git config --local commit.gpgsign false",
        "git config --unset core.fsmonitor",
        "git config remote.origin.url git@github.com:you/tool.git",
        # git* rebase, push: harmless flags
        "git rebase -i --autosquash main",
        "git rebase --empty=drop main",
        "git push -u origin HEAD",
        "git push --set-upstream origin feature --follow-tags",
        "git -C . push -q origin feature",
        # fetch's -u is --update-head-ok
        "git fetch -u origin",
        "git pull --rebase --squash origin feature",
        "git ls-remote --heads origin",
        # bisect and submodule without run and foreach
        "git bisect start",
        "git submodule update --init",
    ],
)
def test_false_positives_of_the_text_rules_pass(project: Path, config: Path, command: str) -> None:
    """Commands that the text rules caught by their words alone pass."""
    assert verdict(command.format(root=project), project, config) is None


@pytest.mark.parametrize(
    "command",
    [
        # git -C * init *: a new repository has no hooks; its risky options are denied
        "git -C /elsewhere init -q",
        "git init -q /elsewhere/x",
        # git * -c *=*, git *--config*: the text of other commands in the line
        "echo 'git -c a=b' | grep -c x=",
        "printf '%s\\n' 'git push --force' > notes.txt",
    ],
)
def test_loosened_on_purpose(project: Path, config: Path, command: str) -> None:
    """What the text rules caught and the gate lets pass, as the PR body justifies."""
    assert verdict(command, project, config) is None


@pytest.mark.parametrize(
    "command",
    [
        "git -c a.b=c commit -m x; git push origin $BRANCH",
        'g() { git -c user.name=t "$@"; }; git push origin $BRANCH',
        "f() { git push origin $1; }; if true; then git -c a=b log; fi; f x",
    ],
)
def test_denials_survive_a_line_that_asks(project: Path, config: Path, command: str) -> None:
    """A denied option elsewhere in a line wins over another command's doubt."""
    decision = pg.evaluate(command, project, "s1", config)
    assert decision is not None
    assert decision.verdict == "deny"
    assert "`git -c` sets configuration" in decision.reason


def test_literal_git_denials() -> None:
    """Only git at the start of a simple command counts; unreadable lines find nothing."""
    assert pg.literal_git_denials("echo git -c a=b") == []
    for command in ("A=1 git -c a=b log", "sudo git -c a=b log", "do git -c a=b log"):
        (reason,) = pg.literal_git_denials(command)
        assert reason.startswith("`git -c` sets configuration"), command
    assert pg.literal_git_denials("echo 'unbalanced") == []
    assert pg.literal_git_denials("git worktree add /elsewhere") == []


def test_write_roots_come_from_the_environment(
    project: Path, config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PROFILE_GATE_WRITE_ROOTS adds folders, absolute or under ~/; others are ignored."""
    clones = tmp_path / "home" / "clones"
    clones.mkdir()
    command = f"git -C {clones}/a worktree add ../b"
    assert verdict(command, project, config) == "ask"
    monkeypatch.setenv(pgg.WRITE_ROOTS_ENV, "relative:~/clones")
    assert verdict(command, project, config) is None


def test_temporary_folders_are_roots(project: Path, config: Path, tmp_path: Path) -> None:
    """Claude Code's and the system's temporary folders, and an unexpanded $TMPDIR, pass."""
    assert verdict(f"git archive HEAD -o {tmp_path}/claude-tmp/x.tar", project, config) is None
    system_tmp = tmp_path / "tmp" / "x.tar"
    assert verdict(f"git archive HEAD -o {system_tmp}", project, config) is None
    assert verdict("git -C ${TMPDIR}/r worktree add w", project, config) is None


def test_symbolic_links_out_of_a_root_ask(project: Path, config: Path, tmp_path: Path) -> None:
    """A path inside a root that a symbolic link leads out of asks."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / "link").symlink_to(outside)
    assert verdict("git archive HEAD -o link/x.tar", project, config) == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "git archive HEAD -o $OUT/x.tar",
        "git worktree add $(mktemp -d)",
        "git -C $D worktree add w",
        "git --git-dir=`pwd`/.git log",
        "git format-patch -o out*",
    ],
)
def test_paths_the_gate_cannot_expand_ask(project: Path, config: Path, command: str) -> None:
    """A write target with an unknown variable, a substitution or a glob asks."""
    assert verdict(command, project, config) == "ask"


def test_relative_paths_without_a_directory_ask() -> None:
    """Without a working directory, a relative write target can't be told."""
    findings = pgg.git_findings(["git", "worktree", "add", "wt"], None)
    assert [f.verdict for f in findings] == ["ask"]


def test_variables_the_gate_knows_are_expanded(project: Path, config: Path) -> None:
    """An assignment earlier in the line counts."""
    assert verdict(f"W={project}/wt; git worktree add $W", project, config) is None
    assert verdict("W=/elsewhere/wt; git worktree add $W", project, config) == "ask"


def test_force_pushes_to_local_paths_are_denied(
    project: Path, config: Path, tmp_path: Path
) -> None:
    """A force push is denied also where it targets no repository of a profile."""
    git(tmp_path, "init", "-q", "--bare", "remote.git")
    command = f"git push -f {tmp_path}/remote.git feature"
    decision = pg.evaluate(command, project, "s1", config)
    assert decision is not None
    assert decision.verdict == "deny"
    assert "never force-push" in decision.reason


def test_force_pushes_to_a_profiled_repository_say_it_once(project: Path, config: Path) -> None:
    """The push check's denial, which names the repository, replaces the option check's."""
    decision = pg.evaluate("git push --force origin feature", project, "s1", config)
    assert decision is not None
    assert "you/tool" in decision.reason
    assert decision.reason.count("never force-push") == 1


def test_a_push_option_with_a_repo_flag_reads_every_refspec(project: Path, config: Path) -> None:
    """With --repo, the first positional is a refspec too."""
    assert verdict("git push --repo=origin +feature", project, config) == "deny"


def test_risky_options_keep_their_verdict_when_the_target_is_unclear(
    project: Path, config: Path
) -> None:
    """A deny isn't lost where the push's target can't be told."""
    decision = pg.evaluate("git -c a.b=c push origin $BRANCH", project, "s1", config)
    assert decision is not None
    assert decision.verdict == "deny"


def test_unclear_targets_still_ask_without_risky_options(project: Path, config: Path) -> None:
    """The push check's own doubts are unchanged."""
    assert verdict("git push origin $BRANCH", project, config) == "ask"


def test_aliases_are_checked_after_expansion(project: Path, config: Path) -> None:
    """An alias that adds a risky option is caught where git expands it."""
    git(project, "config", "alias.fp", "push --force")
    assert verdict("git fp origin feature", project, config) == "deny"
    git(project, "config", "alias.wt", "worktree add /elsewhere/x")
    assert verdict("git wt", project, config) == "ask"


def test_ext_urls_ask_in_every_transport_command(project: Path, config: Path) -> None:
    """ext:: runs a command: clone, fetch, push, ls-remote and remote add ask."""
    for command in (
        "git fetch 'ext::sh -c evil'",
        "git ls-remote ext::evil",
        "git remote add x ext::evil",
        "git push --repo=ext::evil feature",
    ):
        assert verdict(command, project, config) == "ask", command


def test_the_findings_name_the_option() -> None:
    """Messages say which option and why."""
    findings = pgg.git_findings(["git", "clone", "-qu", "evil", "url", "d"], Path("/"))
    assert findings == [
        pgg.Finding(
            "deny",
            "`git clone --upload-pack` runs the given program as the remote's "
            "upload-pack: never pass it",
        )
    ]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        # Clusters: flags, then a value attached or in the next word
        (["-qu", "x", "a"], [("-q", None), ("-u", "x")]),
        (["-qux", "a"], [("-q", None), ("-u", "x")]),
        (["-u"], [("-u", None)]),
        # Long options: attached, next word, unique and ambiguous abbreviations
        (["--upload-pack=x"], [("--upload-pack", "x")]),
        (["--upl", "x"], [("--upload-pack", "x")]),
        (["--re", "x"], [("--re", "x")]),
        (["--quiet"], [("--quiet", None)]),
        (["--", "-u"], []),
        (["-"], []),
        (["--"], []),
    ],
)
def test_parse(args: list[str], expected: list[tuple[str, str | None]]) -> None:
    """Options are read as git's parse-options reads them."""
    parsed = pgg.parse(args, pgg.CLONE)
    assert [(o.name, o.value) for o in parsed.options] == expected


def test_parse_keeps_ambiguous_candidates() -> None:
    """An ambiguous abbreviation counts as each option it may mean."""
    parsed = pgg.parse(["--re", "x"], pgg.CLONE)
    assert parsed.has("--reference")
    assert parsed.has("--recursive")
    assert parsed.values("--reference-if-able") == ["x"]


def test_parse_reads_optional_values() -> None:
    """``-S<keyid>`` takes only an attached value and ends the cluster."""
    parsed = pgg.parse(["-iSkey", "main", "-S"], pgg.REBASE)
    assert [(o.name, o.value) for o in parsed.options] == [
        ("-i", None),
        ("-S", "key"),
        ("-S", None),
    ]
    assert parsed.positionals == ["main"]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["core.hooksPath", "/x"], "deny"),
        (["--add", "alias.x", "y"], "deny"),
        (["--replace-all", "include.path", "/x"], "deny"),
        (["--rename-section", "foo", "alias"], "deny"),
        (["rename-section", "foo", "filter.x"], "deny"),
        (["--rename-section", "foo", "bar"], None),
        (["--edit"], "deny"),
        (["edit"], "deny"),
        (["--global", "--edit"], "deny"),
        (["unset", "--global", "user.name"], "deny"),
        (["$KEY", "x"], "deny"),
        (["Core.HooksPath", "/x"], "deny"),
        (["--remove-section", "alias"], None),
        (["--get", "core.hooksPath"], None),
        (["-l"], None),
        (["list"], None),
        (["core.hooksPath"], None),
        ([], None),
        (["--blob", "HEAD:.gitmodules", "--list"], None),
        (["--type", "bool", "commit.gpgsign", "false"], None),
    ],
)
def test_config(args: list[str], expected: str | None) -> None:
    """``git config`` reads and plain writes pass; risky writes are denied."""
    findings = pgg.git_findings(["git", "config", *args], Path("/"))
    assert (findings[0].verdict if findings else None) == expected


def test_git_without_a_subcommand_has_no_findings() -> None:
    """Global options alone, or nothing, are checked and end there."""
    assert pgg.git_findings(["git"], None) == []
    assert pgg.git_findings(["git", "--version"], None) == []
    assert pgg.git_findings(["git", "-C"], None) == []


@pytest.mark.parametrize(
    "args",
    [
        ["worktree", "list"],
        ["worktree", "add"],
        ["worktree"],
        ["bundle", "verify", "x.bundle"],
        ["bundle", "create"],
        ["bisect"],
        ["submodule"],
        ["rebase", "main"],
    ],
)
def test_subcommands_without_targets_pass(args: list[str]) -> None:
    """Subcommands checked for a part they don't use pass."""
    assert pgg.git_findings(["git", *args], Path("/")) == []


def test_worktree_move_checks_the_new_path(tmp_path: Path) -> None:
    """``git worktree move <worktree> <new-path>`` writes to the new path."""
    findings = pgg.git_findings(["git", "worktree", "move", "wt", "/elsewhere"], tmp_path)
    assert [f.verdict for f in findings] == ["ask"]


def test_write_roots_skip_relative_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Relative and empty entries name no folder."""
    monkeypatch.setenv(pgg.WRITE_ROOTS_ENV, "relative::/abs")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", "")
    roots = pgg.write_roots()
    assert Path("/abs") in roots
    assert not any(str(r).endswith("relative") for r in roots)


def test_join() -> None:
    """Directory options resolve against the one before."""
    assert pgg.join(Path("/a"), "b/../c") == Path("/a/c")
    assert pgg.join(None, "/x") == Path("/x")
    assert pgg.join(None, "x") is None
    assert pgg.join(Path("/a"), "$X") is None
    assert pgg.join(Path("/a"), "~") == Path(os.path.expanduser("~"))


def test_gate_errors_without_findings_still_raise(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git_actions passes the push check's error on when no option is risky."""

    def fail(*_: object) -> list[pg.Action]:
        raise GateError("unclear")

    monkeypatch.setattr(pg, "repo_actions", fail)
    ctx = pg.Context(project)
    with pytest.raises(GateError):
        pg.git_actions(["git", "status"], ctx, 0)
    denied, asked = pg.git_actions(["git", "-c", "a.b=c", "status"], ctx, 0)
    assert isinstance(denied, pg.Denied)
    assert denied.reason.startswith("`git -c` sets configuration")
    assert isinstance(asked, pg.Asked)
    assert asked.reason == "unclear"


def test_main_reports_asks(project: Path, config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hook's output carries the option check's ask."""
    out = pg.main(
        '{"tool_name": "Bash", "tool_input": {"command": "git worktree add /elsewhere"}, '
        f'"cwd": "{project}", "session_id": "s1"}}',
        {pg.CONFIG_ENV: str(config)},
    )
    assert '"permissionDecision": "ask"' in out
    assert "outside the folders" in out


# Git rules of the settings example that the gate doesn't cover (they stay)
NOT_COVERED = {"git* push * -d *", "git* push *--del*", "git* push -d *"}


def test_every_git_rule_of_the_settings_example_has_a_case() -> None:
    """Each git Bash rule of templates/settings.example.json is in RULES, or a family member is.

    A rule family shares its text up to the option (``git* push -uf*`` and
    ``git push *-uf*``); a new rule outside every family fails here.
    """
    settings = Path(__file__).resolve().parents[2] / "templates" / "settings.example.json"
    permissions = json.loads(settings.read_text(encoding="utf-8"))["permissions"]
    rules = [
        r[5:-1] for kind in ("ask", "deny") for r in permissions[kind] if r.startswith("Bash(git")
    ]
    tested = {rule for rule, _, _ in RULES}

    def key(rule: str) -> str:
        return re.sub(r"^git\*? (?:\* )?|[ *'\"]", "", rule)

    families = {key(r) for r in tested}
    missing = [
        r for r in rules if r not in NOT_COVERED and r not in tested and key(r) not in families
    ]
    assert missing == []


@pytest.mark.parametrize(
    "command",
    [
        "git worktree add -h",
        "git clone -h",
        "git format-patch -h",
        "git archive -h",
        "git bundle create -h",
        "git push -h",
        "git push --help",
        "git push -f -h",
        "git clone -u evil -h",
        "git -C .. worktree add -h",
        "git rebase -h",
        "git config -h",
        "git config --help",
        "git difftool --help",
        "git filter-branch -h",
        "git help worktree",
        "git help clone",
        "git help -a",
        "git bisect -h",
        "git submodule foreach -h",
        "git worktree add --orphan -h",
        "git ls-remote -h",
        "git ls-remote --help",
    ],
)
def test_help_never_objects(project: Path, config: Path, command: str) -> None:
    """Help forms print usage and run nothing: no prompt, no denial (#159)."""
    assert verdict(command, project, config) is None


@pytest.mark.parametrize(
    "command",
    [
        # -h as an option's value: the command runs
        "git clone -u evil -b -h url d",
        "git push --force -o -h origin feature",
        # global options still count
        "git -c core.sshCommand=evil clone -h",
        # ls-remote -h is --heads unless it is the only word
        "git ls-remote -h --upload-pack=x origin",
        "git ls-remote --upload-pack=x -h origin",
    ],
)
def test_help_lookalikes_still_deny(project: Path, config: Path, command: str) -> None:
    """``-h`` that git reads as a value, or risky global options, still count."""
    assert verdict(command, project, config) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        # -h after the command's words belongs to the command that runs
        "git bisect run ./x.sh -h",
        "git bisect run sh -c evil -h",
        "git submodule foreach touch -h",
        "git worktree add /outside/wt -h",
        "git ls-remote -h ext::sh",
    ],
)
def test_help_after_the_words_still_asks(project: Path, config: Path, command: str) -> None:
    """Only a -h before the subcommand's words is a help request."""
    assert verdict(command, project, config) == "ask"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        # --orphan is a flag; the path after it is the worktree's
        ("git worktree add --orphan /outside/gh-pages", "ask"),
        ("git worktree add --orphan ../gh-pages", "ask"),
        # --recurse-submodules is a flag of fetch and pull, not an abbreviation
        ("git fetch --recurse-submodules --upload-pack=x origin", "deny"),
        ("git pull --recurse-submodules --upload-pack=x origin main", "deny"),
        # keys that run commands
        ("git config gpg.ssh.defaultKeyCommand evil", "deny"),
        ("git config interactive.diffFilter evil", "deny"),
        ("git config imap.tunnel evil", "deny"),
        ("git config gc.recentObjectsHook evil", "deny"),
        ("git config guitool.x.cmd evil", "deny"),
        ("git config remote.origin.vcs evil", "deny"),
    ],
)
def test_review_findings(project: Path, config: Path, command: str, expected: str) -> None:
    """Parser and key gaps found in review (#164)."""
    assert verdict(command, project, config) == expected
