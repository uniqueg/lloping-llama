"""Guards of the profile gate against slips that cost other sessions their work (#170).

Part of the profile gate (``profile_gate.py``), which reads the command line
and calls these checks for each of its simple commands; they deny, never
ask:

- ``rm``, ``find ... -delete`` (or ``-exec rm``) and ``... | xargs rm`` whose
  target is the shared temporary folder itself (``$TMPDIR``,
  ``/tmp/claude-<uid>``, ``/tmp``) or a glob directly in it: every session
  and agent keeps its scratch files there. A named entry below it passes.
- In subagent sessions, ``kubectl``, ``helm``, ``oc`` and ``k3d`` calls that
  can reach a cluster, without a kubeconfig of their own (a
  ``KUBECONFIG=<file>`` prefix, an export earlier in the line or
  ``--kubeconfig <file>``): each Bash call starts a new shell, so a
  ``KUBECONFIG`` set in an earlier call is gone and the tool would reach the
  user's default cluster. Local subcommands (``helm template``, ``helm
  lint``, ``kubectl version --client``, ...) pass.
- ``gh`` writes whose body file is missing, empty or only whitespace: a
  ``gh`` read inside the sandbox has no login and leaves an empty file,
  which ``--body-file`` would post as the new body.

Like the rest of the gate, they guard against mistakes, not against an
adversary: a word they can't read (a variable other than the temporary
folder's, a substitution) passes.
"""

from __future__ import annotations

import functools
import itertools
import os
import posixpath
import re
from collections.abc import Sequence
from pathlib import Path

# Variables that name the temporary folder, as a word's start: $TMPDIR,
# ${TMPDIR}, ${TMPDIR:-/tmp} and the like
TEMP_NAMES = "(?:TMPDIR|TMP|TEMP|TEMPDIR)"
TEMP_VARIABLE = rf"\$(?:\{{{TEMP_NAMES}(?::?[-=?+][^}}]*)?\}}|{TEMP_NAMES}(?![A-Za-z0-9_]))"
# Literal temporary folders: Claude Code's per-user folder first, then /tmp
TEMP_LITERALS = (r"/tmp/claude-[0-9]+", r"/private/tmp", r"/tmp")  # noqa: S108 (patterns)
GLOB_CHARS = frozenset("*?[")
BRACE_EXPANSION = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")
# Tools that reach a Kubernetes cluster through the default kubeconfig
KUBE_TOOLS = frozenset({"kubectl", "helm", "oc", "k3d"})
# find actions that delete what it finds
FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
# find options that come before its start points
FIND_LEADING = frozenset({"-H", "-L", "-P"})
# Subcommands of the cluster tools that never read the kubeconfig; "version"
# only with --client for kubectl and oc (see LOCAL_WITH_CLIENT)
LOCAL_SUBCOMMANDS = {
    "helm": frozenset(
        {
            "completion",
            "create",
            "dep",
            "dependency",
            "env",
            "fetch",
            "help",
            "inspect",
            "lint",
            "package",
            "plugin",
            "pull",
            "push",
            "registry",
            "repo",
            "search",
            "show",
            "template",
            "verify",
            "version",
        }
    ),
    "kubectl": frozenset({"completion", "help", "kustomize", "plugin"}),
    "oc": frozenset({"completion", "help"}),
    "k3d": frozenset({"completion", "help", "version"}),
}
LOCAL_WITH_CLIENT = frozenset({"kubectl", "oc"})
# Global options of the cluster tools that take the next word as their value
KUBE_VALUE_OPTIONS = frozenset(
    {
        "-n",
        "--namespace",
        "--context",
        "--kube-context",
        "--cluster",
        "--user",
        "-s",
        "--server",
        "--kube-apiserver",
        "--kube-token",
        "--kube-as-user",
        "--registry-config",
        "--repository-config",
        "--repository-cache",
        "--cache-dir",
        "-o",
        "--output",
    }
)
# A word that is only a variable, which may hold options
VARIABLE_WORD = re.compile(r"\$(?:\{[A-Za-z_][A-Za-z0-9_]*\}|[A-Za-z_][A-Za-z0-9_]*)")
# Options that make a local subcommand reach the cluster after all
CLUSTER_OPTIONS = frozenset({"--validate", "--is-upgrade", "--dry-run=server"})
# Bodies longer than this aren't read: they hold more than whitespace
MAX_BLANK_CHECK = 4096
STDIN_PATHS = frozenset({"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"})
TEMP_REASON = (
    "the shared temporary folder holds every session's and agent's scratch files: "
    "delete only the directory you created, by its full name (create it with "
    'mktemp -d "$TMPDIR/<task>-XXXX")'
)


def temp_root_pattern() -> re.Pattern[str]:
    """Get the pattern of a word that starts with the temporary folder.

    Returns:
        A pattern that matches the folder (as a variable, Claude Code's
        per-user folder, ``/tmp``, ``/private/tmp`` or the hook's own
        ``$TMPDIR``) at a word's start, followed by ``/`` or the word's end.
    """
    return _temp_root_pattern(os.environ.get("TMPDIR", "").rstrip("/"))


@functools.lru_cache(maxsize=8)
def _temp_root_pattern(own: str) -> re.Pattern[str]:
    """Build the pattern of ``temp_root_pattern`` for one value of ``$TMPDIR``.

    Args:
        own: The hook's ``$TMPDIR`` without trailing slashes.

    Returns:
        The compiled pattern.
    """
    names = [TEMP_VARIABLE]
    if own.startswith("/"):
        names.append(re.escape(own))
    names += TEMP_LITERALS
    return re.compile(rf"(?:{'|'.join(names)})(?=/|$)")


def is_temp_root(path: Path | None) -> bool:
    """Tell whether a directory is the temporary folder itself.

    Args:
        path: A directory, or None if unknown.

    Returns:
        Whether its real path is one of the temporary folders.
    """
    if path is None:
        return False
    real = os.path.realpath(path)
    return any(temp_root_pattern().fullmatch(p) for p in {str(path), real})


def is_temp_root_word(word: str) -> bool:
    """Tell whether a word names the temporary folder itself (``cd $TMPDIR``).

    Args:
        word: The word, with quotes removed.

    Returns:
        Whether it is the folder, with or without slashes and ``.`` parts.
    """
    m = temp_root_pattern().match(word)
    return m is not None and not [p for p in word[m.end() :].split("/") if p not in ("", ".")]


def shared_target(word: str, in_root: bool, cwd: Path | None = None) -> bool:
    """Tell whether deleting a word would hit the shared temporary folder as a whole.

    Args:
        word: A path, with quotes removed.
        in_root: Whether the command runs in the temporary folder itself,
            so that a relative path starts there.
        cwd: The command's directory, if known: a relative path counts from
            there (``../*`` in a folder below the temporary one).

    Returns:
        True for the folder itself (``$TMPDIR``, ``/tmp/``), its parent and
        a glob or brace expansion directly in it (``$TMPDIR/tmp*``,
        ``/tmp/claude-*``, ``*`` in the folder); False for a named entry
        (``$TMPDIR/review-97-x1y2``, also with globs below it) and paths
        elsewhere.
    """
    relative = not word.startswith(("/", "~", "$", "`"))
    if relative and cwd is not None:
        word = f"{cwd}/{word}"
    if word.startswith("/"):
        # /tmp/claude-1000/a/../../claude-1000 is the per-user folder itself
        word = posixpath.normpath(word)
    m = temp_root_pattern().match(word)
    if m:
        rest = word[m.end() :]
    elif in_root and relative:
        rest = "/" + word
    else:
        return False
    # $TMPDIR/x/.. is the folder itself
    parts = [p for p in posixpath.normpath("/" + rest).split("/") if p]
    if not parts:
        return True
    first = parts[0]
    # A brace expansion of names (/tmp/{a,b}.json) names entries, unless an
    # alternative is empty ($TMPDIR/{a,}, which expands to the folder too)
    braces = BRACE_EXPANSION.findall(first)
    empty = any(re.search(r"\{,|,,|,\}", b) for b in braces)
    return empty or bool(GLOB_CHARS & set(first))


def rm_targets(args: list[str]) -> list[str]:
    """List what an ``rm`` deletes.

    Args:
        args: The arguments after ``rm``.

    Returns:
        The words that aren't options (all of them after ``--``).
    """
    targets: list[str] = []
    for i, arg in enumerate(args):
        if arg == "--":
            return targets + args[i + 1 :]
        if not arg.startswith("-") or arg == "-":
            targets.append(arg)
    return targets


def find_deletion_roots(args: list[str]) -> list[str]:
    """List the start points of a ``find`` that deletes what it finds.

    Args:
        args: The arguments after ``find``.

    Returns:
        The start points if the expression has ``-delete`` or runs ``rm``
        (``-exec``, ``-execdir``, ``-ok``, ``-okdir``), else nothing.
    """
    i = 0
    while i < len(args) and (args[i] in FIND_LEADING or args[i].startswith("-O")):
        i += 1
    roots: list[str] = []
    while i < len(args) and not args[i].startswith(("-", "(", "!")):
        roots.append(args[i])
        i += 1
    expression = args[i:]
    deletes = "-delete" in expression or any(
        word in FIND_EXEC and os.path.basename(after) == "rm"
        for word, after in itertools.pairwise(expression)
    )
    return roots if deletes else []


def temp_denial(
    name: str, args: list[str], in_root: bool, piped: bool, xargs: str, cwd: Path | None = None
) -> str | None:
    """Check a deleting command against the shared temporary folder.

    Args:
        name: The command's name (``rm``, ``find``, ...).
        args: Its arguments.
        in_root: Whether it runs in the temporary folder itself.
        piped: Whether an earlier command of its pipeline names the folder
            itself or a glob in it (``ls -d $TMPDIR/tmp* | xargs rm``).
        xargs: The word that stands for the input of ``xargs``.
        cwd: The command's directory, if known.

    Returns:
        The reason for a denial, or None.
    """
    if name == "rm":
        targets = rm_targets(args)
        hits = [t for t in targets if shared_target(t, in_root, cwd)]
        if not hits and piped and any(xargs in t for t in targets):
            hits = [f"{xargs} (from a pipeline that names the folder)"]
        if hits:
            return f"rm {hits[0]}: {TEMP_REASON}"
    if name == "find":
        hits = [r for r in find_deletion_roots(args) if shared_target(r, in_root, cwd)]
        if hits:
            return f"find {hits[0]} that deletes: {TEMP_REASON}"
    return None


def kube_denial(name: str, args: list[str], prefixed: bool) -> str | None:
    """Check a cluster tool in a subagent session for a kubeconfig of its own.

    Args:
        name: The command's name.
        args: Its arguments.
        prefixed: Whether ``KUBECONFIG`` is set to a non-empty value for it
            (a prefix, ``env KUBECONFIG=...`` or an export earlier in the
            line).

    Returns:
        The reason for a denial, or None.
    """
    if name not in KUBE_TOOLS or prefixed or local_call(name, args):
        return None
    if args and VARIABLE_WORD.fullmatch(args[0]):
        # Options in a variable (K="--kubeconfig f -n ns"; oc $K get pods)
        return None
    options = ("--kubeconfig", "--kube-config") if name == "helm" else ("--kubeconfig",)
    for i, arg in enumerate(args):
        option, eq, value = arg.partition("=")
        if option in options and (value if eq else "".join(args[i + 1 : i + 2])):
            return None
    return (
        f"{name} without a kubeconfig of its own: each Bash call starts a new shell, so it "
        "would use the user's default kubeconfig; add KUBECONFIG=<clone>/.kubeconfig before "
        f"{name} (or pass --kubeconfig <file>) in every command that can reach a cluster"
    )


def local_call(name: str, args: list[str]) -> bool:
    """Tell whether a cluster tool's call stays local (never reads the kubeconfig).

    Args:
        name: The tool.
        args: Its arguments.

    Returns:
        True for help (``-h``, ``--help``, no subcommand), the subcommands of
        ``LOCAL_SUBCOMMANDS`` without an option that reaches the cluster
        (``helm template --validate``), and ``kubectl|oc version --client``.
    """
    if "-h" in args or "--help" in args:
        return True
    if CLUSTER_OPTIONS & set(args):
        return False
    words: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in KUBE_VALUE_OPTIONS:
            # Its value isn't the subcommand (helm -n tesk template ...)
            skip = True
        elif not arg.startswith("-"):
            words.append(arg)
    if not words:
        # The bare tool prints its usage
        return True
    sub = words[0]
    if sub == "version" and name in LOCAL_WITH_CLIENT:
        return any(a == "--client" or a.startswith("--client=t") for a in args)
    return sub in LOCAL_SUBCOMMANDS[name]


def names_file(word: str, target: str, cwd: Path | None) -> bool:
    """Tell whether a word of the line names a file, also as an option's value.

    Args:
        word: A word (``b.md``, ``./b.md``, ``--out=b.md``, ``body=@b.md``).
        target: The file's absolute path.
        cwd: The command's directory, for relative words.

    Returns:
        Whether the word, or its value after ``=`` (and ``@``), is the file.
    """
    for value in (word, word.partition("=")[2].removeprefix("@")):
        if not value or "$" in value:
            continue
        name = os.path.expanduser(value)
        if not os.path.isabs(name) and cwd is not None:
            name = str(cwd / name)
        if os.path.normpath(name) == os.path.normpath(target):
            return True
    return False


def body_file_denial(what: str, path: str, cwd: Path | None, line: Sequence[str]) -> str | None:
    """Check a body file that a ``gh`` write sends.

    Args:
        what: The call, e.g. ``gh issue edit``.
        path: The file as written.
        cwd: The command's working directory, or None if unknown.
        line: The words of the whole command line: a file named again as a
            word of its own (written by an earlier command, ``> body.md``)
            isn't checked.

    Returns:
        The reason for a denial if the file is missing, not a regular file,
        empty or only whitespace; None for stdin, a path the gate can't
        expand, a file it may not read and a file the line names more than
        once. A short body (``@dependabot rebase``) passes.
    """
    unclear = "$" in path or "`" in path or GLOB_CHARS & set(path)
    if not path or path in STDIN_PATHS or unclear:
        return None
    name = os.path.expanduser(path)
    if not os.path.isabs(name):
        if cwd is None:
            return None
        name = str(cwd / name)
    if sum(names_file(w, name, cwd) for w in line) > 1:
        return None
    file = Path(name)
    try:
        size = file.stat().st_size if file.is_file() else None
        blank = size is not None and size <= MAX_BLANK_CHECK and not file.read_bytes().strip()
    except OSError:
        # Unreadable here (a folder without access): the gate can't tell
        return None
    if size is None:
        problem = "missing" if not os.path.lexists(name) else "not a regular file"
    elif blank:
        problem = "empty" if size == 0 else "only whitespace"
    else:
        return None
    return (
        f"{what} with the body file {path}: the file is {problem}; check the step that "
        "wrote it (a gh read inside the sandbox has no login and leaves an empty file), "
        "then write the body again"
    )
