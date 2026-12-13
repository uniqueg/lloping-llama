"""Find places in an org's docs repositories that pin a product, and check them against a release.

Run as ``pinned-docs`` (``bin/pinned-docs``) by the pre-release review and the contract
reviewer, which follow the procedure that ``pinned-docs procedure`` prints
(``lib/pinned-docs.md``). The module touches no network: the caller clones the repositories
(without checkout) and looks for docs issues and PRs; ``scan`` reads the clones' files from
their git objects with local git commands.

Subcommands:

- ``repos <org> --for <product> --release <v>``: per repository listed in
  ``$LLOPING_LLAMA_OVERLAY/orgs/<org>/docs-repos.txt``, a ``REPO`` line with its clone
  directory, a ``RUN`` line with the clone command (shallow, without checkout), and a
  ``SEARCH`` line with the ``gh api search/issues`` call for its open docs issues
  and PRs; a ``NOT CHECKED`` line instead for a line that isn't ``<owner>/<repo>`` or a name
  that a ``gh api`` deny rule or a ``git`` ask or deny rule of the kit's settings example would
  match. Then a ``SCRATCH`` line: a fresh directory under ``$AGENT_CLONES``. Without the list,
  ``AGENT_CLONES`` or any usable repository, a ``NOT CHECKED`` line and exit 1.
- ``scan --release <v> --name <n>... [--tracked <owner>/<repo>=<url>...] <owner>/<repo>=<dir>...``:
  one tab-separated line per pinned place: status, repository, ``path:line``, pinned version,
  note. Status is ``BLOCKING`` (older than the release, no docs issue or PR for the
  repository), ``TRACKED`` (older, with one), ``CURRENT`` (the release, or a prefix of it such
  as ``0.7`` for ``0.7.3``) or ``AHEAD``; a clone without pins gets one ``NONE`` line. Exit 1
  if a line is ``BLOCKING``. That is advisory: the reviewer confirms each line in its file.
- ``procedure``: print the procedure.

Usage errors exit with 2.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path

#: Files larger than this are skipped (generated or vendored content).
MAX_BYTES = 1_000_000
#: Lines before or after a product mention that may hold its version (Helm ``tag:``).
WINDOW = 3
#: Longest text between a product name and its version on the same line.
MAX_GAP = 40
#: Directories never scanned: tooling, builds and pages that record history.
SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "site",
        "build",
        "dist",
        "blog",
        "news",
        "releases",
        "release-notes",
        "changelog",
        "changelogs",
    }
)
#: File name stems that record history rather than pin a version.
HISTORY_STEMS = frozenset({"changelog", "changes", "history", "news", "release-notes"})
#: Markdown and reStructuredText files, whose ``#`` lines are headings.
PROSE_SUFFIXES = frozenset({".md", ".markdown", ".rst"})
#: Words allowed between a product name and its version (``--version``, ``release``).
GAP_WORDS = frozenset({"version", "release", "tag", "chart", "image", "at"})
#: Words right before a product name that make the version history or a requirement.
HISTORY_RE = re.compile(
    r"\b(?:since|added in|deprecated in|removed in|changed in|requires?|required)\s*$",
    re.IGNORECASE,
)
#: Operators that make a version a constraint, not a pin.
CONSTRAINT_RE = re.compile(r"[<>^~]|!=")

VERSION = r"v?(?P<version>\d+(?:\.\d+){1,2}(?:-[0-9A-Za-z][0-9A-Za-z.-]*)?)"
VERSION_RE = re.compile(rf"(?<![\w.]){VERSION}")
KEY_RE = re.compile(
    rf"^\s*-?\s*[\"']?(?:tag|version|appVersion|targetRevision|ref)[\"']?\s*[:=]\s*[\"']?{VERSION}"
)
YAML_KEY_RE = re.compile(r"^\s*(?:-\s+)?[\"']?[\w.-]+[\"']?\s*:")
LIST_ITEM_RE = re.compile(r"^\s*-\s")
RELEASE_RE = re.compile(rf"^{VERSION}$")
ORG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*$")
NAME_RE = re.compile(r"^[A-Za-z0-9][\w.-]*$")
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[\w.-]+$")
PROCEDURE = Path(__file__).with_name("pinned-docs.md")
#: Words that the ``gh api`` deny rules of the kit's settings example match: a search call
#: with one of them in a name would be denied, so it isn't offered.
DENIED_RE = re.compile(
    r"merge|delete|protection|ruleset|collaborators|secrets|hooks|environments|force"
    r"|visibility|archived|/keys|_keys",
    re.IGNORECASE,
)
#: Patterns of the git ask and deny rules of the kit's settings example that a clone or
#: checkout command could match through a repository name or path (case-sensitive, like
#: the rules).
GIT_RULES_RE = re.compile(
    r"--u|--co|--te|--ref|--rec|--sep|--bun| -c| -u|-qc|-qu|-vc|-nc|ext::|\.\.|--git-dir"
    r"|--work-tree|--exec-path|--upload-pack|--receive-pack|sshCommand"
)
#: The clone: shallow and without checkout, so no file (``.env`` included) lands on disk;
#: ``scan`` reads HEAD's files from the git objects.
CLONE = "git clone git@github.com:{repo}.git {dir} --depth 1 -q --no-checkout"
#: Environment for the local git calls: never prompt, never fetch missing objects.
GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"}
SEARCH = 'gh api "search/issues?q=repo:{repo}+is:open+{product}+{release}" --jq ".items[].html_url"'


def name_pattern(names: Sequence[str]) -> re.Pattern[str]:
    """Build the pattern of a product mention.

    A name counts only as a whole word: ``example-service`` matches in
    ``example-org/example-service:0.1.0`` but not in ``example-service-ui``,
    ``py-example-service`` or ``example_service_version``.

    Args:
        names: Repository, image and chart names of the product.

    Returns:
        The compiled pattern, case-insensitive.
    """
    alternatives = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(rf"(?<![\w.-])(?:{alternatives})(?![\w]|-[A-Za-z])", re.IGNORECASE)


def keyed_pattern(names: Sequence[str]) -> re.Pattern[str]:
    """Build the pattern of a variable or key named after the product that holds its version.

    Matches ``EXAMPLE_SERVICE_VERSION=0.1.0``, ``example-service_tag: "0.1.0"``,
    ``example_service_image: registry.example.org/example-service:0.1.0`` and shell defaults
    such as ``${EXAMPLE_SERVICE_VERSION:-0.1.0}``.

    Args:
        names: Repository, image and chart names of the product.

    Returns:
        The compiled pattern, case-insensitive.
    """
    alternatives = "|".join(
        re.escape(n).replace(r"\-", "[-_]") for n in sorted(names, key=len, reverse=True)
    )
    return re.compile(
        rf"(?<![\w.-])(?:{alternatives})[-_](?:version|tag|image)[\"']?\s*(?::-|:=|[:=-])\s*[\"']?"
        rf"(?:[^\s\"':]+:)?{VERSION}",
        re.IGNORECASE,
    )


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


def _is_env(name: str) -> bool:
    """Tell whether a file name is a ``.env`` file, which may hold secrets and is never read.

    Args:
        name: The file name.

    Returns:
        True for ``.env`` and ``.env.*``, except ``.env.example``.
    """
    return name != ".env.example" and (name == ".env" or name.startswith(".env."))


def _skipped(rel: str) -> bool:
    """Tell whether a file is never scanned because of its path.

    Args:
        rel: The path relative to the clone, with ``/``.

    Returns:
        True for files in tooling, build or history directories, ``.env`` files and history
        files.
    """
    parts = rel.split("/")
    name = parts[-1]
    return (
        any(part.lower() in SKIP_DIRS for part in parts[:-1])
        or _is_env(name)
        or Path(name).stem.lower() in HISTORY_STEMS
    )


def git_files(root: Path) -> Iterator[tuple[str, str | None]]:
    """List the text files of HEAD in a clone's git objects, with their text.

    For clones made with ``--no-checkout``: reads ``git ls-tree`` and ``git cat-file --batch``
    locally (no network, no lazy fetch) and skips what ``text_files`` skips, plus symbolic
    links (mode 120000) and submodules.

    Args:
        root: The clone's directory.

    Yields:
        The path and the text (None if git can't read it), in sorted order; ``.git`` with None
        if git can't list the files.
    """
    env = {**os.environ, **GIT_ENV}
    try:
        listing = subprocess.run(
            ["git", "-C", str(root), "ls-tree", "-r", "-z", "-l", "--full-tree", "HEAD"],
            capture_output=True,
            check=True,
            env=env,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        yield ".git", None
        return
    wanted: list[tuple[str, str]] = []
    for entry in listing.split(b"\0"):
        meta, _, path = entry.partition(b"\t")
        fields = meta.split()
        if len(fields) != 4 or fields[1] != b"blob" or fields[0] == b"120000":
            continue
        rel = path.decode(errors="replace")
        too_big = fields[3].isdigit() and int(fields[3]) > MAX_BYTES
        if not _skipped(rel) and not too_big:
            wanted.append((rel, fields[2].decode()))
    wanted.sort()
    batch = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch"],
        input="".join(f"{sha}\n" for _, sha in wanted).encode(),
        capture_output=True,
        check=False,
        env=env,
    ).stdout
    pos = 0
    for rel, _ in wanted:
        end = batch.find(b"\n", pos)
        header = batch[pos:end].split() if end >= 0 else []
        if len(header) != 3:
            pos = end + 1
            yield rel, None
            continue
        size = int(header[2])
        data = batch[end + 1 : end + 1 + size]
        pos = end + 1 + size + 1
        if b"\0" not in data:
            yield rel, data.decode(errors="replace")


def text_files(root: Path) -> Iterator[tuple[str, str | None]]:
    """List the text files of a clone that may pin a version, with their text.

    Prunes tooling, build and history directories (``blog``, ``news``, ``releases`` ...) and
    skips symbolic links (they may point outside the clone), ``.env`` files (they may hold
    secrets), history files (changelogs, release notes), large files and binary files. Each
    file is read once.

    Args:
        root: The clone's directory.

    Yields:
        The path relative to the root (with ``/``) and the text (None if the file can't be
        read), in sorted order.
    """
    for directory, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS)
        for name in sorted(files):
            path = Path(directory, name)
            rel = path.relative_to(root).as_posix()
            if path.is_symlink() or _skipped(rel):
                continue
            try:
                if path.stat().st_size > MAX_BYTES:
                    continue
                data = path.read_bytes()
            except OSError:
                yield rel, None
                continue
            if b"\x00" not in data:
                yield rel, data.decode(errors="replace")


def _indent(line: str) -> int:
    """Measure a line's indentation, counting a list marker as indentation of its content.

    Args:
        line: The line.

    Returns:
        The column where the line's content starts.
    """
    stripped = line.lstrip()
    marker = re.match(r"-\s+", stripped)
    return len(line) - len(stripped) + (marker.end() if marker else 0)


def _inline(line: str, names: re.Pattern[str]) -> str | None:
    """Find the version pinned right after a product mention on a line.

    Takes the version nearest after a mention, if only connector words (``--version``,
    ``release``, ``:``) stand between them; skips constraints (``>=``, ``^``, ``~``) and
    mentions right after ``since``, ``added in``, ``requires`` and the like.

    Args:
        line: The line.
        names: The pattern of a product mention.

    Returns:
        The version, or None.
    """
    for mention in names.finditer(line):
        if HISTORY_RE.search(line[: mention.start()]):
            return None
        version = VERSION_RE.search(line, mention.end())
        if not version:
            return None
        gap = line[mention.end() : version.start()]
        if CONSTRAINT_RE.search(gap):
            return None
        words = {w.lower() for w in re.findall(r"[A-Za-z]{2,}", gap)}
        if len(gap) <= MAX_GAP and words <= GAP_WORDS:
            return version["version"]
    return None


def _nearby(
    lines: Sequence[str], i: int, step: int, names: re.Pattern[str]
) -> tuple[int, str] | None:
    """Find a version key next to a product mention, within the same block.

    Walks up to ``WINDOW`` lines in one direction and stops at a blank line, a line indented
    less than the mention, another product mention, or a list item (looking up, the item's
    own first line still counts).

    Args:
        lines: The file's lines.
        i: Index of the line with the mention.
        step: 1 to look below, -1 to look above.
        names: The pattern of a product mention.

    Returns:
        Index of the line with the version key and the version, or None.
    """
    indent = _indent(lines[i])
    for j in range(i + step, i + step * (WINDOW + 1), step):
        if not 0 <= j < len(lines):
            return None
        line = lines[j]
        if not line.strip() or _indent(line) < indent or names.search(line):
            return None
        item = LIST_ITEM_RE.match(line)
        if item and step > 0:
            return None
        key = KEY_RE.search(line)
        if key:
            return j, key["version"]
        if item:
            return None
    return None


def pins(
    text: str, names: re.Pattern[str], keyed: re.Pattern[str], prose: bool = False
) -> Iterator[tuple[int, str, str]]:
    """Find the versions pinned for the product in a text, at most one per line.

    A pin is a variable or key named after the product (``NAME_VERSION=``,
    ``name_tag:``), the nearest version after a product mention on the same line, or a
    ``tag:``, ``version:``, ``appVersion:``, ``targetRevision:`` or ``ref:`` key in the same
    block below a mention, or above a mention in a key (Helm values in any order).

    Args:
        text: The file's text.
        names: The pattern of a product mention.
        keyed: The pattern of a key named after the product.
        prose: Whether ``#`` lines are headings (Markdown), which are skipped.

    Yields:
        Line number (1-based) of the version, the version without a leading ``v``, and the
        stripped line.
    """
    lines = text.splitlines()
    seen: set[int] = set()
    for i, line in enumerate(lines):
        if prose and line.lstrip().startswith("#"):
            continue
        hit: tuple[int, str] | None = None
        key = keyed.search(line)
        if key:
            hit = i, key["version"]
        elif names.search(line):
            version = _inline(line, names)
            if version:
                hit = i, version
            else:
                hit = _nearby(lines, i, 1, names)
                if hit is None and YAML_KEY_RE.match(line):
                    hit = _nearby(lines, i, -1, names)
        if hit is not None and hit[0] not in seen:
            seen.add(hit[0])
            yield hit[0] + 1, hit[1].rstrip(".-"), lines[hit[0]].strip()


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


def _scan(
    args: argparse.Namespace, parser: argparse.ArgumentParser, out: Callable[[str], None]
) -> int:
    """Run the scan subcommand.

    Args:
        args: The parsed arguments.
        parser: The parser that reports errors.
        out: Function that prints one output line.

    Returns:
        1 if a place is blocking, 0 otherwise.
    """
    if not RELEASE_RE.match(args.release):
        parser.error(f"--release is not a version: {args.release!r}")
    tracked = _pairs(args.tracked, "--tracked", parser)
    clones = _pairs(args.clones, "a clone", parser)
    for repo, directory in clones.items():
        if not Path(directory).is_dir():
            parser.error(f"clone of {repo} not found: {directory}")

    names = name_pattern(args.name)
    keyed = keyed_pattern(args.name)
    blocking = False
    for repo, directory in clones.items():
        found = False
        root = Path(directory)
        files = git_files(root) if (root / ".git").exists() else text_files(root)
        for rel, text in files:
            if text is None:
                out(f"NOT CHECKED\t{repo}\t{rel}\tunreadable")
                continue
            prose = Path(rel).suffix.lower() in PROSE_SUFFIXES
            for line_no, version, line in pins(text, names, keyed, prose):
                found = True
                status = compare(version, args.release).upper()
                note = line
                if status == "OUTDATED" and repo in tracked:
                    status = "TRACKED"
                    note = f"tracked by {tracked[repo]} (check that it names the release): {line}"
                elif status == "OUTDATED":
                    status, blocking = "BLOCKING", True
                out(f"{status}\t{repo}\t{rel}:{line_no}\t{version}\t{note}")
        if not found:
            out(f"NONE\t{repo}\t-\t-\tno pinned version of the product found")
    return 1 if blocking else 0


def _repos(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
    out: Callable[[str], None],
    environ: Mapping[str, str],
) -> int:
    """Run the repos subcommand.

    Args:
        args: The parsed arguments.
        parser: The parser that reports errors.
        out: Function that prints one output line.
        environ: The environment.

    Returns:
        0 if the overlay lists docs repositories, 1 otherwise.
    """
    if not ORG_RE.match(args.org):
        parser.error(f"not an org name: {args.org!r}")
    if not NAME_RE.match(args.product):
        parser.error(f"not a product name: {args.product!r}")
    if not RELEASE_RE.match(args.release):
        parser.error(f"--release is not a version: {args.release!r}")
    release = args.release.lstrip("v")
    overlay = environ.get("LLOPING_LLAMA_OVERLAY")
    if not overlay:
        out("NOT CHECKED\tLLOPING_LLAMA_OVERLAY is not set, so the docs repositories are unknown")
        return 1
    listing = Path(overlay).expanduser() / "orgs" / args.org / "docs-repos.txt"
    if not listing.is_file():
        out(f"NOT CHECKED\tno docs-repos.txt for {args.org} in the overlay ({listing})")
        return 1
    clones = environ.get("AGENT_CLONES")
    if not clones:
        out("NOT CHECKED\tAGENT_CLONES not set, so there is no clone root (see docs/sweeper.md)")
        return 1
    scratch = Path(clones).expanduser() / f"pinned-{secrets.token_hex(3)}"
    usable = 0
    seen: set[str] = set()
    for raw in listing.read_text().splitlines():
        repo = raw.split("#", 1)[0].strip()
        if not repo or repo in seen:
            continue
        seen.add(repo)
        if not REPO_RE.match(repo):
            out(f"NOT CHECKED\t{raw.strip()}\tnot an <owner>/<repo>")
            continue
        clone = f"{scratch}/{repo}"
        command = CLONE.format(repo=repo, dir=clone)
        search = SEARCH.format(repo=repo, product=args.product, release=release)
        if GIT_RULES_RE.search(command):
            out(f"NOT CHECKED\t{repo}\tname triggers a rule of git")
        elif DENIED_RE.search(search):
            out(f"NOT CHECKED\t{repo}\tname triggers a rule of gh api")
        else:
            usable += 1
            out(f"REPO\t{repo}\t{clone}")
            out(f"RUN\t{repo}\t{command}")
            out(f"SEARCH\t{repo}\t{search}")
    if not usable:
        out(f"NOT CHECKED\tno docs repositories listed that can be checked ({listing})")
        return 1
    out(f"SCRATCH\t{scratch}")
    return 0


def main(
    argv: Sequence[str] | None = None,
    out: Callable[[str], None] = print,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Run a subcommand.

    Args:
        argv: Command-line arguments (default: ``sys.argv[1:]``).
        out: Function that prints one output line.
        environ: The environment (default: ``os.environ``).

    Returns:
        The exit status (usage errors exit with 2).
    """
    parser = argparse.ArgumentParser(prog="pinned-docs", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan", help="list the places in local clones that pin a product")
    scan.add_argument("--release", required=True, help="the release version, e.g. 0.7.0")
    scan.add_argument(
        "--name",
        action="append",
        required=True,
        help="a repository, image or chart name of the product (repeatable)",
    )
    scan.add_argument(
        "--tracked",
        action="append",
        default=[],
        metavar="OWNER/REPO=URL",
        help="a docs issue or PR that covers the repository's outdated places (repeatable)",
    )
    scan.add_argument("clones", nargs="+", metavar="OWNER/REPO=DIR", help="a local clone")
    repos = sub.add_parser("repos", help="list the org's docs repositories and a scratch path")
    repos.add_argument("org", help="the GitHub organization")
    repos.add_argument("--for", dest="product", required=True, help="the product's repository")
    repos.add_argument("--release", required=True, help="the release version, e.g. 0.7.0")
    sub.add_parser("procedure", help="print the procedure the reviewers follow")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    if args.command == "scan":
        return _scan(args, scan, out)
    if args.command == "repos":
        return _repos(args, repos, out, os.environ if environ is None else environ)
    for line in PROCEDURE.read_text().splitlines():
        out(line)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
