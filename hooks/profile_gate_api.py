"""API route matching of the profile gate: ``gh api`` and ``glab api`` calls.

Part of the profile gate (``profile_gate.py``): normalising ``gh api``
endpoints, telling which methods a call may use, and whether a write whose
endpoint, method or options aren't expanded may still hit a gated route
(``check_api_expanded``).
"""

from __future__ import annotations

import contextlib
import itertools
import json
import re
import urllib.parse
from collections.abc import Mapping, Sequence
from typing import cast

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
# At most this many path parts are tried for a leading variable that holds the
# start of a route ($PR/merge with PR=repos/o/r/pulls/1), after its repository
MAX_LEADING_PARTS = 2
# First parts of the endpoints that a leading variable is taken off from
# ($API/repos/..., see without_leading_variables)
ENDPOINT_ROOTS = frozenset(
    {"agents", "app", "applications", "enterprises", "graphql", "organizations", "orgs"}
    | {"projects", "repos", "repositories", "teams", "user", "users"}
)
# What may stand between such a variable and the root: the rest of a host or
# scheme, and the version prefix of GitHub Enterprise Server and GitLab
HOST_PART = re.compile(r":?|api|v\d+|:\d+|[\w-]+(?:\.[\w-]+)+(?::\d+)?", re.IGNORECASE)
# Headers and the parameter that make a server take a request for another method
METHOD_OVERRIDE = re.compile(r"x-(?:http-)?method(?:-override)?", re.IGNORECASE)
METHOD_PARAMETER = "_method"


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
    i = 0
    while i < len(word):
        end = _expansion_end(word, i)
        out.append(UNEXPANDED if end > i else word[i])
        i = max(end, i + 1)
    return "".join(out)


def _expansion_end(word: str, i: int) -> int:
    """Find the end of the part that the shell expands at an index of a word.

    Args:
        word: The word.
        i: The index.

    Returns:
        The index after the part (see ``mark_unexpanded``), or ``i`` if none
        starts there.
    """
    if word[i] == "`":
        end = word.find("`", i + 1)
        return len(word) if end < 0 else end + 1
    if word[i] != "$":
        return i
    if word[i + 1 : i + 2] in ("(", "{"):
        close = ")" if word[i + 1] == "(" else "}"
        depth = 0
        for j in range(i + 1, len(word)):
            depth += (word[j] == word[i + 1]) - (word[j] == close)
            if depth == 0:
                return j + 1
        return len(word)
    # A $ at the end is a word cut at a substitution (``cut_at_substitution``)
    m = IDENTIFIER.match(word, i + 1)
    return m.end() if m else i + 2


def without_leading_variables(endpoint: str) -> str | None:
    """Take unknown variables off the start of an endpoint that names its route after them.

    ``$API/repos/o/r/hooks`` is most likely ``repos/o/r/hooks`` below a
    server's address: the gate checks it as such, too.

    Args:
        endpoint: The endpoint as given, after the known variables are filled in.

    Returns:
        The endpoint from its first part in ``ENDPOINT_ROOTS`` on; None if it
        doesn't start with a variable, or if anything but more variables and
        the rest of an address (``HOST_PART``) stands before that part.
    """
    rest = endpoint.lstrip("/")
    if not rest or _expansion_end(rest, 0) == 0:
        return None
    while rest:
        if end := _expansion_end(rest, 0):
            rest = rest[end:]
            continue
        part = re.split(r"[/?#]", rest, maxsplit=1)[0]
        if part.lower() in ENDPOINT_ROOTS:
            return rest
        if not HOST_PART.fullmatch(part):
            return None
        rest = rest[len(part) + 1 :]
    return None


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
    with ``R=repos/o/r``), for less of it (``$API/o/r/pulls/1/merge``, unless
    the endpoint names its route, see ``without_leading_variables``) or for
    that and the start of a route
    (``$PR/merge``, see ``may_end_route``). One that is the whole endpoint
    (``-X PUT "$URL"``) may be any route, and the last part of a write that
    has no route of its own (``-X PUT pulls/$N``, see ``_no_bare_route``)
    any end of one. The gate is no defence against a variable elsewhere that
    hides more path parts on purpose.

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
    parts = endpoint.split("/")
    if len(parts) == 1 and UNEXPANDED in parts[0]:
        return True
    if UNEXPANDED in parts[0]:
        if may_end_route(parts[1:], rules):
            return True
        rests = [parts[1:], *_later_starts(parts)]
    elif parts[0].lower() in API_PREFIXES:
        skip = API_PREFIXES[parts[0].lower()]
        rests = [parts[1 + skip :]]
        if skip == 2 and UNEXPANDED in parts[1]:
            rests.append(parts[2:])
    else:
        return False
    if open_end or any(_no_bare_route(rest, methods) for rest in rests):
        rests = [[*rest, *[UNEXPANDED] * k] for rest in rests for k in range(MAX_UNEXPANDED_PARTS)]
    return any(_may_fill(rest, rules) for rest in rests)


def _no_bare_route(rest: Sequence[str], methods: frozenset[str] | None) -> bool:
    """Tell whether an unexpanded last part must hold more path parts for the call to do anything.

    Args:
        rest: The endpoint's parts below the repository.
        methods: The methods the call may use, or None for any.

    Returns:
        Whether it is ``pulls/$N`` with PUT or ``branches/$B`` with any
        write, which GitHub has no route for. ``PATCH pulls/$N`` edits a PR.
    """
    if len(rest) != 2 or UNEXPANDED not in rest[1] or not methods:
        return False
    group = rest[0].lower()
    return (group == "pulls" and "PUT" in methods) or (group == "branches" and "GET" not in methods)


def _later_starts(parts: Sequence[str]) -> list[list[str]]:
    """List where a route may start behind a leading variable and more parts.

    Args:
        parts: An endpoint's parts, the first with a leading variable.

    Returns:
        The rest from each later literal part on, up to one whose own rest is
        a name that users choose (``NAMED_ROUTES``); nothing if the endpoint
        names its route (``without_leading_variables``).
    """
    if names_route(parts):
        return []
    starts: list[list[str]] = []
    for i in range(2, len(parts)):
        if NAMED_ROUTES.match("/".join(parts[i - 1 :])):
            break
        if UNEXPANDED not in parts[i]:
            starts.append(list(parts[i:]))
    return starts


def names_route(parts: Sequence[str]) -> bool:
    """Tell whether an endpoint with a leading variable names its route after it.

    Args:
        parts: The endpoint's parts, unexpanded ones marked (``UNEXPANDED``).

    Returns:
        Whether ``without_leading_variables`` reads the route.
    """
    # The marks stand for variables
    return without_leading_variables("/".join(parts).replace(UNEXPANDED, "$_/")) is not None


def may_end_route(
    parts: Sequence[str], rules: Sequence[tuple[re.Pattern[str], frozenset[str], Kind]]
) -> bool:
    """Tell whether the parts after a leading variable may be the end of a gated route.

    ``$PR/merge`` with ``PR=repos/o/r/pulls/1`` ends in a route's own word,
    ``$ISSUE/comments`` doesn't. Only then does the variable count as the
    start of the route: a tail without such a word (``$COMMENTS/5``) fits
    many routes by chance. A tail of variables alone (``$BASE/$ID``) is as
    unknown as a variable that is the whole endpoint.

    Args:
        parts: The endpoint's parts after the variable, unexpanded ones
            marked (``UNEXPANDED``).
        rules: The gated routes for the call's method.

    Returns:
        Whether up to ``MAX_LEADING_PARTS`` parts before them make a gated
        route.
    """
    if parts and parts[-1].lower() == "repos":
        # $ORG/repos creates a repository; no gated route ends like this
        return False
    literal = {part.lower() for part in parts if UNEXPANDED not in part}
    for pattern, methods, kind in rules:
        if literal and literal.isdisjoint(re.findall(r"[a-z_-]{2,}", pattern.pattern.lower())):
            continue
        # A wildcard counts as one part here: git/refs/.* doesn't hold git/trees
        text = pattern.pattern.replace(".*", "[^/]*").replace(".+", "[^/]+")
        rule = (re.compile(text, re.IGNORECASE), methods, kind)
        for size in range(1, MAX_LEADING_PARTS + 1):
            tail = [*[UNEXPANDED] * size, *parts]
            if sum(UNEXPANDED in part for part in tail) > MAX_UNEXPANDED_PARTS:
                break
            if _may_fill(tail, [rule]):
                return True
    return False


def _may_fill(
    parts: Sequence[str], rules: Sequence[tuple[re.Pattern[str], frozenset[str], Kind]]
) -> bool:
    """Tell whether values of a path's unexpanded parts make it match a rule.

    Each rule is tried with its own literal words, a number and a name in
    the unexpanded parts: other values can't make it match.

    Args:
        parts: The path's parts, unexpanded ones marked (``UNEXPANDED``).
        rules: The rules.

    Returns:
        Whether some values make the path match a rule; True as well with
        more than ``MAX_UNEXPANDED_PARTS`` unexpanded parts.
    """
    open_parts = [i for i, part in enumerate(parts) if UNEXPANDED in part]
    if len(open_parts) > MAX_UNEXPANDED_PARTS:
        return True
    for pattern, _, _ in rules:
        words = sorted(set(re.findall(r"[A-Za-z_-]{2,}", pattern.pattern)) | {"1", "x"})
        for values in itertools.product(words, repeat=len(open_parts)):
            filled = list(parts)
            for i, value in zip(open_parts, values, strict=True):
                filled[i] = value
            if pattern.match("/".join(filled)):
                return True
    return False


def overrides_method(options: Mapping[str, list[str]], endpoint: str) -> bool:
    """Tell whether an API call asks the server to take it for another method.

    A method override (the ``X-HTTP-Method-Override`` header and its kin, a
    ``_method`` field or query parameter) makes the method the gate reads
    meaningless.

    Args:
        options: The call's options.
        endpoint: The endpoint as given.

    Returns:
        Whether a header, a field or the endpoint's query string does so.
    """
    headers = option_values(options, "-H", "--header")
    if any(METHOD_OVERRIDE.fullmatch(h.partition(":")[0].strip()) for h in headers):
        return True
    fields = option_values(options, "-f", "--raw-field", "-F", "--field", "--form")
    keys = [f.partition("=")[0] for f in fields]
    query = endpoint.partition("#")[0].partition("?")[2]
    keys += [k for k, _ in urllib.parse.parse_qsl(query, keep_blank_values=True)]
    return any(k.strip().lower() == METHOD_PARAMETER for k in keys)


def holds_arguments(word: str) -> bool:
    """Tell whether an unexpanded word may stand for several arguments of a call.

    ``gh api "${ARGS[@]}"`` and ``gh api $ARGS`` may hold a method; ``gh api
    "$URL"`` holds an endpoint and is a read.

    Args:
        word: One of the call's words.

    Returns:
        Whether it holds a whole array (``${X[@]}``), all arguments of a
        function (``$@``) or what ``xargs`` appends, or is a variable named
        for arguments (``$ARGS``, ``$API_OPTS``, ``$flags``).
    """
    name = r"(?:\w*_)?(?:args?|arguments|opts?|options|flags|params)"
    several = r"\$[@*]|\$\{(?:\w+\[)?[@*]|`xargs input`[.]{3}"
    named = re.fullmatch(rf"\$\{{?{name}\}}?", word, re.IGNORECASE)
    return bool(named or re.search(several, word))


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


# Writes that no profile allows through gh api (#123): admin settings,
# secrets, access, webhooks, keys, merges and deletes. Each route is below
# repos/<owner>/<repo>/ (or repositories/<id>/), matched in any case, with the
# methods it is denied for and what it would change. The routes are GitHub's
# own, part by part, so that an unexpanded part (see may_be_route) of an
# ordinary call doesn't make it look like one
WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
PUT_DELETE = frozenset({"PUT", "DELETE"})
PATCH_DELETE = frozenset({"PATCH", "DELETE"})
POST = frozenset({"POST"})


def _route(pattern: str) -> re.Pattern[str]:
    """Compile a route pattern, anchored and in any case.

    Args:
        pattern: The pattern, without anchors.

    Returns:
        The compiled pattern.
    """
    return re.compile(rf"^(?:{pattern})$", re.IGNORECASE)


SECRETS = r"(?:actions|agents|dependabot|codespaces)/(?:secrets|variables)"
PROTECTION = (
    r"(?:required_status_checks(?:/contexts)?|enforce_admins|required_pull_request_reviews"
    r"|required_signatures|restrictions(?:/(?:apps|teams|users))?)"
)
ENVIRONMENT = r"(?:secrets|variables|deployment-branch-policies|deployment_protection_rules)"
# Actions permissions, runner tokens and OIDC claims (credentials and access)
ACTIONS_ADMIN = (
    r"actions/(?:permissions(?:/[^/]+){0,2}"
    r"|runners/(?:registration-token|remove-token|generate-jitconfig)"
    r"|runner-groups(?:/[^/]+(?:/(?:repositories|runners)(?:/[^/]+)?)?)?"
    r"|oidc/customization/[^/]+)"
)
DENIED_REPO_ROUTES: tuple[tuple[re.Pattern[str], frozenset[str], str], ...] = (
    (_route(r"pulls/[^/]+/merge(?:-async)?"), frozenset({"PUT"}), "a merge"),
    (_route(r"merges|merge-upstream"), POST, "a merge"),
    (_route(rf"branches/.+/protection(?:/{PROTECTION})?"), WRITES, "branch protection"),
    (_route(r"tags/protection(?:/[^/]+)?"), WRITES, "tag protection"),
    (_route(r"rulesets"), POST, "a ruleset"),
    (_route(r"rulesets/[^/]+"), PUT_DELETE, "a ruleset"),
    (_route(r"environments/[^/]+"), PUT_DELETE, "an environment"),
    (_route(rf"environments/[^/]+/{ENVIRONMENT}(?:/[^/]+)?"), WRITES, "an environment"),
    (_route(rf"{SECRETS}(?:/[^/]+)?"), WRITES, "a secret or variable"),
    (_route(ACTIONS_ADMIN), WRITES, "Actions permissions or credentials"),
    (_route(r"collaborators/[^/]+"), PUT_DELETE, "repository access"),
    (_route(r"invitations/[^/]+"), PATCH_DELETE, "repository access"),
    (_route(r"hooks"), POST, "a webhook"),
    (_route(r"hooks/[^/]+(?:/config)?"), PATCH_DELETE, "a webhook"),
    (_route(r"hooks/[^/]+/(?:tests?|pings|deliveries/[^/]+/attempts)"), POST, "a webhook"),
    (_route(r"keys"), POST, "a deploy key"),
    (_route(r"keys/[^/]+"), frozenset({"DELETE"}), "a deploy key"),
    (_route(r"transfer"), POST, "a repository transfer"),
    (
        _route(r"vulnerability-alerts|automated-security-fixes|private-vulnerability-reporting"),
        PUT_DELETE,
        "security settings",
    ),
    (_route(r""), PATCH_DELETE, "repository settings"),
    (_route(r"releases/[^/]+"), frozenset({"DELETE"}), "a release"),
    # Publishing through PATCH releases/<id>: see profile_gate.publish_actions
    (_route(r"releases"), POST, "a release"),
    (_route(r"releases/[^/]+/assets"), POST, "a release's files"),
    (_route(r"releases/assets/[^/]+"), WRITES, "a release's files"),
    (
        _route(r"actions/runs/[^/]+/(?:pending_deployments|deployment_protection_rule)"),
        POST,
        "a deployment's approval",
    ),
    (_route(r"secret-scanning/push-protection-bypasses"), POST, "push protection"),
    (_route(r"code-scanning/default-setup|code-quality/setup"), PATCH_DELETE, "security settings"),
    (_route(r"immutable-releases"), PUT_DELETE, "security settings"),
    (_route(r"actions/workflows/[^/]+/(?:en|dis)able"), PUT_DELETE, "whether a workflow runs"),
)
# An edit of a release, and its keys that publish it or make it the latest one
RELEASE_ROUTE = _route(r"(?:repos/[^/]+|repositories)/[^/]+/releases/\d+")
PUBLISHING_KEYS = frozenset({"draft", "make_latest"})
# Whole endpoints outside a repository's routes. organizations/<id> is orgs/<o> by
# ID (with "team" for "teams"); enterprises/<e> has the same admin routes
ADMIN_OWNER = r"(?:orgs|organizations|enterprises)/[^/]+"
ORG_ADMIN = (
    r"hooks(?:/[^/]+(?:/(?:config|tests?|pings|deliveries/[^/]+/attempts))?)?"
    r"|rulesets(?:/[^/]+)?|members/[^/]+|memberships/[^/]+"
    r"|teams?(?:/[^/]+(?:/(?:repos|members|memberships)(?:/[^/]+){0,2})?)?"
    r"|outside_collaborators/[^/]+|invitations(?:/[^/]+)?"
    rf"|{SECRETS}(?:/[^/]+(?:/repositories(?:/[^/]+)?)?)?|{ACTIONS_ADMIN}"
    r"|security-managers/teams/[^/]+|organization-roles(?:/(?:teams|users)/[^/]+)?(?:/[^/]+)?"
    r"|personal-access-token(?:-request)?s(?:/[^/]+)?"
)
DENIED_ROUTES: tuple[tuple[re.Pattern[str], frozenset[str], str], ...] = (
    (_route(ADMIN_OWNER), PATCH_DELETE, "organisation settings"),
    (_route(rf"{ADMIN_OWNER}/(?:{ORG_ADMIN})"), WRITES, "organisation access, secrets or webhooks"),
    (
        _route(r"teams/[^/]+(?:/(?:repos|members|memberships)(?:/[^/]+){0,2})?"),
        WRITES,
        "team access",
    ),
    (_route(r"user/(?:keys|gpg_keys|ssh_signing_keys)(?:/[^/]+)?"), WRITES, "a key"),
    (_route(r"user/installations/[^/]+/repositories/[^/]+"), WRITES, "app access"),
    (_route(r"agents/repos/[^/]+/[^/]+/pulls/[^/]+/agent-merge"), WRITES, "a merge"),
    (_route(r"app-manifests/[^/]+/conversions"), POST, "an app's credentials"),
    (_route(r"user/memberships/orgs/[^/]+"), WRITES, "organisation access"),
    (_route(r"user/repository_invitations/[^/]+"), WRITES, "repository access"),
    (
        _route(r"user/codespaces/secrets/[^/]+(?:/repositories(?:/[^/]+)?)?"),
        WRITES,
        "a secret",
    ),
)
# A repository, organisation or enterprise itself. PATCH and DELETE are in the tables;
# gh sends a POST without -X, which GitHub may take for a PATCH. Not in the tables,
# since there "repos/$R/issues" may be one, with $R as the owner
OWN_ROUTE = _route(rf"repos/[^/]+/[^/]+|repositories/[^/]+|{ADMIN_OWNER}")
# Words of a route that changes merges, protection, secrets, access or settings:
# a write to such a route is denied even if the tables above don't list it, since
# GitHub adds routes
SENSITIVE = re.compile(
    r"merge|protect|secret|variable|hook|ruleset|collaborat|environment|delet|transfer"
    r"|token|credential|permission|access|invit|member|bypass|suspend|(?:interaction|retention|storage)-limit"
    r"|polic(?:y|ies)|configuration|customization|billing|registr|immutable|visibility|able_all|setup|propert(?:y|ies)$"
    r"|pending_deployments|preferences|content_exclusion|ai-scan|hosted-runner|^runner$"
    r"|(?:setting|role)s?$|(?:^|[_-])keys?$",
    re.IGNORECASE,
)
# Routes that end in a name users choose (a file, branch, label, workflow, ...),
# whose words say nothing about the route: the group is what counts
NAMED = (
    r"(?:contents|statuses|labels|git/refs|pulls/[^/]+/artifacts|dependabot/updates)/.*"
    r"|branches/.+/rename|commits/.+/comments|actions/workflows/[^/]+(?P<rest>(?:/.*)?)"
)
NAMED_ROUTES = re.compile(rf"^(?:{NAMED})$", re.IGNORECASE)
# The same behind a leading variable, which may hold parts of the route
NAMED_LATER = re.compile(rf"(?:^|/)(?:{NAMED})$", re.IGNORECASE)
# Names of owners, repositories and packages in endpoints outside a repository's routes
OWNER_NAMES = re.compile(
    r"(?:^|/)(?:(?:repos|user/starred|user/subscriptions|packages)/[^/]+/[^/]+"
    r"|(?:orgs|organizations|enterprises|users|blocks|following)/[^/]+)",
    re.IGNORECASE,
)


def sensitive_part(endpoint: str) -> str | None:
    """Find a part of a write's endpoint that names something agents never change.

    The fallback for routes that ``DENIED_ROUTES`` and
    ``DENIED_REPO_ROUTES`` don't list (``SENSITIVE``). Names of owners,
    repositories, files, branches, labels and workflows don't count.

    Args:
        endpoint: The normalised endpoint, unexpanded parts marked
            (``UNEXPANDED``).

    Returns:
        The part, or None. An unexpanded repository part may stand for the
        owner or for ``<owner>/<repo>``: the part must be there both ways.
    """
    parts = endpoint.split("/")
    named, first = NAMED_ROUTES, parts[0].lower()
    if UNEXPANDED in first:
        if names_route(parts):
            return None
        named, rests = NAMED_LATER, ["/".join(parts[1:])]
    elif first in ("repos", "repositories"):
        below = 1 + API_PREFIXES[first]
        rests = ["/".join(parts[below:])]
        if below == 3 and UNEXPANDED in "".join(parts[1:2]):
            rests = [*filter(None, rests), "/".join(parts[2:])]
    elif len(parts) == 1:
        # No such route; most likely the rest of an endpoint cut at a substitution
        return None
    else:
        rests = [OWNER_NAMES.sub("", endpoint)]
    found = [_first_sensitive(named.sub(_named_rest, rest)) for rest in rests]
    return found[0] if all(found) else None


def _named_rest(m: re.Match[str]) -> str:
    """Keep what follows the name in a match of ``NAMED``.

    Args:
        m: The match.

    Returns:
        The route's parts after the name, if it has any.
    """
    return m["rest"] or ""


def _first_sensitive(path: str) -> str | None:
    """Find the first part of a path that holds a word of ``SENSITIVE``.

    Args:
        path: The path.

    Returns:
        The part, or None.
    """
    return next((part for part in path.split("/") if SENSITIVE.search(part)), None)


# The repository routes as rules for may_be_route (the kind is unused there)
DENY_RULES: tuple[tuple[re.Pattern[str], frozenset[str], Kind], ...] = tuple(
    (p, ms, "push") for p, ms, _ in DENIED_REPO_ROUTES
)


def api_denial(endpoint: str, method: str) -> str | None:
    """Tell what a ``gh api`` write that no profile allows would change.

    Args:
        endpoint: The normalised endpoint (see ``gh_endpoint``).
        method: The HTTP method, upper case.

    Returns:
        What it would change (e.g. ``a webhook``), or None if the write isn't
        denied here. DELETE, denied on every endpoint, is checked before.
    """
    for pattern, methods, what in DENIED_ROUTES:
        if method in methods and pattern.match(endpoint):
            return what
    m = re.match(r"^(?:repos/[^/]+/[^/]+|repositories/[^/]+)(?:/(.*))?$", endpoint, re.I)
    if m:
        for pattern, methods, what in DENIED_REPO_ROUTES:
            if method in methods and pattern.match(m[1] or ""):
                return what
    # With an unexpanded part, sensitive_doubt asks instead
    if method not in WRITES or mark_unexpanded(endpoint) != endpoint:
        return None
    if OWN_ROUTE.match(endpoint):
        return "settings"
    part = sensitive_part(endpoint)
    return part and f"{part!r}, which the gate takes for settings, secrets, access or merges"


def check_denied_expanded(options: Mapping[str, list[str]], positionals: Sequence[str]) -> None:
    """Make sure an unexpanded word can't hide a denied ``gh api`` write.

    Routes below a repository are checked by ``check_api_expanded`` with
    ``DENY_RULES``. This check covers the rest: an unexpanded method may be
    DELETE on any endpoint, and an unexpanded part of an organisation, team
    or user endpoint may name a denied route.

    Args:
        options: The call's options.
        positionals: The call's positional arguments; the first is the
            endpoint.

    Raises:
        GateError: If the call may be a denied write.
    """
    every = [*positionals, *options, *(v for vs in options.values() for v in vs)]
    known = api_methods(options, GH_API_BODY_OPTIONS)
    if known is None:
        method = option_values(options, "-X", "--method")[-1]
        raise GateError(f"cannot tell what gh does: {method!r} isn't expanded")
    cut = any(cut_at_substitution([w]) for w in every)
    methods = None if cut else known
    rules: list[tuple[re.Pattern[str], frozenset[str], Kind]] = [
        (p, ms, "push") for p, ms, _ in DENIED_ROUTES
    ]
    open_end = cut_at_substitution(positionals[:1])
    for endpoint in gh_endpoints(mark_unexpanded(positionals[0])):
        if UNEXPANDED not in endpoint:
            continue
        parts = endpoint.split("/")
        # A leading variable stands for a repository (check_api_expanded),
        # for the start of a denied route or for the whole endpoint
        whole = len(parts) == 1 and not open_end
        gated = [r for r in rules if methods is None or methods & r[1]]
        if (
            whole
            or (UNEXPANDED in parts[0] and may_end_route(parts[1:], gated))
            or (
                parts[0].lower() in ADMIN_ROOTS
                and may_be_top_route(endpoint, methods, rules, open_end)
            )
        ):
            word = next((w for w in every if "$" in w or "`" in w), positionals[0])
            raise GateError(f"cannot tell what gh does: {word!r} isn't expanded")


def _may_be_own_route(endpoint: str) -> bool:
    """Tell whether an endpoint with unexpanded parts ends in a repository's or owner's name.

    Args:
        endpoint: The normalised endpoint, unexpanded parts marked.

    Returns:
        Whether it is ``OWN_ROUTE`` with an unexpanded last part, or
        ``repos/$R``; not ``repos/$R/issues``, an everyday call.
    """
    name = endpoint.rpartition("/")[2]
    own = OWN_ROUTE.match(endpoint) or re.fullmatch(r"repos/[^/]+", endpoint, re.IGNORECASE)
    return UNEXPANDED in name and own is not None


def sensitive_doubt(endpoint: str, methods: frozenset[str] | None) -> str | None:
    """Say why a write with unexpanded parts beside a sensitive one asks.

    A doubt only: the caller goes on checking, so that it hides no denial.

    Args:
        endpoint: The endpoint as given.
        methods: The methods the call may use, or None for any.

    Returns:
        The reason, or None if ``sensitive_part`` finds nothing and the
        endpoint can't be a repository or organisation itself, if it has no
        unexpanded part or if the call is a read.
    """
    if methods is not None and not methods & WRITES:
        return None
    readings = [e for e in gh_endpoints(mark_unexpanded(endpoint)) if UNEXPANDED in e]
    if any(map(_may_be_own_route, readings)):
        return f"cannot tell what gh does: {endpoint!r} isn't expanded, and may be settings"
    part = next(filter(None, map(sensitive_part, readings)), None)
    return part and (
        f"cannot tell what gh does: {endpoint!r} isn't expanded, and {part!r} may stand"
        " for settings, secrets, access or merges"
    )


# First parts of endpoints outside repositories that have denied routes
ADMIN_ROOTS = frozenset({"orgs", "organizations", "enterprises", "teams", "user"})


def may_be_top_route(
    endpoint: str,
    methods: frozenset[str] | None,
    rules: Sequence[tuple[re.Pattern[str], frozenset[str], Kind]],
    open_end: bool,
) -> bool:
    """Tell whether an endpoint with unexpanded parts may be a denied route outside repositories.

    Like ``may_be_route``, but for whole endpoints whose first part is
    literal: each unexpanded part stands for one path part.

    Args:
        endpoint: The normalised endpoint, with unexpanded parts marked.
        methods: The methods the call may use, or None for any.
        rules: The denied routes (``DENIED_ROUTES``).
        open_end: Whether a substitution cut the endpoint.

    Returns:
        Whether a value of the unexpanded parts makes it a denied route.
    """
    rules = [r for r in rules if methods is None or methods & r[1]]
    variants = [endpoint.split("/")]
    if open_end:
        variants = [[*v, *[UNEXPANDED] * k] for v in variants for k in range(MAX_UNEXPANDED_PARTS)]
    return any(_may_fill(variant, rules) for variant in variants)


# GraphQL mutations that pass: review threads, and the issue, PR and board
# edits that gh's own commands make too (a PR's base change asks, see
# profile_gate.graphql_actions); every other mutation is denied, except the
# ref changes in profile_gate.GRAPHQL_MUTATIONS, which ask
ALLOWED_MUTATIONS = frozenset(
    {
        "addPullRequestReviewThreadReply",
        "resolveReviewThread",
        "unresolveReviewThread",
        "addBlockedBy",
        "removeBlockedBy",
        "addSubIssue",
        "removeSubIssue",
        "reprioritizeSubIssue",
        "addProjectV2ItemById",
        "updateProjectV2ItemFieldValue",
        "clearProjectV2ItemFieldValue",
        "addLabelsToLabelable",
        "removeLabelsFromLabelable",
        "addAssigneesToAssignable",
        "removeAssigneesFromAssignable",
        "addComment",
        "addReaction",
        "removeReaction",
        "createIssue",
        "updateIssue",
        "closeIssue",
        "reopenIssue",
        "updateIssueComment",
        "updatePullRequest",
        "markPullRequestReadyForReview",
        "convertPullRequestToDraft",
        "createPullRequest",
        "closePullRequest",
        "reopenPullRequest",
        "requestReviews",
        "addPullRequestReview",
        "addPullRequestReviewThread",
        "submitPullRequestReview",
        "disablePullRequestAutoMerge",
        "markFileAsViewed",
        "unmarkFileAsViewed",
        "minimizeComment",
        "unminimizeComment",
        "addProjectV2DraftIssue",
        "archiveProjectV2Item",
        "unarchiveProjectV2Item",
        "updateProjectV2ItemPosition",
    }
)
GRAPHQL_TOKEN = re.compile(
    r'(?P<block>"""(?:\\"""|[^"]|"(?!""))*""")'
    r'|(?P<string>"(?:\\.|[^"\\\n])*")'
    r"|(?P<name>[_A-Za-z][_0-9A-Za-z]*)"
    r"|(?P<number>-?\d[\d.eE+-]*)"
    r"|(?P<spread>\.\.\.)"
    r"|(?P<punct>[!$&()\:=@\[\]{|}])"
    # Anything else, e.g. a loop's value the gate put in place of a GraphQL
    # variable ($id -> PRRT_kw-x): harmless in arguments, unreadable as a field
    r"|(?P<other>.)",
    re.DOTALL,
)
# Also a backslash before $: the shell's escape of a GraphQL variable
# ("mutation(\$id: ID!)" in double quotes), which the gate's text keeps
GRAPHQL_IGNORED = re.compile(r"(?:[\s,﻿]|#[^\n\r]*|\\(?=\$))+")


def graphql_tokens(text: str) -> list[tuple[str, str]]:
    """Split a GraphQL document into tokens, without strings and comments' content.

    Args:
        text: The document.

    Returns:
        The tokens as (kind, value): ``name``, ``punct``, ``spread``,
        ``string``, ``block``, ``number`` or ``other`` (any other character).
    """
    tokens: list[tuple[str, str]] = []
    i = 0
    while i < len(text):
        skip = GRAPHQL_IGNORED.match(text, i)
        if skip:
            i = skip.end()
            continue
        # The last group matches any character, so there is always a match
        m = cast("re.Match[str]", GRAPHQL_TOKEN.match(text, i))
        tokens.append((str(m.lastgroup), m[0]))
        i = m.end()
    return tokens


def _skip_group(tokens: Sequence[tuple[str, str]], i: int) -> int:
    """Skip a balanced ``(...)``, ``[...]`` or ``{...}`` group that starts at ``i``.

    Args:
        tokens: The tokens.
        i: The index of the opening token.

    Returns:
        The index after the closing token.

    Raises:
        ValueError: If the group isn't closed.
    """
    pairs = {"(": ")", "[": "]", "{": "}"}
    stack: list[str] = []
    while i < len(tokens):
        kind, value = tokens[i]
        if kind == "punct" and value in pairs:
            stack.append(pairs[value])
        elif kind == "punct" and value in pairs.values():
            if not stack or stack.pop() != value:
                raise ValueError("unbalanced")
            if not stack:
                return i + 1
        i += 1
    raise ValueError("unclosed")


def _skip_directives(tokens: Sequence[tuple[str, str]], i: int) -> int:
    """Skip directives (``@name`` with optional arguments) at ``i``.

    Args:
        tokens: The tokens.
        i: The index.

    Returns:
        The index after them.
    """
    while i + 1 < len(tokens) and tokens[i] == ("punct", "@") and tokens[i + 1][0] == "name":
        i += 2
        if i < len(tokens) and tokens[i] == ("punct", "("):
            i = _skip_group(tokens, i)
    return i


def _mutation_fields(tokens: Sequence[tuple[str, str]], i: int) -> tuple[list[str], int]:
    """Read the top-level fields of a mutation's selection set at ``i``.

    Args:
        tokens: The tokens.
        i: The index of the opening ``{``.

    Returns:
        The field names (aliases resolved) and the index after the set.

    Raises:
        ValueError: If the set holds a fragment or isn't well formed.
    """
    names: list[str] = []
    i += 1
    while i < len(tokens) and tokens[i] != ("punct", "}"):
        kind, value = tokens[i]
        if kind != "name":
            raise ValueError(f"cannot read the mutation's field {value!r}")
        name, i = value, i + 1
        if i + 1 < len(tokens) and tokens[i] == ("punct", ":") and tokens[i + 1][0] == "name":
            name, i = tokens[i + 1][1], i + 2
        names.append(name)
        if i < len(tokens) and tokens[i] == ("punct", "("):
            i = _skip_group(tokens, i)
        i = _skip_directives(tokens, i)
        if i < len(tokens) and tokens[i] == ("punct", "{"):
            i = _skip_group(tokens, i)
    if i >= len(tokens):
        raise ValueError("unclosed selection set")
    return names, i + 1


def mutation_fields(text: str) -> list[str]:
    """List the top-level fields of every mutation in a GraphQL document.

    Args:
        text: The document.

    Returns:
        The mutation field names (empty for queries and subscriptions).

    Raises:
        ValueError: If the document isn't GraphQL the gate can read, or a
            mutation holds a fragment, so its fields can't be told.
    """
    tokens = graphql_tokens(text)
    names: list[str] = []
    i = 0
    while i < len(tokens):
        kind, value = tokens[i]
        if (kind, value) == ("punct", "{"):
            i = _skip_group(tokens, i)
        elif kind == "name" and value in ("query", "mutation", "subscription", "fragment"):
            j = i + 1
            while j < len(tokens) and tokens[j] != ("punct", "{"):
                j = _skip_group(tokens, j) if tokens[j] == ("punct", "(") else j + 1
            if j >= len(tokens):
                raise ValueError(f"{value} without a selection set")
            if value == "mutation":
                found, i = _mutation_fields(tokens, j)
                names += found
            else:
                i = _skip_group(tokens, j)
        else:
            raise ValueError(f"cannot read the GraphQL document at {value!r}")
    return names


def graphql_variants(text: str) -> list[str]:
    r"""List the GraphQL documents a query text or JSON body may hold.

    Args:
        text: A query, or a JSON body (``{"query": ...}`` or a list of them).

    Returns:
        The queries of a valid JSON body; else the text, the text with
        ``\uXXXX`` escapes decoded and the ``"query"`` strings it holds.
    """
    variants = [text, re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), text)]
    try:
        body = json.loads(text)
    except ValueError:
        # Not strict JSON (e.g. with comments): its "query" strings, decoded
        for m in re.finditer(r'"query"\s*:\s*("(?:\\.|[^"\\])*")', text):
            with contextlib.suppress(ValueError):
                variants.append(json.loads(m[1]))
        return variants
    if not isinstance(body, (dict, list)):
        return variants
    # A JSON body: only its queries are GraphQL (json.loads decoded the escapes)
    items = body if isinstance(body, list) else [body]
    return [i["query"] for i in items if isinstance(i, dict) and isinstance(i.get("query"), str)]


def graphql_mutations(text: str) -> tuple[list[str], str]:
    """List the mutations a GraphQL query text or JSON body runs.

    Args:
        text: The query or body.

    Returns:
        The mutation field names the gate could read, and why a variant that
        may hold a mutation couldn't be read (empty if none).
    """
    names: list[str] = []
    doubt = ""
    for variant in graphql_variants(text):
        try:
            names += mutation_fields(variant)
        except ValueError as error:
            if re.search(r"\bmutation\b", variant):
                doubt = doubt or f"cannot read the GraphQL mutation: {error}"
    return list(dict.fromkeys(names)), doubt
