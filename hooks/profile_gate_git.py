"""Git option checks of the profile gate: options that run programs or write elsewhere (#159).

Part of the profile gate (``profile_gate.py``). It reads git's real options,
the global ones before the subcommand and the subcommand's own after it, as
git parses them: clusters of short flags (``-qu``), values attached or in the
next word (``-ufoo``, ``--opt=value``, ``--opt value``), unique abbreviations
of long options (``--upl``) and ``--`` separators. It finds the options that

- make git run a program: ``-c`` and ``--config-env`` (any key may name one),
  ``--exec-path``, ``--upload-pack`` and ``-u`` (clone, ls-remote),
  ``--receive-pack`` and ``--exec`` (push, archive), ``--template``,
  ``rebase --exec``/``-x``, ``bisect run``, ``submodule foreach``,
  ``difftool``, ``mergetool``, ``filter-branch`` and ``ext::`` URLs;
- change configuration that applies elsewhere or runs programs:
  ``git config`` writes to the global, system or another file, and local
  writes of keys that run programs (``core.hooksPath``, ``alias.*``,
  ``core.sshCommand``, ...);
- force a push (``--force`` and its relatives, ``--mirror``, ``+refspec``),
  also to a local path;
- write outside the allowed folders: ``worktree add``, ``archive -o``,
  ``format-patch -o``, ``bundle create``, ``--git-dir``/``--work-tree``, and
  clone targets given behind ``-C`` or with ``..``.

Text that only looks like such an option (a folder named
``claude-plugins-quota2``, a commit message, ``git log -c``) passes.

Imports nothing from the gate, so that the gate can import it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Verdict = Literal["ask", "deny"]

# The environment variable that names more folders git may write to
WRITE_ROOTS_ENV = "PROFILE_GATE_WRITE_ROOTS"
# Claude Code's temporary folder: the sandbox's $TMPDIR and the scratchpads
_UID = os.getuid() if hasattr(os, "getuid") else 0
CLAUDE_TMP = Path("/tmp") / f"claude-{_UID}"  # noqa: S108 (the fixed folder Claude Code uses)
# The system's temporary folder, where unsandboxed commands' $TMPDIR points
SYSTEM_TMP = Path("/tmp")  # noqa: S108 (writes there change nothing that runs)
# A path that starts with an unexpanded $TMPDIR (the hook's environment
# often lacks it): it is a temporary folder wherever the command runs
TMPDIR_PREFIX = re.compile(r"^(?:\$TMPDIR|\$\{TMPDIR\})(?=/|$)")
# Characters that make the shell change a word: substitutions and globs
UNCLEAR_CHARS = frozenset("$`*?[")
# A URL of git's ext:: transport, which runs a command
EXT_URL = re.compile(r"(?:^|=)ext::", re.IGNORECASE)

# Global options (git.c, before the subcommand) that take the next word as
# their value, unless it is attached with "="; git doesn't abbreviate these
GLOBAL_VALUE_OPTIONS = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
    | {"--super-prefix", "--attr-source"}
)

# Keys of git config that run programs, or bring in files and URLs that do
# (fnmatch patterns, lower case; matched against the lower-cased key)
PROGRAM_KEYS = (
    "alias.*",
    "browser.*.cmd",
    "browser.*.path",
    "core.alternaterefscommand",
    "core.askpass",
    "core.editor",
    "core.fsmonitor",
    "core.gitproxy",
    "core.hookspath",
    "core.pager",
    "core.sshcommand",
    "core.worktree",
    "gc.recentobjectshook",
    "gpg.ssh.defaultkeycommand",
    "guitool.*.cmd",
    "imap.tunnel",
    "interactive.difffilter",
    "credential.*helper",
    "credential.helper",
    "diff.*.command",
    "diff.*.textconv",
    "diff.external",
    "difftool.*",
    "filter.*",
    "*.program",
    "include.path",
    "includeif.*",
    "man.*.cmd",
    "man.*.path",
    "merge.*.driver",
    "mergetool.*",
    "pager.*",
    "protocol.*allow",
    "remote.*.receivepack",
    "remote.*.uploadpack",
    "remote.*.vcs",
    "sendemail.*",
    "sequence.editor",
    "submodule.*.update",
    "trailer.*.cmd",
    "trailer.*.command",
    "uploadpack.packobjectshook",
    "web.browser",
)

# The remedy for global -c, the most common case
CONFIG_REMEDY = (
    "for a test repository, set user.name, user.email or commit.gpgsign with "
    "`git config` inside it, or use `--no-gpg-sign` and GIT_AUTHOR_*/GIT_COMMITTER_* "
    "variables"
)


@dataclass(frozen=True)
class Finding:
    """A risky git option.

    Attributes:
        verdict: ``deny`` or ``ask``.
        reason: Why, shown to the user and the agent.
        force: Whether it is a force push (the gate's push check may say so too).
    """

    verdict: Verdict
    reason: str
    force: bool = False


@dataclass(frozen=True)
class Spec:
    """How a subcommand's options take values.

    Attributes:
        short_values: Short options that take a value (attached or the next word).
        long_values: Long options that take a value (after ``=`` or the next word).
        known: More long options, for abbreviations: the risky ones without a
            value and those that share a prefix with a risky one.
        short_optional: Short options whose value can only be attached
            (``-S<keyid>``); they end a cluster.
    """

    short_values: str = ""
    long_values: frozenset[str] = frozenset()
    known: frozenset[str] = frozenset()
    short_optional: str = ""


# A subcommand's check: its arguments, the directory it runs in (None if
# unknown) and whether -C named it
Check = Callable[[Sequence[str], Path | None, bool], list[Finding]]


@dataclass(frozen=True)
class Option:
    """One parsed option.

    Attributes:
        name: ``-x`` for a short option, ``--name`` for a long one (the full
            name where an abbreviation is unique among the known ones).
        value: Its value, or None.
        candidates: For an ambiguous abbreviation, all long options it may
            mean; else just ``name``.
    """

    name: str
    value: str | None
    candidates: tuple[str, ...]


class Parsed:
    """A subcommand's arguments, parsed.

    Attributes:
        options: The options, in order.
        positionals: The other words, in order.
    """

    def __init__(self) -> None:
        """Start empty."""
        self.options: list[Option] = []
        self.positionals: list[str] = []

    def has(self, *names: str) -> bool:
        """Tell whether an option may be one of the given ones.

        Args:
            *names: Option names, e.g. ``-u`` and ``--upload-pack``.

        Returns:
            Whether some option is, or may abbreviate, one of them.
        """
        return any(set(o.candidates) & set(names) for o in self.options)

    def values(self, *names: str) -> list[str]:
        """Collect the values of options that may be one of the given ones.

        Args:
            *names: Option names.

        Returns:
            Their values, in order (options without a value are skipped).
        """
        return [
            o.value for o in self.options if o.value is not None and set(o.candidates) & set(names)
        ]


def parse(args: Sequence[str], spec: Spec) -> Parsed:
    """Parse a subcommand's arguments as git's parse-options does.

    Args:
        args: The words after the subcommand.
        spec: Which options take values.

    Returns:
        The options and positionals.
    """
    parsed = Parsed()
    longs = spec.long_values | spec.known
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            parsed.positionals.extend(args[i:])
            break
        if arg.startswith("--"):
            name, eq, attached = arg[2:].partition("=")
            candidates = _long_candidates(name, longs)
            value: str | None = attached if eq else None
            if value is None and any(c in spec.long_values for c in candidates) and i < len(args):
                value = args[i]
                i += 1
            full = candidates[0] if len(candidates) == 1 else "--" + name
            parsed.options.append(Option(full, value, candidates))
        elif arg.startswith("-") and arg != "-":
            i = _short_cluster(arg, args, i, spec, parsed)
        else:
            parsed.positionals.append(arg)
    return parsed


def _long_candidates(name: str, longs: frozenset[str]) -> tuple[str, ...]:
    """Find the long options that a name may mean.

    Args:
        name: The name after ``--``, without a value.
        longs: The long options the subcommand knows (with ``--``).

    Returns:
        The exact option, else every known option the name abbreviates (git
        takes a unique one, and refuses an ambiguous one), else the name
        itself.
    """
    full = "--" + name
    if full in longs or not name:
        return (full,)
    matches = tuple(sorted(o for o in longs if o.startswith(full)))
    return matches or (full,)


def _short_cluster(arg: str, args: Sequence[str], i: int, spec: Spec, parsed: Parsed) -> int:
    """Parse a cluster of short options, e.g. ``-qu`` or ``-ofoo``.

    Args:
        arg: The cluster.
        args: All words.
        i: The index of the word after the cluster.
        spec: Which options take values.
        parsed: Where the options go.

    Returns:
        The index of the next word to read.
    """
    for k, letter in enumerate(arg[1:], start=1):
        name = "-" + letter
        rest = arg[k + 1 :]
        if letter in spec.short_values:
            if rest:
                parsed.options.append(Option(name, rest, (name,)))
            elif i < len(args):
                parsed.options.append(Option(name, args[i], (name,)))
                i += 1
            else:
                parsed.options.append(Option(name, None, (name,)))
            return i
        if letter in spec.short_optional:
            parsed.options.append(Option(name, rest or None, (name,)))
            return i
        parsed.options.append(Option(name, None, (name,)))
    return i


def _longs(*names: str) -> frozenset[str]:
    """Spell long option names with their dashes.

    Args:
        *names: Names without dashes.

    Returns:
        The names with ``--``.
    """
    return frozenset("--" + n for n in names)


CLONE = Spec(
    short_values="obucj",
    long_values=_longs(
        "depth",
        "branch",
        "origin",
        "jobs",
        "filter",
        "shallow-since",
        "shallow-exclude",
        "server-option",
        "reference",
        "reference-if-able",
        "separate-git-dir",
        "template",
        "config",
        "upload-pack",
        "bundle-uri",
        "ref-format",
        "revision",
    ),
    known=_longs("recurse-submodules", "recursive"),
)
FETCH = Spec(
    short_values="jo",
    long_values=_longs(
        "upload-pack",
        "depth",
        "deepen",
        "shallow-since",
        "shallow-exclude",
        "refmap",
        "negotiation-tip",
        "server-option",
        "filter",
        "jobs",
        "recurse-submodules-default",
        "submodule-prefix",
    ),
    known=_longs("recurse-submodules", "update-head-ok", "update-shallow"),
)
PULL = Spec(
    short_values="josX",
    long_values=FETCH.long_values | _longs("strategy", "strategy-option"),
    known=FETCH.known,
    short_optional="S",
)
LS_REMOTE = Spec(short_values="uo", long_values=_longs("upload-pack", "sort", "server-option"))
PUSH = Spec(
    short_values="o",
    long_values=_longs("repo", "receive-pack", "exec", "push-option"),
    known=_longs("force", "force-with-lease", "force-if-includes", "mirror", "recurse-submodules"),
)
ARCHIVE = Spec(
    short_values="o",
    long_values=_longs(
        "output", "exec", "remote", "prefix", "format", "add-file", "add-virtual-file", "mtime"
    ),
)
INIT = Spec(
    short_values="b",
    long_values=_longs(
        "template", "separate-git-dir", "object-format", "ref-format", "initial-branch"
    ),
)
WORKTREE = Spec(short_values="bB", long_values=_longs("reason"), known=_longs("orphan"))
FORMAT_PATCH = Spec(
    short_values="ov",
    long_values=_longs(
        "output-directory",
        "output",
        "reroll-count",
        "subject-prefix",
        "in-reply-to",
        "to",
        "cc",
        "add-header",
        "signature",
        "signature-file",
        "suffix",
        "base",
        "start-number",
        "filename-max-length",
        "description-file",
        "cover-from-description",
    ),
)
REBASE = Spec(
    short_values="xsXC",
    long_values=_longs("exec", "onto", "strategy", "strategy-option"),
    known=_longs("empty", "edit-todo"),
    short_optional="S",
)
CONFIG = Spec(
    short_values="f",
    long_values=_longs("file", "blob", "type", "default", "comment", "value", "url"),
    known=_longs("global", "system", "local", "worktree"),
)
BUNDLE = Spec()
EXT_COMMANDS = frozenset({"clone", "fetch", "pull", "push", "ls-remote", "remote", "submodule"})
# Subcommands that run a program by design
RUNNERS = {
    "difftool": "`git difftool` runs a diff tool",
    "mergetool": "`git mergetool` runs a merge tool",
    "filter-branch": "`git filter-branch` runs its filters as shell code",
}


def git_findings(words: Sequence[str], cwd: Path | None) -> list[Finding]:
    """Find the risky options of one git command.

    Args:
        words: The words from ``git`` on, as the shell would pass them (the
            gate has expanded the variables it knows).
        cwd: The directory the command runs in, or None if unknown.

    Returns:
        The findings, empty for a harmless command.
    """
    findings: list[Finding] = []
    base, i, with_c = cwd, 1, False
    while i < len(words) and words[i].startswith("-"):
        opt = words[i]
        name, eq, attached = opt.partition("=")
        value: str | None = attached if eq else None
        if value is None and opt in GLOBAL_VALUE_OPTIONS and i + 1 < len(words):
            value = words[i + 1]
            i += 1
        i += 1
        if name == "-C" and value is not None:
            base, with_c = join(base, value), True
        elif name == "-c" or opt.startswith("-c") or name == "--config-env":
            findings.append(
                Finding(
                    "deny",
                    f"`git {opt}` sets configuration for one command, and config keys can "
                    f"run programs (core.sshCommand, core.hooksPath, alias.*): never pass "
                    f"-c or --config-env; {CONFIG_REMEDY}",
                )
            )
        elif name == "--exec-path":
            findings.append(
                Finding("deny", "`git --exec-path` picks where git runs its commands from")
            )
        elif name in ("--git-dir", "--work-tree") and value is not None:
            findings += path_findings(value, base, f"`git {name}`")
    if i >= len(words):
        return findings
    sub, args = words[i], list(words[i + 1 :])
    if asks_for_help(sub, args):
        return findings
    check = SUBCOMMANDS.get(sub)
    if check is not None:
        findings += check(args, base, with_c)
    if sub in EXT_COMMANDS and any(EXT_URL.search(a) for a in args):
        findings.append(
            Finding("ask", f"`git {sub}` with an ext:: URL runs the command in the URL")
        )
    if sub in RUNNERS:
        findings.append(Finding("ask", RUNNERS[sub]))
    return findings


def help_only(words: Sequence[str]) -> bool:
    """Tell whether a git command line only prints help (see ``asks_for_help``).

    Args:
        words: The words from ``git`` on.

    Returns:
        Whether the subcommand after the global options is a help form.
    """
    i = 1
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in GLOBAL_VALUE_OPTIONS else 1
    return i < len(words) and asks_for_help(words[i], words[i + 1 :])


def asks_for_help(sub: str, args: Sequence[str]) -> bool:
    """Tell whether a git command only prints help and runs nothing.

    ``git help <sub>``, and a builtin given ``-h`` or ``--help`` as an option
    (not as another option's value): git prints the usage and exits before
    it acts. Aliases aren't builtins, so ``-h`` passed to one still counts.

    Args:
        sub: The subcommand.
        args: The words after it.

    Returns:
        Whether the command is a help form.
    """
    if sub == "help":
        return True
    if sub not in BUILTINS:
        return False
    if sub == "ls-remote" and "-h" in args and list(args) != ["-h"]:
        # Its -h means --heads, unless it stands alone
        args = [a for a in args if a != "-h"]
    spec = HELP_SPECS.get(sub, Spec())
    # Only before the command's words: in `bisect run x -h` the -h is x's
    allowed = 1 if sub in VERB_SUBCOMMANDS else 0
    for k, arg in enumerate(args):
        if arg in ("-h", "--help"):
            parsed = parse(args[: k + 1], spec)
            last = parsed.options[-1] if parsed.options else None
            if last and last.name == arg and last.value is None:
                return len(parsed.positionals) <= allowed
    return False


def join(base: Path | None, value: str) -> Path | None:
    """Resolve a directory option against the directory before it.

    Args:
        base: The directory so far, or None if unknown.
        value: The option's value.

    Returns:
        The new directory, or None if it can't be told.
    """
    value = TMPDIR_PREFIX.sub(str(CLAUDE_TMP), value)
    if UNCLEAR_CHARS & set(value):
        return None
    value = os.path.expanduser(value)
    if os.path.isabs(value):
        return Path(os.path.normpath(value))
    return None if base is None else Path(os.path.normpath(base / value))


def write_roots() -> list[Path]:
    """List the folders git may write to without asking.

    Returns:
        The project folder (``CLAUDE_PROJECT_DIR``), Claude Code's and the
        system's temporary folders and the absolute or ``~/`` entries of
        ``PROFILE_GATE_WRITE_ROOTS`` (``:``-separated), each as written and
        with symbolic links resolved.
    """
    names = [str(CLAUDE_TMP), str(SYSTEM_TMP), os.environ.get("CLAUDE_PROJECT_DIR", "")]
    names += os.environ.get(WRITE_ROOTS_ENV, "").split(":")
    roots: list[Path] = []
    for name in filter(None, names):
        name = os.path.expanduser(name)
        if os.path.isabs(name):
            roots += [Path(os.path.normpath(name)), Path(os.path.realpath(name))]
    return roots


def path_findings(value: str, base: Path | None, what: str) -> list[Finding]:
    """Check that a path git writes to lies in an allowed folder.

    Args:
        value: The path as given.
        base: The directory a relative path starts from, or None if unknown.
        what: The option, for the message.

    Returns:
        An ``ask`` where the path lies outside every write root (also with
        symbolic links resolved) or can't be told; else nothing.
    """
    if value == "-":
        return []
    target = join(base, value)
    if target is None:
        return [Finding("ask", f"cannot tell where {what} points ({value!r}): name it literally")]
    roots = write_roots()
    real = Path(os.path.realpath(target))
    if all(any(p == r or r in p.parents for r in roots) for p in (target, real)):
        return []
    return [
        Finding(
            "ask",
            f"{what} points at {target}, outside the folders agents write to (the project, "
            f"the temporary folders and {WRITE_ROOTS_ENV})",
        )
    ]


def _clone(args: Sequence[str], base: Path | None, with_c: bool) -> list[Finding]:
    """Check ``git clone``.

    Args:
        args: The words after ``clone``.
        base: The directory it runs in (after ``-C``), or None if unknown.
        with_c: Whether ``-C`` named that directory.

    Returns:
        The findings.
    """
    p = parse(args, CLONE)
    findings = _program_options(
        p,
        {
            ("-u", "--upload-pack"): "runs the given program as the remote's upload-pack",
            ("-c", "--config"): "writes config to the new repository; keys can run programs",
            ("--template",): "copies hooks from the template folder",
            ("--separate-git-dir",): "puts the repository elsewhere",
        },
        "git clone",
    )
    for names, why in (
        (("--reference-if-able", "--reference"), "borrows objects from another repository"),
        (("--recursive", "--recurse-submodules"), "fetches every submodule's URL"),
        (("--bundle-uri",), "fetches a bundle from another URL first"),
    ):
        if p.has(*names):
            findings.append(Finding("ask", f"`git clone {names[-1]}` {why}"))
    target = p.positionals[1] if len(p.positionals) > 1 else None
    if with_c or (target is not None and ".." in Path(target).parts):
        findings += path_findings(target or ".", base, "`git clone`")
    return findings


def _push(args: Sequence[str], base: Path | None, with_c: bool) -> list[Finding]:
    """Check ``git push``: programs, push options and force pushes.

    Args:
        args: The words after ``push``.
        base: Unused.
        with_c: Unused.

    Returns:
        The findings; a force push is denied whatever the remote, a local
        path included.
    """
    p = parse(args, PUSH)
    findings = _program_options(
        p,
        {("--receive-pack", "--exec"): "runs the given program as the remote's receive-pack"},
        "git push",
    )
    if p.has("-o", "--push-option"):
        findings.append(
            Finding(
                "ask",
                "`git push -o` sends push options, which can create or merge merge requests "
                "on GitLab (merge_request.*)",
            )
        )
    forced = p.has("-f", "--force", "--force-with-lease", "--force-if-includes", "--mirror")
    # The first positional is the remote, unless --repo names it
    refspecs = p.positionals if p.has("--repo") else p.positionals[1:]
    if forced or any(spec.startswith("+") for spec in refspecs):
        findings.append(
            Finding(
                "deny",
                "`git push` may overwrite history (--force, -f, --force-with-lease, --mirror "
                "or +refspec): never force-push; push a new branch, or merge the base branch "
                "instead of rebasing a pushed one",
                force=True,
            )
        )
    return findings


def _archive(args: Sequence[str], base: Path | None, with_c: bool) -> list[Finding]:
    """Check ``git archive``.

    Args:
        args: The words after the subcommand.
        base: The directory it runs in, or None if unknown.
        with_c: Unused.

    Returns:
        The findings.
    """
    p = parse(args, ARCHIVE)
    findings = _program_options(
        p, {("--exec",): "runs the given program as the remote's upload-archive"}, "git archive"
    )
    for value in p.values("-o", "--output"):
        findings += path_findings(value, base, "`git archive -o`")
    return findings


def _worktree(args: Sequence[str], base: Path | None, with_c: bool) -> list[Finding]:
    """Check ``git worktree add`` and ``move``.

    Args:
        args: The words after the subcommand.
        base: The directory it runs in, or None if unknown.
        with_c: Unused.

    Returns:
        The findings.
    """
    p = parse(args, WORKTREE)
    where = {"add": 1, "move": 2}.get(p.positionals[0] if p.positionals else "")
    if where is None or len(p.positionals) <= where:
        return []
    return path_findings(p.positionals[where], base, f"`git worktree {p.positionals[0]}`")


def _bundle(args: Sequence[str], base: Path | None, with_c: bool) -> list[Finding]:
    """Check ``git bundle create``.

    Args:
        args: The words after the subcommand.
        base: The directory it runs in, or None if unknown.
        with_c: Unused.

    Returns:
        The findings.
    """
    p = parse(args, BUNDLE)
    if p.positionals[:1] != ["create"] or len(p.positionals) < 2:
        return []
    return path_findings(p.positionals[1], base, "`git bundle create`")


def _format_patch(args: Sequence[str], base: Path | None, with_c: bool) -> list[Finding]:
    """Check ``git format-patch``.

    Args:
        args: The words after the subcommand.
        base: The directory it runs in, or None if unknown.
        with_c: Unused.

    Returns:
        The findings.
    """
    p = parse(args, FORMAT_PATCH)
    findings: list[Finding] = []
    for value in p.values("-o", "--output-directory", "--output"):
        findings += path_findings(value, base, "`git format-patch -o`")
    return findings


def _rebase(args: Sequence[str], base: Path | None, with_c: bool) -> list[Finding]:
    """Check ``git rebase``.

    Args:
        args: The words after the subcommand.
        base: Unused.
        with_c: Unused.

    Returns:
        The findings.
    """
    if parse(args, REBASE).has("-x", "--exec"):
        return [Finding("ask", "`git rebase --exec` runs a shell command after each commit")]
    return []


def _bisect(args: Sequence[str], base: Path | None, with_c: bool) -> list[Finding]:
    """Check ``git bisect run``.

    Args:
        args: The words after the subcommand.
        base: Unused.
        with_c: Unused.

    Returns:
        The findings.
    """
    if args[:1] == ["run"]:
        return [Finding("ask", "`git bisect run` runs a command on every step")]
    return []


def _submodule(args: Sequence[str], base: Path | None, with_c: bool) -> list[Finding]:
    """Check ``git submodule foreach``.

    Args:
        args: The words after the subcommand.
        base: Unused.
        with_c: Unused.

    Returns:
        The findings.
    """
    p = parse(args, Spec())
    if p.positionals[:1] == ["foreach"]:
        return [Finding("ask", "`git submodule foreach` runs a command in every submodule")]
    return []


# git config: operations that only read, and the subcommands of git 2.46+
CONFIG_READS = _longs(
    "get", "get-all", "get-regexp", "get-urlmatch", "get-color", "get-colorbool", "list"
) | {"-l"}
CONFIG_REMOVALS = _longs("unset", "unset-all", "remove-section")
CONFIG_VERBS = {
    "get": "read",
    "list": "read",
    "set": "write",
    "unset": "remove",
    "remove-section": "remove",
    "rename-section": "rename",
    "edit": "write",
}


def _config(args: Sequence[str], base: Path | None, with_c: bool) -> list[Finding]:
    """Check ``git config``: writes that apply elsewhere or run programs.

    Local reads pass; ``--global``, ``--system``, ``--file`` and ``-f`` are
    denied for every operation, as the settings' text rules did.

    Args:
        args: The words after the subcommand.
        base: Unused.
        with_c: Unused.

    Returns:
        The findings.
    """
    p = parse(args, CONFIG)
    if p.has("-f", "--file"):
        return [
            Finding(
                "deny",
                "`git config --file` reads or writes any file as git config: use the "
                "repository's own config",
            )
        ]
    words = list(p.positionals)
    verb = CONFIG_VERBS.get(words[0]) if words else None
    if verb is not None:
        words = words[1:]
    elif p.has(*CONFIG_READS):
        verb = "read"
    elif p.has(*CONFIG_REMOVALS):
        verb = "remove"
    elif p.has("--rename-section"):
        verb = "rename"
    elif p.has("--edit", "-e") or len(words) >= 2 or p.has("--add", "--replace-all"):
        verb = "write"
    else:
        verb = "read"
    if p.has("--global", "--system"):
        # Reads too, as the settings' text rules did: agents need neither
        return [
            Finding(
                "deny",
                "`git config --global`/`--system` reads or changes git's settings for every "
                "repository: use the repository's own config",
            )
        ]
    if verb == "read":
        return []
    if verb == "remove":
        return []
    if verb == "rename":
        # The new section name: its keys (section.key, section.sub.key) count
        section = words[-1:]
        keys = [f"{k}.x" for k in section] + [f"{k}.x.y" for k in section]
    else:
        keys = words[:1]
    if verb == "write" and not words:
        return [Finding("deny", "`git config --edit` opens an editor on the config")]
    risky = [k for k in keys if program_key(k)]
    if risky:
        return [
            Finding(
                "deny",
                f"`git config` sets {risky[0].removesuffix('.x')}, a key that makes git run a "
                "program or read another file: never set it",
            )
        ]
    return []


def program_key(key: str) -> bool:
    """Tell whether a git config key makes git run a program.

    Args:
        key: The key, e.g. ``core.hooksPath`` or ``alias.st``.

    Returns:
        Whether it matches ``PROGRAM_KEYS`` (case-insensitively) or the
        shell may turn it into such a key.
    """
    if UNCLEAR_CHARS & set(key):
        return True
    lowered = key.lower()
    return any(_glob(p, lowered) for p in PROGRAM_KEYS)


def _glob(pattern: str, key: str) -> bool:
    """Match a key against a pattern where ``*`` matches any text, dots included.

    Args:
        pattern: The pattern.
        key: The lower-cased key.

    Returns:
        Whether it matches.
    """
    regex = ".*".join(re.escape(part) for part in pattern.split("*"))
    return re.fullmatch(regex, key) is not None


UPLOAD_PACK = "runs the given program as the remote's upload-pack"
RECEIVE_PACK = "runs the given program as the remote's receive-pack"
# Subcommands whose only risky options run a program or set up a repository
# elsewhere: their options spec, and option names (the last one is shown) with
# what each does. ``fetch -u`` is ``--update-head-ok``, harmless
PROGRAM_OPTIONS: dict[str, tuple[Spec, dict[tuple[str, ...], str]]] = {
    "fetch": (FETCH, {("--upload-pack",): UPLOAD_PACK}),
    "pull": (PULL, {("--upload-pack",): UPLOAD_PACK}),
    "ls-remote": (LS_REMOTE, {("-u", "--upload-pack"): UPLOAD_PACK}),
    "send-pack": (PUSH, {("--receive-pack", "--exec"): RECEIVE_PACK}),
    # A new repository has no hooks, so only these options count
    "init": (
        INIT,
        {
            ("--template",): "copies hooks from the template folder",
            ("--separate-git-dir",): "puts the repository elsewhere",
        },
    ),
}


def _program_options_only(sub: str) -> Check:
    """Make the check of a subcommand listed in ``PROGRAM_OPTIONS``.

    Args:
        sub: The subcommand.

    Returns:
        A check that denies the subcommand's listed options.
    """
    spec, options = PROGRAM_OPTIONS[sub]

    def check(args: Sequence[str], base: Path | None, with_c: bool) -> list[Finding]:
        return _program_options(parse(args, spec), options, f"git {sub}")

    return check


def _program_options(
    parsed: Parsed, options: dict[tuple[str, ...], str], what: str
) -> list[Finding]:
    """Deny options that make git run a program or set up a repository elsewhere.

    Args:
        parsed: The parsed arguments.
        options: Option names (the last one, the long name by convention, is
            shown) and what each does.
        what: The command, for the message.

    Returns:
        One ``deny`` per option given.
    """
    return [
        Finding("deny", f"`{what} {names[-1]}` {why}: never pass it")
        for names, why in options.items()
        if parsed.has(*names)
    ]


SUBCOMMANDS: dict[str, Check] = {
    "clone": _clone,
    "push": _push,
    "archive": _archive,
    "worktree": _worktree,
    "bundle": _bundle,
    "format-patch": _format_patch,
    "rebase": _rebase,
    "bisect": _bisect,
    "submodule": _submodule,
    "config": _config,
} | {sub: _program_options_only(sub) for sub in PROGRAM_OPTIONS}
# Which options of a subcommand take values, to tell -h the option from -h a value
HELP_SPECS = {
    "clone": CLONE,
    "push": PUSH,
    "send-pack": PUSH,
    "archive": ARCHIVE,
    "worktree": WORKTREE,
    "format-patch": FORMAT_PATCH,
    "rebase": REBASE,
    "config": CONFIG,
    "bundle": BUNDLE,
} | {sub: spec for sub, (spec, _) in PROGRAM_OPTIONS.items()}
# Builtins whose first word is a verb, which may come before -h
VERB_SUBCOMMANDS = frozenset({"worktree", "bundle", "config", "remote", "submodule", "bisect"})
# git's builtins that the gate checks or that it may see with -h; git never
# lets an alias shadow one
BUILTINS = (
    frozenset(SUBCOMMANDS)
    | EXT_COMMANDS
    | frozenset(RUNNERS)
    | {"branch", "checkout", "cherry-pick", "commit", "log", "merge", "reset", "revert"}
    | {"show", "status", "switch", "tag"}
)
