"""List the conventions that apply to a branch's changes or to an artefact.

Run as ``conventions-for`` (``bin/conventions-for``) by the contract reviewer, and by skills
before they write an artefact that a convention covers (commit messages, PR bodies, release
notes). It reads the conventions library in its layers (the format is in the kit's
``conventions/README.md``):

- kit: ``conventions/`` of this plugin;
- person: ``<overlay>/me/conventions/``;
- org: ``<overlay>/orgs/<org>/conventions/``, where ``<org>`` is ``--org`` or the owner in the
  repository's ``origin`` URL;
- repository: the repository's own guides (``CONTRIBUTING.md``, ``AGENTS.md``, ...), listed
  as they are.

The overlay root is ``--overlay``, else ``$LLOPING_LLAMA_OVERLAY``, else the overlay that an
``@`` import of the user memory file (``$CLAUDE_CONFIG_DIR/CLAUDE.md`` or
``~/.claude/CLAUDE.md``) lies in: a directory with ``profiles.yaml`` and ``me/``.

Usage: ``conventions-for [<repo> [<base>]] [--path <path>]... [--artefact <kind>]...
[--org <org>] [--overlay <dir>]``. Changed paths are those of ``git diff <base>...HEAD`` plus
uncommitted and untracked files; ``--path`` names files about to be written. It prints ``#``
comment lines that say where each layer was read from, then one tab-separated line per entry:
ID, layer, file, and what matched (a changed path, an artefact, an override), most specific
layer first. An entry that overrides another replaces it.
Invalid entries are reported on stderr as ``INVALID <file>: <reason>`` and make the exit status
1; the valid entries are still listed. Usage errors exit with 2.
"""

from __future__ import annotations

import argparse
import dataclasses
import functools
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

#: The kit's conventions library.
KIT = Path(__file__).resolve().parent.parent / "conventions"
#: Layers from least to most specific; a more specific layer may override a less specific one.
LAYERS = ("kit", "person", "org")
#: The repository's own guides, listed as the most specific layer when they exist.
GUIDES = (
    "CONTRIBUTING.md",
    ".github/CONTRIBUTING.md",
    "docs/CONTRIBUTING.md",
    "AGENTS.md",
    "CLAUDE.md",
    "docs/contributing.md",
    "docs/contributing",
)
#: Keys an entry's front matter may have.
KEYS = frozenset({"id", "title", "applies_to", "policy_items", "overrides"})
#: Directory levels above an imported file that may be the overlay root.
IMPORT_LEVELS = 3

_ID = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+")
_KIND = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_ORG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_KEY_LINE = re.compile(r"(?P<indent> *)(?P<key>[A-Za-z_][A-Za-z0-9_]*):(?P<rest>(?:[ \t].*)?)")
_IMPORT = re.compile(r"^\s*@(?P<path>\S+)", re.MULTILINE)
_REMOTE = re.compile(r"(?:[a-z][a-z0-9+.-]*://[^/]+/|[^@/\s]+@[^:/\s]+:)(?P<path>.+)")
_PLAIN_START = tuple("{}&*!|>%@`")

Value = str | list[str]
FrontMatter = dict[str, Value | dict[str, Value]]


class ConventionError(ValueError):
    """A convention entry that can't be read."""


@dataclass
class Entry:
    """One convention entry of the library.

    Attributes:
        ident: The entry's ID, e.g. ``K-RELNOTES``.
        title: Its title.
        layer: The layer it belongs to (``kit``, ``person`` or ``org``).
        path: Its file.
        paths: Globs of the repository paths it applies to.
        artefacts: The artefact kinds it applies to.
        policy_items: IDs of repository policy items that hold its values.
        overrides: IDs of less specific entries it replaces.
    """

    ident: str
    title: str
    layer: str
    path: Path
    paths: list[str] = field(default_factory=list)
    artefacts: list[str] = field(default_factory=list)
    policy_items: list[str] = field(default_factory=list)
    overrides: list[str] = field(default_factory=list)


# --- front matter -------------------------------------------------------------------------------


def _quoted(text: str, start: int) -> tuple[str, int]:
    """Read a quoted YAML string.

    Args:
        text: The text.
        start: The index of the opening quote.

    Returns:
        The string's value and the index after the closing quote.

    Raises:
        ConventionError: If the string isn't closed or has an unsupported escape.
    """
    quote = text[start]
    out: list[str] = []
    i = start + 1
    while i < len(text):
        c = text[i]
        if quote == "'" and c == "'":
            if text.startswith("''", i):
                out.append("'")
                i += 2
                continue
            return "".join(out), i + 1
        if quote == '"' and c == '"':
            return "".join(out), i + 1
        if quote == '"' and c == "\\" and i + 1 < len(text):
            escapes = {'"': '"', "\\": "\\", "n": "\n", "t": "\t"}
            if text[i + 1] not in escapes:
                raise ConventionError(f"unsupported escape \\{text[i + 1]}")
            out.append(escapes[text[i + 1]])
            i += 2
            continue
        out.append(c)
        i += 1
    raise ConventionError(f"unterminated string: {text[start:]}")


def _plain(text: str) -> str:
    """Check a plain (unquoted) scalar.

    Args:
        text: The scalar, stripped.

    Returns:
        The scalar.

    Raises:
        ConventionError: If YAML would read it as something other than this string.
    """
    if text.startswith(_PLAIN_START) or ": " in text or text.endswith(":"):
        raise ConventionError(f"value not supported (quote it): {text}")
    return text


def _end_of_line(rest: str, what: str) -> None:
    """Check that only a comment follows a value.

    Args:
        rest: The text after the value.
        what: What the value was, for the message.

    Raises:
        ConventionError: If anything but blanks and a comment follows.
    """
    rest = rest.strip()
    if rest and not rest.startswith("#"):
        raise ConventionError(f"text after a {what}: {rest}")


def _flow_list(text: str) -> list[str]:
    """Read a one-line flow list of scalars, e.g. ``[a, "b c"]``.

    Args:
        text: The text, starting with ``[``.

    Returns:
        The items.

    Raises:
        ConventionError: If the list is nested, has an empty item or isn't closed on the line.
    """
    items: list[str] = []
    i = 1
    while True:
        while i < len(text) and text[i] in " \t":
            i += 1
        if i == len(text):
            raise ConventionError("flow list not closed on its line (not supported)")
        c = text[i]
        if c == "]" and not items:
            _end_of_line(text[i + 1 :], "list")
            return items
        if c in "[{":
            raise ConventionError("nested lists and mappings are not supported")
        if c in ",]":
            raise ConventionError("empty item in a list")
        if c in "\"'":
            item, i = _quoted(text, i)
        else:
            end = i
            while end < len(text) and text[end] not in ",]":
                end += 1
            item, i = _plain(text[i:end].strip()), end
        items.append(item)
        while i < len(text) and text[i] in " \t":
            i += 1
        if i == len(text):
            raise ConventionError("flow list not closed on its line (not supported)")
        if text[i] == "]":
            _end_of_line(text[i + 1 :], "list")
            return items
        if text[i] != ",":
            raise ConventionError(f"text after a quoted string in a list: {text[i:]}")
        i += 1


def _value(text: str) -> Value:
    """Read the value after a key.

    Args:
        text: The text after ``key:``, stripped and not empty.

    Returns:
        A string or a list of strings.

    Raises:
        ConventionError: If the value isn't in the supported subset.
    """
    if text.startswith("["):
        return _flow_list(text)
    if text.startswith("{"):
        raise ConventionError("flow mappings are not supported")
    if text[0] in "\"'":
        value, end = _quoted(text, 0)
        _end_of_line(text[end:], "quoted string")
        return value
    return _plain(re.split(r"\s#", text, maxsplit=1)[0].strip())


def parse_front_matter(text: str) -> FrontMatter:
    """Read an entry's YAML front matter in the subset the library uses.

    The subset: ``key: value`` lines, where a value is a plain or quoted string or a one-line
    flow list of strings, and keys without a value that open one level of indented
    ``key: value`` lines. Values are always strings, never numbers or booleans. The kit's tests
    check that a YAML parser reads the kit's entries the same way.

    Args:
        text: The file's text.

    Returns:
        The front matter.

    Raises:
        ConventionError: If there is no front matter or it is outside the subset.
    """
    lines = text.splitlines()
    if not lines or lines[0].rstrip() != "---":
        raise ConventionError("no front matter (expected a first line '---')")
    try:
        end = next(i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---")
    except StopIteration:
        raise ConventionError("front matter not closed by a line '---'") from None
    data: FrontMatter = {}
    open_key: str | None = None
    nested: dict[str, Value] = {}
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.lstrip().startswith("- "):
            raise ConventionError(f"block lists are not supported, use [a, b]: {line.strip()}")
        m = _KEY_LINE.fullmatch(line)
        if m is None:
            raise ConventionError(f"line not supported: {line.strip()}")
        key, rest = m["key"], m["rest"].strip()
        if m["indent"]:
            if open_key is None:
                raise ConventionError(f"unexpected indentation: {line.strip()}")
            if key in nested:
                raise ConventionError(f"duplicate key {open_key}.{key}")
            if not rest or rest.startswith("#"):
                raise ConventionError(f"no value for {open_key}.{key}")
            nested[key] = _value(rest)
            continue
        if open_key is not None and not nested:
            raise ConventionError(f"no value for {open_key}")
        if key in data:
            raise ConventionError(f"duplicate key {key}")
        if not rest or rest.startswith("#"):
            nested = {}
            data[key] = nested
            open_key = key
        else:
            data[key] = _value(rest)
            open_key = None
    if open_key is not None and not nested:
        raise ConventionError(f"no value for {open_key}")
    return data


# --- entries and layers -------------------------------------------------------------------------


def _string_list(data: Mapping[str, object], key: str) -> list[str]:
    """Read an optional list of strings.

    Args:
        data: The mapping.
        key: The key.

    Returns:
        The list, empty if the key is missing.

    Raises:
        ConventionError: If the value isn't a list.
    """
    value = data.get(key, [])
    if not isinstance(value, list):
        raise ConventionError(f"{key} must be a list, e.g. [a, b]")
    return value


def _entry(path: Path, layer: str) -> Entry:
    """Read and check one entry.

    Args:
        path: The entry's file.
        layer: Its layer.

    Returns:
        The entry.

    Raises:
        ConventionError: If the entry is invalid.
    """
    data = parse_front_matter(path.read_text(encoding="utf-8"))
    for key in data:
        if key not in KEYS:
            raise ConventionError(f"unknown key {key} (allowed: {', '.join(sorted(KEYS))})")
    ident = data.get("id")
    if not isinstance(ident, str) or not _ID.fullmatch(ident):
        raise ConventionError("id must be upper case words joined by hyphens, e.g. K-RELNOTES")
    title = data.get("title")
    if not isinstance(title, str) or not title:
        raise ConventionError("title is missing")
    applies = data.get("applies_to", {})
    if not isinstance(applies, dict) or not set(applies) <= {"paths", "artefacts"}:
        raise ConventionError("applies_to must be a mapping with paths and/or artefacts")
    paths = _string_list(applies, "paths")
    artefacts = _string_list(applies, "artefacts")
    overrides = _string_list(data, "overrides")
    for glob in paths:
        if glob.startswith("/") or ".." in glob.split("/"):
            raise ConventionError(f"paths must be relative to the repository root: {glob}")
    for kind in artefacts:
        if not _KIND.fullmatch(kind):
            raise ConventionError(f"artefact kind must be lower-case kebab-case: {kind}")
    if not paths and not artefacts and not overrides:
        raise ConventionError("applies_to needs paths or artefacts (or overrides to inherit)")
    return Entry(
        ident=ident,
        title=title,
        layer=layer,
        path=path,
        paths=paths,
        artefacts=artefacts,
        policy_items=_string_list(data, "policy_items"),
        overrides=overrides,
    )


def load_layer(directory: Path, layer: str) -> tuple[list[Entry], list[str]]:
    """Load the entries of one layer's conventions folder.

    Every ``*.md`` file directly in the folder is an entry, except ``README.md``.

    Args:
        directory: The folder; a missing folder has no entries.
        layer: The layer's name.

    Returns:
        The valid entries in file-name order, and one ``<file>: <reason>`` per invalid one.
    """
    if not directory.is_dir():
        return [], []
    entries: list[Entry] = []
    errors: list[str] = []
    for path in sorted(directory.glob("*.md")):
        if path.name == "README.md" or not path.is_file():
            continue
        try:
            entries.append(_entry(path, layer))
        except ConventionError as exc:
            errors.append(f"{path}: {exc}")
    return entries, errors


# --- matching -----------------------------------------------------------------------------------


@functools.lru_cache(maxsize=256)
def _glob_regex(pattern: str) -> re.Pattern[str]:
    """Translate a glob into a regular expression.

    Args:
        pattern: The glob.

    Returns:
        The compiled expression.
    """
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def glob_match(pattern: str, path: str) -> bool:
    """Match a repository-relative path against a glob.

    ``*`` and ``?`` don't cross ``/``; ``**`` does (``**/`` also matches no folder). A glob
    without ``/`` matches the file name in any folder.

    Args:
        pattern: The glob.
        path: The path.

    Returns:
        Whether the path matches.
    """
    target = path if "/" in pattern else path.rsplit("/", 1)[-1]
    return _glob_regex(pattern).fullmatch(target) is not None


@dataclass
class Selected:
    """An entry that applies, and why.

    Attributes:
        entry: The entry.
        reason: What matched: changed paths, artefacts, and the entries it overrides.
    """

    entry: Entry
    reason: str


def resolve(entries: Sequence[Entry]) -> tuple[list[Entry], dict[str, Entry], list[str]]:
    """Apply duplicate IDs and overrides across layers.

    Args:
        entries: The entries of all layers, least specific layer first.

    Returns:
        Copies of the entries in force (overridden ones removed; an overriding entry without
        its own paths and artefacts takes those of the entry it overrides, and keeps only its
        valid overrides; when entries of two layers override the same ID, the more specific
        one wins and replaces the other too), the overridden IDs with the entry that replaced
        each, and one ``<file>: <reason>`` per error.
    """
    rank = {layer: i for i, layer in enumerate(LAYERS)}
    by_id: dict[str, Entry] = {}
    errors: list[str] = []
    kept: list[Entry] = []
    for e in entries:
        if e.ident in by_id:
            errors.append(f"{e.path}: duplicate ID {e.ident} (also in {by_id[e.ident].path})")
            continue
        copy = dataclasses.replace(e, overrides=list(e.overrides))
        by_id[e.ident] = copy
        kept.append(copy)
    replaced: dict[str, Entry] = {}
    for e in kept:
        valid: list[str] = []
        for target in e.overrides:
            if target in valid:
                continue
            other = by_id.get(target)
            if other is None:
                errors.append(f"{e.path}: overrides unknown ID {target}")
            elif rank[other.layer] >= rank[e.layer]:
                errors.append(
                    f"{e.path}: overrides {target} of the {other.layer} layer, but may override "
                    "only a less specific layer"
                )
            elif target in replaced and rank[replaced[target].layer] == rank[e.layer]:
                errors.append(
                    f"{e.path}: {target} is overridden by both {replaced[target].ident} and "
                    f"{e.ident}"
                )
            else:
                if target in replaced:
                    # A less specific layer overrode it too: the more specific entry wins and
                    # replaces that overrider as well
                    earlier = replaced[target]
                    replaced[earlier.ident] = e
                    if earlier.ident not in valid:
                        valid.append(earlier.ident)
                replaced[target] = e
                valid.append(target)
        if valid and not e.paths and not e.artefacts:
            # Inherit the selector of the most specific entry replaced (the first one listed
            # among equals); entries are copies, processed least specific layer first
            source = max((by_id[i] for i in valid), key=lambda x: rank[x.layer])
            e.paths, e.artefacts = list(source.paths), list(source.artefacts)
        e.overrides = valid
    return [e for e in kept if e.ident not in replaced], replaced, errors


def select(
    entries: Sequence[Entry], changed: Sequence[str], artefacts: Sequence[str]
) -> list[Selected]:
    """Pick the entries that apply to changed paths or named artefacts.

    Args:
        entries: The entries in force.
        changed: The changed repository-relative paths.
        artefacts: The named artefact kinds.

    Returns:
        The matching entries, most specific layer first, in file order within a layer.
    """
    order = {layer: i for i, layer in enumerate(reversed(LAYERS))}
    selected: list[Selected] = []
    for e in sorted(entries, key=lambda x: order[x.layer]):
        parts: list[str] = []
        hits = [p for p in changed if any(glob_match(g, p) for g in e.paths)]
        if hits:
            more = f" (+{len(hits) - 1} more)" if len(hits) > 1 else ""
            parts.append(f"path {hits[0]}{more}")
        kinds = [k for k in e.artefacts if k in artefacts]
        if kinds:
            parts.append("artefact " + ", ".join(kinds))
        if not parts:
            continue
        if e.overrides:
            parts.append("overrides " + ", ".join(e.overrides))
        selected.append(Selected(e, "; ".join(parts)))
    return selected


# --- overlay, org and repository ----------------------------------------------------------------


def _is_overlay(directory: Path) -> bool:
    """Tell whether a directory is an overlay root.

    Args:
        directory: The directory.

    Returns:
        Whether it has ``profiles.yaml`` and ``me/``.
    """
    return (directory / "profiles.yaml").is_file() and (directory / "me").is_dir()


def _overlay_from_imports(environ: Mapping[str, str]) -> Path | None:
    """Find the overlay through the imports of the user memory file.

    Args:
        environ: The environment.

    Returns:
        The overlay root that an existing imported file lies in, or None.
    """
    home = environ.get("HOME")
    config = environ.get("CLAUDE_CONFIG_DIR") or (str(Path(home) / ".claude") if home else None)
    if config is None:
        return None
    memory = Path(config).expanduser() / "CLAUDE.md"
    if not memory.is_file():
        return None
    for m in _IMPORT.finditer(memory.read_text(encoding="utf-8")):
        raw = m["path"]
        if raw.startswith("~/"):
            if not home:
                continue
            target = Path(home) / raw[2:]
        else:
            target = memory.parent / raw
        if not target.exists():
            continue
        directory = target.resolve().parent
        for candidate in [directory, *directory.parents][:IMPORT_LEVELS]:
            if _is_overlay(candidate):
                return candidate
    return None


def find_overlay(
    environ: Mapping[str, str], option: str | None = None
) -> tuple[Path | None, str | None]:
    """Find the overlay root.

    Args:
        environ: The environment.
        option: The ``--overlay`` argument, if given.

    Returns:
        The overlay root or None, and an error if a configured overlay doesn't exist.
    """
    configured = option or environ.get("LLOPING_LLAMA_OVERLAY")
    if not configured:
        return _overlay_from_imports(environ), None
    root = Path(configured).expanduser()
    if not root.is_dir():
        return None, f"overlay {root} is not a directory"
    return root, None


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run a read-only git command in a repository.

    Args:
        repo: The repository.
        *args: The git arguments.

    Returns:
        The completed process (not checked).
    """
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )


def org_of(repo: Path) -> str | None:
    """Read the org from a repository's ``origin`` URL.

    Args:
        repo: The repository.

    Returns:
        The owner (for nested groups, the top-level group), or None.
    """
    result = _git(repo, "remote", "get-url", "origin")
    m = _REMOTE.fullmatch(result.stdout.strip()) if result.returncode == 0 else None
    if m is None:
        return None
    parts = m["path"].strip("/").split("/")
    return parts[0] if len(parts) >= 2 and _ORG.fullmatch(parts[0]) else None


def changed_paths(repo: Path, base: str) -> list[str]:
    """List the paths a branch changes against its base, uncommitted work included.

    Args:
        repo: The repository.
        base: The base ref.

    Returns:
        The repository-relative paths of ``git diff <base>...HEAD``, then those changed in the
        working tree or the index (deleted ones included), then untracked files (not
        ignored), each once.

    Raises:
        ConventionError: If the base isn't a commit or git can't list the changes (e.g. no
            merge base in a shallow clone).
    """
    if _git(repo, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").returncode != 0:
        raise ConventionError(f"base {base} is not a commit in {repo} (fetch it first)")
    paths: dict[str, None] = {}
    for args in (
        ("diff", "--name-only", "-z", f"{base}...HEAD"),
        ("diff", "--name-only", "-z", "HEAD"),
        ("ls-files", "--others", "--exclude-standard", "-z"),
    ):
        result = _git(repo, *args)
        if result.returncode != 0:
            raise ConventionError(
                f"git {' '.join(args[:2])} failed in {repo}: {result.stderr.strip()}"
            )
        paths.update(dict.fromkeys(p for p in result.stdout.split("\0") if p))
    return list(paths)


def org_folder(overlay: Path, org: str) -> Path:
    """Find an org's folder in the overlay; GitHub owners are case-insensitive.

    Args:
        overlay: The overlay root.
        org: The org name.

    Returns:
        ``orgs/<org>/``, or the existing folder whose name matches it ignoring case.
    """
    exact = overlay / "orgs" / org
    if exact.is_dir() or not (overlay / "orgs").is_dir():
        return exact
    for folder in sorted((overlay / "orgs").iterdir()):
        if folder.is_dir() and folder.name.casefold() == org.casefold():
            return folder
    return exact


def repo_guides(repo: Path, changed: Sequence[str], base: str | None) -> list[tuple[Path, str]]:
    """List the repository's own guides.

    Args:
        repo: The repository root.
        changed: The changed repository-relative paths.
        base: The base ref, if given.

    Returns:
        Each guide once (by file identity, for case-insensitive file systems), with the reason
        to print: a guide the branch changes binds it in its version at the base, one it adds
        doesn't bind it, and one it deletes is listed to be read at the base.
    """
    seen: set[tuple[int, int]] = set()
    guides: list[tuple[Path, str]] = []
    folded = [p.casefold() for p in changed]
    for guide in GUIDES:
        path = repo / guide
        at_base = (
            base is not None and _git(repo, "cat-file", "-e", f"{base}:{guide}").returncode == 0
        )
        if path.exists():
            stat = path.stat()
            if (stat.st_dev, stat.st_ino) in seen:
                continue
            seen.add((stat.st_dev, stat.st_ino))
        elif not at_base:
            continue
        key = guide.casefold()
        touched = any(p == key or p.startswith(f"{key}/") for p in folded)
        reason = "repository guide"
        if not path.exists():
            reason += f"; deleted by this branch: read it at {base}"
        elif base is not None and not at_base:
            reason += "; added by this branch: not binding for it"
        elif touched:
            reason += f"; changed by this branch: judge the branch by its version at {base}"
        guides.append((path, reason))
    return guides


# --- command line -------------------------------------------------------------------------------


def _stderr(line: str) -> None:
    """Print a line to standard error.

    Args:
        line: The line.
    """
    print(line, file=sys.stderr)


def _layers(
    kit: Path, overlay: Path | None, org: str | None, have_repo: bool
) -> tuple[list[tuple[str, Path]], list[str]]:
    """Pick the layers' folders and describe them.

    Args:
        kit: The kit's conventions library.
        overlay: The overlay root, if any.
        org: The org, if known.
        have_repo: Whether a repository was given.

    Returns:
        The layers and their folders, least specific first, and the header lines about them.
    """
    header = [f"# kit: {kit}"]
    dirs: list[tuple[str, Path]] = [("kit", kit)]
    if overlay is None:
        header.append(
            "# overlay: none (set LLOPING_LLAMA_OVERLAY or pass --overlay; "
            "org and person layers not read)"
        )
        header.append("# person: none")
    else:
        header.append(f"# overlay: {overlay}")
        person = overlay / "me" / "conventions"
        dirs.append(("person", person))
        header.append(
            f"# person: {person}"
            if person.is_dir()
            else "# person: none (no me/conventions/ in the overlay)"
        )
    if org is None:
        why = "no origin remote with an owner" if have_repo else "no repository given"
        header.append(f"# org: none ({why}; pass --org)")
    elif overlay is None:
        header.append(f"# org: {org} (no overlay)")
    else:
        folder = org_folder(overlay, org)
        org_dir = folder / "conventions"
        dirs.append(("org", org_dir))
        if org_dir.is_dir():
            header.append(f"# org: {org} ({org_dir})")
        elif (folder / "conventions.md").is_file():
            header.append(
                f"# org: {org} (orgs/{folder.name}/conventions.md is the old single-file format "
                "and is not read: split it into entries in conventions/, see the Overlay guide)"
            )
        else:
            header.append(f"# org: {org} (no orgs/{org}/conventions/ in the overlay)")
    return dirs, header


def main(
    argv: Sequence[str] | None = None,
    out: Callable[[str], None] = print,
    err: Callable[[str], None] = _stderr,
    environ: Mapping[str, str] | None = None,
    kit: Path = KIT,
) -> int:
    """List the conventions that apply.

    Args:
        argv: Command-line arguments (default: ``sys.argv[1:]``).
        out: Function that prints one output line.
        err: Function that prints one error line.
        environ: The environment (default: ``os.environ``).
        kit: The kit's conventions library.

    Returns:
        0, or 1 if an entry is invalid or the repository, base or overlay can't be read (usage
        errors exit with 2).
    """
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(prog="conventions-for", description=__doc__.splitlines()[0])
    parser.add_argument("repo", nargs="?", help="the repository (a git checkout)")
    parser.add_argument("base", nargs="?", help="the base ref of the branch, e.g. origin/main")
    parser.add_argument(
        "--artefact",
        action="append",
        default=[],
        metavar="KIND",
        help="an artefact kind to select entries for, e.g. pull-request (repeatable)",
    )
    parser.add_argument(
        "--path",
        action="append",
        default=[],
        metavar="PATH",
        help="a repository-relative path you are about to write (repeatable)",
    )
    parser.add_argument("--org", help="the org layer to read (default: the origin's owner)")
    parser.add_argument("--overlay", help="the overlay root (default: see the module docs)")
    args = parser.parse_args(argv)
    if args.repo is None and not args.artefact and not args.path:
        parser.error("give a repository (and a base ref), a --path or an --artefact")
    if args.org is not None and not _ORG.fullmatch(args.org):
        parser.error(f"not an org name: {args.org}")

    repo = Path(args.repo) if args.repo else None
    changed: list[str] = []
    if repo is not None:
        top = _git(repo, "rev-parse", "--show-toplevel")
        if top.returncode != 0:
            err(f"error: {repo} is not a git repository")
            return 1
        repo = Path(top.stdout.strip())
        if args.base is not None:
            try:
                changed = changed_paths(repo, args.base)
            except ConventionError as exc:
                err(f"error: {exc}")
                return 1
    overlay, problem = find_overlay(environ, args.overlay)
    if problem:
        err(f"error: {problem}")
        return 1

    org = args.org or (org_of(repo) if repo is not None else None)
    dirs, header = _layers(kit, overlay, org, repo is not None)
    if repo is not None and args.base is not None:
        header.append(
            f"# changed paths: {len(changed)} since {args.base} in {repo} "
            "(commits, uncommitted and untracked)"
        )
    else:
        header.append("# changed paths: none (no base given)")
    if args.path:
        header.append(f"# named paths: {', '.join(args.path)}")
    header.append("# fields: id, layer, file, matched by; most specific layer first")

    entries: list[Entry] = []
    errors: list[str] = []
    for layer, directory in dirs:
        loaded, problems = load_layer(directory, layer)
        entries += loaded
        errors += problems
    known = {k for e in entries for k in e.artefacts}
    unknown = sorted(set(args.artefact) - known)
    if unknown:
        parser.error(
            f"unknown artefact kind {', '.join(unknown)} (known: {', '.join(sorted(known))})"
        )
    in_force, _, problems = resolve(entries)
    errors += problems

    for line in header:
        out(line)
    if repo is not None:
        for path, reason in repo_guides(repo, changed, args.base):
            out(f"-\trepo\t{path}\t{reason}")
    paths = list(dict.fromkeys([*changed, *args.path]))
    for s in select(in_force, paths, args.artefact):
        out(f"{s.entry.ident}\t{s.entry.layer}\t{s.entry.path}\t{s.reason}")
    for problem in errors:
        err(f"INVALID {problem}")
    return 1 if errors else 0
