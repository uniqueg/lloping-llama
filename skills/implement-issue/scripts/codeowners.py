#!/usr/bin/env python3
r"""Print the CODEOWNERS entries that cover the files changed since a base ref.

Usage: codeowners.py BASE   (e.g. origin/main; run inside the repository)

Reads CODEOWNERS from BASE (GitHub uses the base branch's file), from the first of
`.github/CODEOWNERS`, `CODEOWNERS` and `docs/CODEOWNERS`. Matching follows GitHub's rules:
gitignore-style patterns, the last matching line wins, `dir/*` matches direct children only, and
a pattern without owners leaves its paths without an owner. Not supported: escaped `\#` and
`\ ` in patterns, and `[...]` character ranges.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass

LOCATIONS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
USAGE = "usage: codeowners.py BASE   (e.g. origin/main; run inside the repository)"


@dataclass(frozen=True)
class Rule:
    """One CODEOWNERS line.

    Attributes:
        regex: The compiled pattern.
        pattern: The pattern as written.
        owners: The owners; empty if the line removes ownership.
    """

    regex: re.Pattern[str]
    pattern: str
    owners: tuple[str, ...]


def git(*args: str) -> subprocess.CompletedProcess[str]:
    """Run git in the current directory.

    Args:
        *args: The git arguments.

    Returns:
        The completed process, with text output captured.
    """
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False)


def to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a CODEOWNERS pattern into a regular expression for repository paths.

    Args:
        pattern: The pattern, e.g. `/docs/`, `*.py` or `src/**/test_*`.

    Returns:
        A regular expression that matches the paths the pattern covers.
    """
    children_only = pattern.endswith("/*")
    dir_only = pattern.endswith("/")
    body = pattern.strip("/")
    anchored = pattern.startswith("/") or "/" in body
    out, i = "", 0
    while i < len(body):
        if body.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif body.startswith("**", i):
            out, i = out + ".*", i + 2
        elif body[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif body[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(body[i]), i + 1
    prefix = "^" if anchored else "^(?:.*/)?"
    if dir_only:
        suffix = "/.*$"
    elif children_only:
        suffix = "$"  # GitHub: `docs/*` doesn't match docs/sub/file, `/*` only root files
    else:
        suffix = "(?:/.*)?$"
    return re.compile(prefix + out + suffix)


def parse(text: str) -> list[Rule]:
    """Parse a CODEOWNERS file.

    Args:
        text: The file's content.

    Returns:
        The rules, in file order.
    """
    rules = []
    for raw in text.splitlines():
        line = re.split(r"\s#", raw, maxsplit=1)[0].strip()
        if line and not line.startswith("#"):
            pattern, *owners = line.split()
            rules.append(Rule(to_regex(pattern), pattern, tuple(owners)))
    return rules


def owner_of(rules: list[Rule], path: str) -> Rule | None:
    """Find the rule that decides a path's owners.

    Args:
        rules: The rules, in file order.
        path: A repository path.

    Returns:
        The last matching rule, or None if no rule matches.
    """
    return next((r for r in reversed(rules) if r.regex.match(path)), None)


def main(argv: list[str] | None = None) -> int:
    """Print the owners of the paths changed between BASE and HEAD.

    Args:
        argv: The command-line arguments without the program name; defaults to `sys.argv[1:]`.

    Returns:
        The exit status: 0 on success, 2 on a usage error, 1 if git fails.
    """
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(USAGE, file=sys.stderr)
        return 2
    base = args[0]
    if git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").returncode != 0:
        print(f"{base} is not a commit in this repository", file=sys.stderr)
        return 1
    for loc in LOCATIONS:
        shown = git("show", f"{base}:{loc}")
        if shown.returncode == 0:
            break
    else:
        print(f"No CODEOWNERS file on {base} (checked {', '.join(LOCATIONS)}).")
        return 0
    rules = parse(shown.stdout)
    # --no-renames: a moved file counts at its old path too, as on GitHub
    diff = git("diff", "--name-only", "--no-renames", "-z", f"{base}...HEAD")
    if diff.returncode != 0:
        print(diff.stderr.strip(), file=sys.stderr)
        return 1
    everyone: set[str] = set()
    print(f"CODEOWNERS ({base}:{loc}) for changed paths:")
    for path in filter(None, diff.stdout.split("\0")):
        rule = owner_of(rules, path)
        if rule and rule.owners:
            everyone.update(rule.owners)
            print(f"  {path}: {' '.join(rule.owners)}   [{rule.pattern}]")
        else:
            print(f"  {path}: (no owner)")
    print("Owners to expect as reviewers: " + (" ".join(sorted(everyone)) or "none"))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
