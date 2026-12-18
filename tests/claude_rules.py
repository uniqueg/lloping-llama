"""A model of Claude Code's matching of Bash permission rules, for tests and tools.

Claude Code's documented matching (https://code.claude.com/docs/en/permissions):
in a Bash rule, ``*`` matches any text, spaces included; a trailing `` *``
that is the rule's only wildcard also matches the bare command; ``:*`` at the
end means the same as `` *``; deny and ask rules apply to every subcommand of
a compound command and match past leading variable assignments. Used by
``test_settings_example.py`` and ``replay_profile_gate.py``.
"""

from __future__ import annotations

import re

_REDIRECT_FD = re.compile(r"\d*>&\d+")
_SEPARATORS = re.compile(r"\s*(?:&&|\|\||\|&|;|\||&|\n)\s*")
_ASSIGNMENT = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+")


def bash_matches(pattern: str, command: str) -> bool:
    """Tell whether a Bash rule pattern matches one simple command.

    Args:
        pattern: The text inside ``Bash(...)``.
        command: A command without shell operators.

    Returns:
        Whether the pattern matches the whole command.
    """
    if pattern.endswith(":*"):
        pattern = pattern[:-2] + " *"
    regex = ".*".join(re.escape(part) for part in pattern.split("*"))
    if re.fullmatch(regex, command, flags=re.DOTALL):
        return True
    bare = pattern.count("*") == 1 and pattern.endswith(" *")
    return bare and command == pattern[:-2]


def subcommands(command: str) -> list[str]:
    """Split a command line into its subcommands, without leading assignments.

    Args:
        command: A command line, possibly with ``&&``, ``|``, ``;`` and so on.

    Returns:
        The non-empty subcommands.
    """
    parts = _SEPARATORS.split(_REDIRECT_FD.sub("", command))
    return [_ASSIGNMENT.sub("", p.strip()) for p in parts if p.strip()]
