"""Names that the profile gate and its parts share.

Part of the profile gate (``profile_gate.py``): the error it raises, the kinds
of gated actions, and the command and git vocabulary that the gate and its
other modules (``profile_gate_api``, ``profile_gate_switch``) read commands
with. Imports nothing from the gate, so that every part can import it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Literal

# The kinds of gated actions
Kind = Literal["push", "merge"]
# Shell programs
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish"})
# A shell variable name
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Global git options that take a value as the next word
GIT_VALUE_OPTIONS = frozenset(
    {
        "-C",
        "-c",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--config-env",
        "--super-prefix",
        "--attr-source",
    }
)
# Built-in git commands (git doesn't let aliases override them); anything else
# may be an alias and is looked up. Only an optimisation: a missing name costs
# one `git config` call
GIT_BUILTINS = frozenset(
    [
        "add",
        "am",
        "apply",
        "archive",
        "bisect",
        "blame",
        "branch",
        "bundle",
        "cat-file",
        "checkout",
        "cherry-pick",
        "clean",
        "clone",
        "commit",
        "config",
        "describe",
        "diff",
        "fetch",
        "format-patch",
        "fsck",
        "gc",
        "grep",
        "help",
        "init",
        "log",
        "ls-files",
        "ls-remote",
        "ls-tree",
        "merge",
        "merge-base",
        "mv",
        "notes",
        "pull",
        "push",
        "range-diff",
        "rebase",
        "reflog",
        "remote",
        "repack",
        "replace",
        "reset",
        "restore",
        "rev-list",
        "rev-parse",
        "revert",
        "rm",
        "shortlog",
        "show",
        "show-ref",
        "sparse-checkout",
        "stash",
        "status",
        "submodule",
        "switch",
        "symbolic-ref",
        "tag",
        "update-index",
        "update-ref",
        "version",
        "worktree",
    ]
)
# Commands that run a here-document's body as shell code; xargs, a wrapper, is
# checked separately in profile_gate.body_is_code
BODY_RUNNERS = frozenset({"source", ".", "eval"})

# A word that split_heredocs puts before each comment, so that command_list
# can tell a comment from a quoted word that starts with # ('#1'); a NUL word
# in the command itself also starts one, which only makes the gate stricter
COMMENT = "\x00"


class GateError(Exception):
    """A gated action whose target or profile cannot be determined."""


def command_name(word: str) -> str:
    """Get the name of the command that a command's first word runs.

    Args:
        word: The word (``git``, ``/usr/bin/git``, ``git.exe``, zsh's
            ``=git``, which expands to git's path).

    Returns:
        The base name, without ``.exe`` and zsh's ``=``.
    """
    return os.path.basename(word.removeprefix("=")).removesuffix(".exe")


def option_values(options: Mapping[str, list[str]], *names: str) -> list[str]:
    """Collect the values of an option given under several names.

    Args:
        options: Output of ``profile_gate.split_cobra``.
        *names: The option's names, e.g. ``-R`` and ``--repo``.

    Returns:
        The values, by name in the given order.
    """
    return [value for name in names for value in options.get(name, [])]
