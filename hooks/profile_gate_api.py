"""API route matching of the profile gate: ``gh api`` and ``glab api`` calls.

Part of the profile gate (``profile_gate.py``): normalising ``gh api``
endpoints, telling which methods a call may use, and whether a write whose
endpoint, method or options aren't expanded may still hit a gated route
(``check_api_expanded``).
"""

from __future__ import annotations

import itertools
import re
import urllib.parse
from collections.abc import Mapping, Sequence

from profile_gate_common import IDENTIFIER, GateError, Kind, option_values

# Options that give gh api and glab api a body: without -X, the call is a POST
GH_API_BODY_OPTIONS = frozenset({"-f", "--raw-field", "-F", "--field", "--input"})
GLAB_API_BODY_OPTIONS = GH_API_BODY_OPTIONS | {"--form"}
# Where an API endpoint names its repository: the first path part and how
# many parts follow it before the route (repos/<owner>/<repo>/...,
# repositories/<id>/..., projects/<id>/...)
API_PREFIXES = {"repos": 2, "repositories": 1, "projects": 1}
# What check_api_expanded puts in place of an unexpanded part of an endpoint
UNEXPANDED = "\x01"
# At most this many unexpanded path parts are tried word by word
MAX_UNEXPANDED_PARTS = 4


def gh_endpoint(value: str, resolve: bool = True, decode: bool = False) -> str:
    """Normalise a ``gh api`` endpoint as GitHub routes it.

    Drops the scheme and host of a full URL, a query and a fragment, empty
    and ``.`` path parts and the ``api/v3/`` prefix of GitHub Enterprise
    Server.

    Args:
        value: The endpoint as given.
        resolve: Whether to resolve ``..`` parts.
        decode: Whether to decode percent escapes (``%65``, ``%2e``,
            ``%2F``) first.

    Returns:
        The path without leading or trailing slashes, e.g.
        ``repos/o/r/pulls/1/merge``, ``graphql`` or ``api/graphql``.
    """
    endpoint = re.sub(r"^https?://[^/]*", "", value, flags=re.IGNORECASE)
    endpoint = re.split(r"[?#]", endpoint, maxsplit=1)[0]
    if decode:
        endpoint = urllib.parse.unquote(endpoint)
    parts: list[str] = []
    for part in endpoint.split("/"):
        if part == ".." and resolve:
            if parts:
                parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return re.sub(r"^api/v3/", "", "/".join(parts), flags=re.IGNORECASE)


def gh_endpoints(value: str) -> list[str]:
    """List the ways a server may read a ``gh api`` endpoint.

    Whether GitHub resolves ``..`` parts and decodes percent escapes before
    it routes a request isn't something the gate can know, so it checks every
    reading and the strictest one counts: no spelling can make a gated call
    look ungated.

    Args:
        value: The endpoint as given.

    Returns:
        The distinct normalised endpoints, the plain resolved one first.
    """
    readings = (gh_endpoint(value, r, d) for d in (False, True) for r in (True, False))
    return list(dict.fromkeys(readings))


def api_methods(
    options: Mapping[str, list[str]], body_options: frozenset[str]
) -> frozenset[str] | None:
    """Tell which HTTP methods a ``gh api`` or ``glab api`` call may use.

    Args:
        options: The call's options (see ``profile_gate.split_cobra``).
        body_options: The options that make a call without ``-X`` a POST.

    Returns:
        The last ``-X``/``--method`` value, upper case; else POST with a
        body option and GET without one; None if the method isn't expanded.
    """
    methods = option_values(options, "-X", "--method")
    if methods:
        method = methods[-1]
        return None if "$" in method or "`" in method else frozenset({method.upper()})
    return frozenset({"POST" if body_options & options.keys() else "GET"})


def mark_unexpanded(word: str) -> str:
    """Put ``UNEXPANDED`` in place of each part of a word that the shell expands.

    Parts: ``$(...)`` and ``${...}`` (to their matching close), backquoted
    text, ``$name``, ``$1``, the special parameters (``$@``, ``$#``, ...) and
    a ``$`` at the end, where a substitution cut the word.

    Args:
        word: A word, as the gate expanded it.

    Returns:
        The word with each such part marked.
    """
    out: list[str] = []
    i, n = 0, len(word)
    while i < n:
        c = word[i]
        if c == "`":
            end = word.find("`", i + 1)
            i = n if end < 0 else end + 1
            out.append(UNEXPANDED)
        elif c == "$" and i + 1 < n and word[i + 1] in "({":
            close = ")" if word[i + 1] == "(" else "}"
            depth, j = 0, i + 1
            while j < n:
                depth += (word[j] == word[i + 1]) - (word[j] == close)
                j += 1
                if depth == 0:
                    break
            i = j
            out.append(UNEXPANDED)
        elif c == "$":
            # A $ at the end is a word cut at a substitution (``cut_at_substitution``)
            m = IDENTIFIER.match(word, i + 1)
            i = m.end() if m else i + 2
            out.append(UNEXPANDED)
        else:
            out.append(c)
            i += 1
    return "".join(out)


def may_be_route(
    endpoint: str,
    methods: frozenset[str] | None,
    rules: Sequence[tuple[re.Pattern[str], frozenset[str], Kind]],
    open_end: bool = False,
) -> bool:
    """Tell whether an endpoint with unexpanded parts may be a gated route.

    Each unexpanded part (``UNEXPANDED``, see ``mark_unexpanded``) counts as
    one path part of any value, the way variables and substitutions are
    used in practice (``repos/$R/issues/$N``); in the repository part, one
    may also stand for ``<owner>/<repo>`` (``repos/$R/...``), and one that
    starts the endpoint for the whole repository part (``$R/pulls/1/merge``
    with ``R=repos/o/r``). The gate is no defence against a variable that
    hides more path parts on purpose (``$PR/merge`` with
    ``PR=repos/o/r/pulls/1``), except one that is the whole endpoint
    (``-X PUT "$URL"``), which may be any route.

    Args:
        endpoint: The normalised endpoint, with unexpanded parts marked.
        methods: The methods the call may use, or None for any.
        rules: The gated routes below the repository (``API_RULES``,
            ``GITLAB_API_RULES``).
        open_end: Whether a substitution cut the endpoint, so that its last
            part may stand for up to ``MAX_UNEXPANDED_PARTS`` parts.

    Returns:
        Whether a value of the unexpanded parts makes it a gated route.
    """
    rules = [r for r in rules if methods is None or methods & r[1]]
    if not rules:
        return False
    # The literal words of the routes, and a number and a name for the others
    words = {w for r in rules for w in re.findall(r"[A-Za-z_-]{2,}", r[0].pattern)} | {"1", "x"}
    parts = endpoint.split("/")
    if len(parts) == 1 and UNEXPANDED in parts[0]:
        return True
    if UNEXPANDED in parts[0]:
        rests = [parts[1:]]
    elif parts[0].lower() in API_PREFIXES:
        skip = API_PREFIXES[parts[0].lower()]
        rests = [parts[1 + skip :]]
        if skip == 2 and UNEXPANDED in parts[1]:
            rests.append(parts[2:])
    else:
        return False
    if open_end:
        rests = [[*rest, *[UNEXPANDED] * k] for rest in rests for k in range(MAX_UNEXPANDED_PARTS)]
    for rest in rests:
        open_parts = [i for i, part in enumerate(rest) if UNEXPANDED in part]
        if len(open_parts) > MAX_UNEXPANDED_PARTS:
            return True
        for values in itertools.product(sorted(words), repeat=len(open_parts)):
            filled = list(rest)
            for i, value in zip(open_parts, values, strict=True):
                filled[i] = value
            path = "/".join(filled)
            if any(pattern.match(path) for pattern, _, _ in rules):
                return True
    return False


def check_api_expanded(
    options: Mapping[str, list[str]],
    positionals: Sequence[str],
    text_options: frozenset[str],
    tool: str,
    rules: Sequence[tuple[re.Pattern[str], frozenset[str], Kind]],
) -> None:
    """Make sure an unexpanded word can't make a ``gh api`` or ``glab api`` write gated.

    Reads pass before this check (no gated route takes GET). A write with
    an unexpanded endpoint part, method or other option that isn't text
    asks only if the endpoint may be a gated route (``may_be_route``):
    review replies, comments and issue edits through variables pass.

    Args:
        options: The call's options.
        positionals: The call's positional arguments; the first is the
            endpoint.
        text_options: The options whose values only carry text.
        tool: ``gh`` or ``glab``, for the message.
        rules: The gated routes of the tool's API.

    Raises:
        GateError: If such a word is unexpanded and the call may be gated.
    """
    words = [*positionals, *options]
    words += [v for name, values in options.items() if name not in text_options for v in values]
    unexpanded = [w for w in words if "$" in w or "`" in w]
    # Words cut at a substitution, text values included, hide the rest of
    # the call: its method too, so a gated route asks for any method
    every = [*positionals, *options, *(v for vs in options.values() for v in vs)]
    cut = [w for w in every if cut_at_substitution([w])]
    if not unexpanded and not cut:
        return
    unexpanded = unexpanded or cut
    body = GLAB_API_BODY_OPTIONS if tool == "glab" else GH_API_BODY_OPTIONS
    methods = None if cut else api_methods(options, body)
    marked = mark_unexpanded(positionals[0])
    if tool == "glab":
        marked = re.sub(r"^https?://[^/]+/", "", marked, flags=re.IGNORECASE)
        marked = re.sub(r"/+", "/", re.split(r"[?#]", marked, maxsplit=1)[0]).strip("/")
        endpoints = [re.sub(r"^(?:[^/]+/)*?api/v4/", "", marked).strip("/").removesuffix(".json")]
    else:
        endpoints = gh_endpoints(marked)
    open_end = cut_at_substitution(positionals[:1])
    if any(may_be_route(e, methods, rules, open_end) for e in endpoints):
        raise GateError(f"cannot tell what {tool} does: {unexpanded[0]!r} isn't expanded")


def cut_at_substitution(words: Sequence[str]) -> bool:
    """Tell whether an unquoted substitution cut one of a command's words.

    ``profile_gate.tokenize`` splits at an unquoted ``$(`` and at a backquote, so
    ``pulls/$(cat n)/merge -X PUT`` leaves ``pulls/$`` as the command's last
    word, and the rest of the word and the words after the substitution
    (here the method) out of it (see ``split_backquotes``).

    Args:
        words: Words of the command.

    Returns:
        Whether one of them ends in a bare ``$``. A quoted literal that ends
        in ``$`` (``-f body='5$'``) counts too, since the quotes are gone
        by then: a known over-approximation, towards asking.
    """
    return any(w.endswith("$") and not w.endswith("\\$") for w in words)
