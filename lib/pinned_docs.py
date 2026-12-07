"""Find places in other repositories that pin a product, and check them against a release.

Run as ``pinned-docs`` (``bin/pinned-docs``) by the pre-release review and the contract
reviewer. It reads local clones only: the caller fetches them (read-only ``gh repo clone``)
and finds tracking issues and PRs (``gh search issues``); this module touches no network.

Usage::

    pinned-docs --release 0.7.0 --name example-service [--name example-org/example-service]
        [--tracked example-org/docs=<issue or PR URL>] example-org/docs=<clone> ...

Prints one tab-separated line per pinned place: status, repository, ``path:line``, pinned
version, note. Status is ``BLOCKING`` (older than the release, no docs issue or PR for the
repository), ``TRACKED`` (older, with one), ``CURRENT`` (the release, or a prefix of it such
as ``0.7`` for ``0.7.3``) or ``AHEAD``; a clone without pins gets one ``NONE`` line. Exits
with 1 if a place is blocking, 2 on usage errors, 0 otherwise.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

#: Files larger than this are skipped (generated or vendored content).
MAX_BYTES = 1_000_000
#: Lines after a product mention that may hold its version (e.g. a Helm ``tag:``).
WINDOW = 3
#: Directories never scanned.
SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "site", "build", "dist"})
#: File name stems that record history rather than pin a version.
HISTORY_STEMS = frozenset({"changelog", "changes", "history", "news", "release-notes"})

VERSION = r"v?(?P<version>\d+(?:\.\d+){1,2}(?:-[0-9A-Za-z][0-9A-Za-z.-]*)?)"
VERSION_RE = re.compile(rf"(?<![\w.]){VERSION}")
KEY_RE = re.compile(
    rf"^\s*-?\s*[\"']?(?:tag|version|appVersion|targetRevision|ref)[\"']?\s*[:=]\s*[\"']?{VERSION}"
)
RELEASE_RE = re.compile(rf"^{VERSION}$")


def name_pattern(names: Sequence[str]) -> re.Pattern[str]:
    """Build the pattern of a product mention.

    A name counts only as a whole word: ``example-service`` matches in
    ``example-org/example-service:0.1.0`` but not in ``example-service-ui`` or
    ``py-example-service``.

    Args:
        names: Repository, image and chart names of the product.

    Returns:
        The compiled pattern, case-insensitive.
    """
    alternatives = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(rf"(?<![\w.-])(?:{alternatives})(?![\w]|-[A-Za-z])", re.IGNORECASE)


def _identifiers(pre: str) -> list[tuple[int, int | str]]:
    """Split a SemVer pre-release into comparable identifiers.

    Args:
        pre: The pre-release part, without the leading hyphen.

    Returns:
        One key per identifier; numeric identifiers sort before alphanumeric ones.
    """
    return [(0, int(p)) if p.isdigit() else (1, p) for p in pre.split(".")]


def compare(pinned: str, release: str) -> str:
    """Classify a pinned version against a release by SemVer precedence.

    A version with fewer parts covers every version it is a prefix of (``0.7`` covers
    ``0.7.3``, and a release ``0.7`` covers a pin ``0.7.1``).

    Args:
        pinned: The pinned version, with or without a leading ``v``.
        release: The release version, with or without a leading ``v``.

    Returns:
        ``outdated``, ``current`` or ``ahead``.
    """
    p_core, _, p_pre = pinned.lstrip("v").partition("-")
    r_core, _, r_pre = release.lstrip("v").partition("-")
    p_nums = [int(x) for x in p_core.split(".")]
    r_nums = [int(x) for x in r_core.split(".")]
    n = min(len(p_nums), len(r_nums))
    if len(p_nums) != len(r_nums) and p_nums[:n] == r_nums[:n]:
        return "current"
    p_key = (p_nums + [0] * 3)[:3]
    r_key = (r_nums + [0] * 3)[:3]
    if p_key != r_key:
        return "outdated" if p_key < r_key else "ahead"
    if p_pre == r_pre:
        return "current"
    if not p_pre or not r_pre:
        return "ahead" if not p_pre else "outdated"
    return "outdated" if _identifiers(p_pre) < _identifiers(r_pre) else "ahead"


def text_files(root: Path) -> Iterator[Path]:
    """List the text files of a clone that may pin a version.

    Skips version-control and build directories, symbolic links (they may point outside the
    clone), history files (changelogs, release notes), large files and binary files.

    Args:
        root: The clone's directory.

    Yields:
        The files, in sorted order.
    """
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]) or path.is_symlink():
            continue
        if not path.is_file():
            continue
        if path.stem.lower() in HISTORY_STEMS or path.stat().st_size > MAX_BYTES:
            continue
        data = path.read_bytes()
        if b"\x00" not in data:
            yield path


def pins(text: str, names: re.Pattern[str]) -> Iterator[tuple[int, str, str]]:
    """Find the versions pinned for the product in a text.

    A pin is the first version after a product mention on the same line, or else a
    ``tag:``, ``version:``, ``appVersion:``, ``targetRevision:`` or ``ref:`` key with a
    version in the next lines (e.g. Helm values under an image's ``repository:``).

    Args:
        text: The file's text.
        names: The pattern of a product mention.

    Yields:
        Line number (1-based) of the version, the version without a leading ``v``, and the
        stripped line.
    """
    lines = text.splitlines()
    for i, line in enumerate(lines):
        mention = names.search(line)
        if not mention:
            continue
        same = VERSION_RE.search(line, mention.end())
        if same:
            yield i + 1, same["version"].rstrip(".-"), line.strip()
            continue
        for j in range(i + 1, min(i + 1 + WINDOW, len(lines))):
            key = KEY_RE.search(lines[j])
            if key:
                yield j + 1, key["version"].rstrip(".-"), lines[j].strip()
                break


def _pairs(values: Sequence[str], what: str, parser: argparse.ArgumentParser) -> dict[str, str]:
    """Split ``key=value`` arguments.

    Args:
        values: The arguments.
        what: What the arguments are, for the error message.
        parser: The parser that reports errors.

    Returns:
        The pairs, in argument order.
    """
    pairs: dict[str, str] = {}
    for value in values:
        key, sep, rest = value.partition("=")
        if not sep or not key or not rest:
            parser.error(f"{what} must be <owner>/<repo>=<value>: {value!r}")
        pairs[key] = rest
    return pairs


def main(argv: Sequence[str] | None = None, out: Callable[[str], None] = print) -> int:
    """Scan clones for pinned versions of a product and print one line per place.

    Args:
        argv: Command-line arguments (default: ``sys.argv[1:]``).
        out: Function that prints one output line.

    Returns:
        1 if a place is blocking, 0 otherwise (usage errors exit with 2).
    """
    parser = argparse.ArgumentParser(prog="pinned-docs", description=__doc__.splitlines()[0])
    parser.add_argument("--release", required=True, help="the release version, e.g. 0.7.0")
    parser.add_argument(
        "--name",
        action="append",
        required=True,
        help="a repository, image or chart name of the product (repeatable)",
    )
    parser.add_argument(
        "--tracked",
        action="append",
        default=[],
        metavar="OWNER/REPO=URL",
        help="a docs issue or PR that covers the repository's outdated places (repeatable)",
    )
    parser.add_argument("clones", nargs="+", metavar="OWNER/REPO=DIR", help="a local clone")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    if not RELEASE_RE.match(args.release):
        parser.error(f"--release is not a version: {args.release!r}")
    tracked = _pairs(args.tracked, "--tracked", parser)
    clones = _pairs(args.clones, "a clone", parser)
    for repo, directory in clones.items():
        if not Path(directory).is_dir():
            parser.error(f"clone of {repo} not found: {directory}")

    names = name_pattern(args.name)
    blocking = False
    for repo, directory in clones.items():
        root = Path(directory)
        found = False
        for path in text_files(root):
            text = path.read_text(errors="replace")
            for line_no, version, line in pins(text, names):
                found = True
                status = compare(version, args.release).upper()
                note = line
                if status == "OUTDATED" and repo in tracked:
                    status, note = "TRACKED", f"tracked by {tracked[repo]}: {line}"
                elif status == "OUTDATED":
                    status, blocking = "BLOCKING", True
                rel = path.relative_to(root).as_posix()
                out(f"{status}\t{repo}\t{rel}:{line_no}\t{version}\t{note}")
        if not found:
            out(f"NONE\t{repo}\t-\t-\tno pinned version of the product found")
    return 1 if blocking else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
