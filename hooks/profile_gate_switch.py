"""Branch changers of the profile gate: commands that may change which branch a push updates.

Part of the profile gate (``profile_gate.py``): a push of the current branch
asks only after a command of the line that may switch the branch, move one
or change push settings (``may_switch``), where that command runs before or
alongside the push (``branch_doubt``). Imports the gate's ``Shell`` for type
checking only, never at runtime.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from profile_gate_common import (
    BODY_RUNNERS,
    GIT_BUILTINS,
    GIT_VALUE_OPTIONS,
    SHELLS,
    command_name,
)

if TYPE_CHECKING:
    from profile_gate import Shell

# git commands that may switch the current branch, move a branch or change
# where a push goes (see ``may_switch``); checkout, config and fetch count in
# some forms only. Commands that move the current branch's tip (reset, pull,
# merge, stash, am, cherry-pick) don't change which branch a push updates
BRANCH_CHANGING_GIT = frozenset(
    {"bisect", "rebase", "switch", "symbolic-ref", "update-ref", "worktree"}
)
# git config forms that only read, and the keys that decide where a push goes
READING_CONFIG = frozenset(
    {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l", "get", "list"}
)
PUSH_CONFIG_KEYS = ("push.", "branch.", "remote.", "url.", "include", "alias.")
CONFIG_VALUE_OPTIONS = frozenset(
    {"-f", "--file", "--blob", "--type", "--default", "--comment", "--value"}
)
# git fetch options that take a value as the next word
FETCH_VALUE_OPTIONS = frozenset(
    {
        "--depth",
        "--deepen",
        "--shallow-since",
        "--shallow-exclude",
        "--upload-pack",
        "-j",
        "--jobs",
        "--refmap",
        "-o",
        "--server-option",
        "--negotiation-tip",
        "--filter",
    }
)
# git branch options that move, copy, force, delete or track a branch
BRANCH_CHANGING_OPTIONS = frozenset(
    {"--move", "--copy", "--force", "--delete", "--track", "--set-upstream-to", "--unset-upstream"}
)
BRANCH_CHANGING_FLAGS = frozenset("mMcCfdDtu")
# git branch options that list branches, and those whose value is a commit or a pattern
BRANCH_LISTING_OPTIONS = frozenset({"-l", "--list", "-a", "--all", "-r", "--remotes"})
BRANCH_VALUE_OPTIONS = frozenset(
    {"--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--sort", "--format"}
)
# git remote forms that only read
READING_REMOTE = frozenset({"-v", "--verbose", "show", "get-url"})
# Commands that run code the gate doesn't read, which may do anything
OPAQUE_RUNNERS = SHELLS | BODY_RUNNERS | {"perl", "ruby", "node", "make"}
# gh and glab commands that check out a branch; pr co is gh's alias, and co
# one that both tools set up by default
CHECKOUT_COMMANDS = frozenset({("pr", "checkout"), ("pr", "co"), ("mr", "checkout")})
# A path into a repository's .git directory
GIT_DIR_PATH = re.compile(r"(?:^|/)\.git(?:/|$)")


def branch_doubt(shell: Shell) -> bool:
    """Tell whether a command of the line may switch the branch before a gated one reads it.

    Args:
        shell: The shell state.

    Returns:
        Whether another command runs before or alongside the gated one
        (``Shell.compound``), and a command checked before it may switch the
        branch or change push settings, or one anywhere in the line may and
        the gated one may run after or alongside it (``Shell.later``).
    """
    return shell.compound and (
        shell.switched
        or (shell.line_switches and shell.later)
        or (shell.any_switches and shell.anywhere)
    )


def may_switch(words: Sequence[str]) -> bool:
    """Tell whether a command may switch the branch, move one or change push settings.

    Counted: the git commands in ``BRANCH_CHANGING_GIT``; ``git checkout``
    without a ``--`` file part; ``git config`` that may write a key in
    ``PUSH_CONFIG_KEYS`` (not its reading forms, ``READING_CONFIG``);
    ``git fetch`` with a refspec that names a local destination
    (``main:main``); ``git branch``
    with a branch name or an option that moves, copies, forces, deletes or
    tracks one; ``git remote`` except its reading forms; a git subcommand
    that isn't built in (an alias) or isn't expanded; ``gh pr checkout``
    and ``glab mr checkout``, also as ``co``; commands that run code the gate doesn't read
    (shells, ``eval``, ``source``, interpreters, ``make``, a script named
    by its path, a command word that isn't expanded); and a command other
    than git with a word that names a path into ``.git`` (``cp x
    .git/config``; git itself only reads such paths, e.g. ``git commit -F
    .git/msg``). Not counted: everything else,
    e.g. ``cd``, ``sleep``, pipes to ``tail`` or ``grep``, ``git add``,
    ``commit``, ``log``, ``diff``, ``reset``, ``pull``, ``merge`` and
    ``stash``, and runners such as ``uv run`` or ``npm run``.

    Args:
        words: The command's words, wrappers stripped and expanded as far as
            the gate can.

    Returns:
        Whether it may do so.
    """
    if not words:
        return False
    word = words[0]
    name = command_name(word)
    if name != "git" and any(GIT_DIR_PATH.search(w) for w in words):
        return True
    if "$" in word or "`" in word or name in OPAQUE_RUNNERS or name.startswith("python"):
        return True
    if name in ("gh", "glab"):
        return tuple(words[1:3]) in CHECKOUT_COMMANDS or words[1:2] == ["co"]
    if name != "git":
        return "/" in word
    i = 1
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in GIT_VALUE_OPTIONS else 1
    if i >= len(words):
        return False
    sub, args = words[i], words[i + 1 :]
    if sub == "branch":
        return branch_may_switch(args)
    if sub == "remote":
        return bool(args) and args[0] not in READING_REMOTE
    if sub == "checkout":
        # A file part restores files: it needs a word after --
        return "--" not in args[:-1]
    if sub == "config":
        return config_may_switch(args)
    if sub == "fetch":
        return fetch_may_switch(args)
    return sub in BRANCH_CHANGING_GIT or sub not in GIT_BUILTINS or "$" in sub


def branch_may_switch(args: Sequence[str]) -> bool:
    """Tell whether ``git branch`` may create, move, delete or track a branch.

    Args:
        args: The arguments after ``branch``.

    Returns:
        True for a branch name (not the value of an option such as
        ``--contains``, ``BRANCH_VALUE_OPTIONS``) or an option that moves,
        copies, forces, deletes or tracks one; False for the listing forms
        (``BRANCH_LISTING_OPTIONS``) without such an option.
    """
    listing = bool(BRANCH_LISTING_OPTIONS & set(args))
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in BRANCH_VALUE_OPTIONS:
            i += 2
            continue
        if arg.partition("=")[0] in BRANCH_CHANGING_OPTIONS or (
            arg.startswith("-")
            and not arg.startswith("--")
            and not BRANCH_CHANGING_FLAGS.isdisjoint(arg[1:])
        ):
            return True
        if not arg.startswith("-") and not listing:
            return True
        i += 1
    return False


def config_may_switch(args: Sequence[str]) -> bool:
    """Tell whether ``git config`` may write a key that decides where a push goes.

    Args:
        args: The arguments after ``config``.

    Returns:
        False for the reading forms (``READING_CONFIG``); True for
        ``--edit`` and for a key in ``PUSH_CONFIG_KEYS`` (any case);
        False otherwise.
    """
    if READING_CONFIG & set(args):
        return False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-e", "--edit"):
            return True
        if arg in CONFIG_VALUE_OPTIONS:
            i += 2
            continue
        if not arg.startswith("-") and arg.lower().startswith(PUSH_CONFIG_KEYS):
            return True
        i += 1
    return False


def fetch_may_switch(args: Sequence[str]) -> bool:
    """Tell whether ``git fetch`` may update a local branch.

    Args:
        args: The arguments after ``fetch``.

    Returns:
        Whether a refspec after the remote names a destination
        (``main:main``, ``+refs/heads/x:refs/heads/x``).
    """
    positionals: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in FETCH_VALUE_OPTIONS:
            i += 2
            continue
        if not arg.startswith("-"):
            positionals.append(arg)
        i += 1
    return any(":" in refspec.lstrip("+") for refspec in positionals[1:])
