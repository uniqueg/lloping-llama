#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pyyaml>=6"]
# ///
"""Profile gate: apply repository profiles to ``gh``, ``glab`` and ``git`` commands.

A Claude Code ``PreToolUse`` hook for the Bash tool. It finds the actions in a
command that change a GitHub or GitLab repository (pushes, ref changes through
the API, merges), works out which repository each action targets, looks the
repository up in the overlay's ``profiles.yaml`` and answers ``deny`` or
``ask`` where the repository's profile doesn't allow the action. It never
answers ``allow``: an action the profile allows is left to the other
permission rules. In every profile, it denies force pushes and pushes to the
remote's default branch or another protected branch.

Repositories outside github.com are named ``host/path`` (GitLab paths may
have subgroups). A host that no entry names and that isn't an SSH alias of
github.com gets the ``contributor`` profile.

The path of ``profiles.yaml`` comes from the environment variable
``LLOPING_LLAMA_PROFILES``; without it, the hook does nothing.

The gate guards against mistakes, not against an adversary: it reads shell
syntax well enough for the commands agents write, and asks when it cannot tell
which repository a gated action targets.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import faulthandler
import fnmatch
import functools
import glob
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, NamedTuple, get_args

# The gate's parts, in modules next to this file: Python puts a script's
# directory first on sys.path, so they import when the hook runs as a script
from profile_gate_api import (
    ALLOWED_MUTATIONS,
    DENY_RULES,
    GH_API_BODY_OPTIONS,
    GLAB_API_BODY_OPTIONS,
    GRAPHQL_ROUTE,
    PUBLISHING_KEYS,
    RELEASE_ROUTE,
    api_denial,
    api_methods,
    check_api_expanded,
    check_denied_expanded,
    cut_at_substitution,
    gh_endpoints,
    graphql_mutations,
    graphql_tokens,
    holds_arguments,
    mark_unexpanded,
    overrides_method,
    without_leading_variables,
)
from profile_gate_common import (
    BODY_RUNNERS,
    COMMENT,
    GIT_BUILTINS,
    GIT_VALUE_OPTIONS,
    IDENTIFIER,
    SHELLS,
    GateError,
    Kind,
    command_name,
    option_values,
)
from profile_gate_git import git_findings, help_only
from profile_gate_guards import (
    body_file_denial,
    is_temp_root,
    is_temp_root_word,
    kube_denial,
    names_file,
    shared_target,
    temp_denial,
)
from profile_gate_input import (
    COUNT_WORD,
    EXPANSION,
    FILTER_FILE,
    FILTER_WORD,
    PLAIN,
    PROCESS,
    Written,
    feeders,
    file_names,
    has_substitution,
    join_substitutions,
    program,
    sent_files,
    substituted_files,
    written_files,
)
from profile_gate_switch import branch_doubt, may_switch
from profile_gate_syntax import (
    OPERATOR_CHARS,
    QUOTED,
    SEPARATORS,
    Nesting,
    Parens,
    heredoc_readers,
    split_operators,
)

CONFIG_ENV = "LLOPING_LLAMA_PROFILES"
STATE_ENV = "LLOPING_LLAMA_STATE_DIR"
PREFIX = "profile-gate: "

PROFILES = (
    "owner-sole",
    "owner-blessed-maintainer",
    "owner-shared",
    "maintainer",
    "developer",
    "contributor",
)
MAX_DEPTH = 5
MAX_SESSIONS = 50
GIT_TIMEOUT = 5.0
# Resolving an SSH host alias (ssh -G reads the configuration, no connection)
SSH_TIMEOUT = 5.0
# Listing a PR's files for guarded paths (merge_asks) calls the GitHub API
GH_TIMEOUT = 20.0
# Time for all file lists of one hook run, below the hook's timeout (60 s)
GH_BUDGET = 40.0
STARTED = time.monotonic()
# GitHub lists at most this many files of a PR; a longer PR can't be checked
MAX_PR_FILES = 3000
MAX_LISTED = 5
# Wildcards of guarded path patterns (merge_asks) as regular expressions
PATH_WILDCARDS = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}

ACTIONS: tuple[str, ...] = get_args(Kind)
Verdict = Literal["deny", "ask"]
# A simple command's words, whether it surely runs in the command line's own
# shell and whether it is steady (see ``command_list``)
Command = tuple[list[str], bool, bool]

# Operators after which the next command may not run, or runs in a subshell;
# a newline after one of them continues the command
CHAINS = frozenset({"&&", "||", "|", "|&"})
# Operators that run the command before them in a subshell
PIPES = frozenset({"|", "|&", "&"})
# $(...), <(...), >(...) without nested parentheses, `...`, and bash 5.3's
# ${ ...; } and ${| ...; } with at most one level of braces in it
SUBSTITUTION = re.compile(r"[$<>]\(|`([^`]*)`|\$\{[\s|]((?:[^{}]|\{[^{}]*\})*)\}")
# Where a quoted substitution stood in a word (see ``split_backquotes``)
CUT = "$ ( "
# Shell keywords (and fish's and/or/not) that may precede a command
KEYWORDS = frozenset(
    {"{", "}", "!", "if", "then", "do", "else", "elif", "while", "until"}
    | {"and", "or", "not", "begin"}
)
# Commands that run their arguments as a command: options that take a value
WRAPPERS: dict[str, frozenset[str]] = {
    "builtin": frozenset(),
    "command": frozenset(),
    "doas": frozenset({"-u", "-C"}),
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string", "-a", "--argv0"}),
    "exec": frozenset({"-a"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "nohup": frozenset(),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "sudo": frozenset(
        {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-T", "-U", "-R", "--chdir", "--chroot"}
    ),
    "time": frozenset({"-f", "-o"}),
    "timeout": frozenset({"-s", "--signal", "-k", "--kill-after"}),
    "xargs": frozenset({"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s"}),
    # zsh's precommand modifiers
    "noglob": frozenset(),
    "nocorrect": frozenset(),
    "-": frozenset(),
}
# Their short options with an optional value, which is the rest of the word
OPTIONAL_VALUES = {"xargs": {"-e", "-i", "-l"}}
# Their options whose value is split into words: options and the command
SPLIT_OPTIONS = {"env": {"-S", "--split-string"}}
# Their options that set the command's directory, and those that start it in
# one the gate can't tell (a login shell, a chroot)
CHDIR_OPTIONS = {"env": {"-C", "--chdir"}, "sudo": {"-D", "--chdir"}}
LOST_DIR_OPTIONS = {"sudo": {"-i", "--login", "-R", "--chroot"}}
# The last words of a command cut by a substitution in its directory (see
# ``join_directories``), and the commands with such options
DIR_VALUE = re.compile(r"(?:^| )(?:-\w*[CD] ?|--(?:chdir|git-dir|work-tree)[ =])\S*\$$")
DIR_COMMANDS = frozenset({"git", "gh", "glab", *CHDIR_OPTIONS})
# What xargs fills in: a word the gate treats as an unexpanded substitution
XARGS_INPUT = "`xargs input`"
# The same as more words of the command: any number, options too
XARGS_WORDS = f"{XARGS_INPUT}..."
# Wrappers whose first positional argument is not the command
WRAPPER_POSITIONALS = {"timeout": 1}
# mise's options that take a value, and its commands that run another one
MISE_VALUE_OPTIONS = frozenset(
    {"-C", "--cd", "-E", "--env", "-j", "--jobs", "-c", "--command", "--output", "--log-level"}
)
MISE_RUNNERS = frozenset({"exec", "x"})
# An array subscript ([i], [i+1], [key])
SUBSCRIPT = re.compile(r"\[[^\]]*\]")
# NAME=, NAME+= and NAME[...]= (groups: the name, the subscript, the +)
ASSIGNMENT = re.compile(rf"^({IDENTIFIER.pattern})({SUBSCRIPT.pattern})?(\+?)=")
# The value of an assignment the gate can't tell (NAME+=, NAME[...]=): it holds
# a $ that no variable expands, so the variable counts as unknown, and a space,
# so that it may be several words (see ``holds_spaces``)
UNKNOWN_VALUE = "$ "
# Names of the gated commands, and words that a gated call needs, for the
# quick filters (see ``mentions``)
GATED_NAMES = re.compile(r"\b(git|gh|glab)\b")
GATED_VERBS = re.compile(r"\b(push|merge|api|mr)\b")
# The same verbs as whole words, after an unknown command word (see ``hidden_command``)
GATED_VERB_WORDS = frozenset({"push", "merge", "api", "mr"})
# Quotes and backslashes, which the shell drops from a word (g""it is git)
UNQUOTE = re.compile(r"[\"'\\]")
# Escapes in $'...' that bash and zsh decode alike: \xH and \xHH, octal \N to
# \NNN (a byte, not NUL) and ANSI_C_LETTERS; any other escape (\x without a
# digit, \x{..}, \c, \u, \U, \N{..}, unknown letters) they read differently.
# Read strictly by _ansi_c_char; ANY_ESCAPE and _any_reading are the lenient
# reading of the same strings, for the quick filter: keep both in step
ANSI_C_ESCAPE = re.compile(r"\\(x[0-9A-Fa-f]{1,2}|[0-7]{1,3}|.)", re.DOTALL)
# Every escape either shell may decode in $'...', for the quick filter (see
# ``mentions`` and ANSI_C_ESCAPE)
ANY_ESCAPE = re.compile(
    r"\\(x\{[0-9A-Fa-f]+\}|x[0-9A-Fa-f]{1,2}|u[0-9A-Fa-f]{1,4}|U[0-9A-Fa-f]{1,8}|[0-7]{1,3}|.)",
    re.DOTALL,
)
# Characters taken out of a comment's text, so that it can't open a quote or
# continue on the next line (see ``split_heredocs``)
COMMENT_QUOTES = str.maketrans("'\"\\`", "    ")
ANSI_C_LETTERS = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}
# Builtins that assign the variables named in their arguments, besides read
# and unset
ARRAY_READERS = frozenset({"mapfile", "readarray", "getopts"})
# Command words that hold glob characters but name one command: test brackets
TEST_BRACKETS = frozenset({"[", "[["})
# A redirection target after >& or <& that writes no file: a descriptor or -
HARMLESS_DUPLICATE = re.compile(r"[0-9]+|-")

# Global options that change which repository and configuration git uses;
# passed on to the git commands that resolve the target repository
GIT_CONTEXT_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree"})
PUSH_VALUE_OPTIONS = frozenset({"--repo", "--receive-pack", "--exec", "-o", "--push-option"})
# Long options of git push that overwrite remote history
PUSH_FORCE_OPTIONS = ("--force", "--force-with-lease", "--force-if-includes", "--mirror")
# Push options that push every local branch
PUSH_ALL_OPTIONS = ("--all", "--branches")
# Branches that count as protected where the GitHub lookup fails or isn't
# possible (GitLab and other hosts); fixed, not configurable. Globs where
# "*" doesn't match "/"
PROTECTED_FALLBACK = ("main", "master", "dev", "release/*")
# Ruleset rules that keep a branch from direct pushes: a branch with one of
# them is protected (rules such as deletion or non_fast_forward, which
# rulesets often apply to all branches, don't count)
PROTECTING_RULES = frozenset(
    {"pull_request", "update", "required_status_checks", "required_deployments", "merge_queue"}
)
# Here-documents: <<WORD, <<-WORD, <<'WORD', <<"WORD", <<\WORD (not <<<)
HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([A-Za-z_][A-Za-z0-9_]*))")
HEREDOC_DELIMITER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Characters that may follow a here-document's delimiter word; anything else
# continues the word (<<E"OF"), which the gate doesn't read
HEREDOC_DELIMITER_END = frozenset(" \t\n;&|<>()")
# Marks that decode_quotes puts into the text (see ``mark_literals``): LITERAL
# after a $ that the shell keeps as it is ('$x', \$x), ESCAPED after an escaped
# $ in double quotes ("\$x"), whose backslash shlex keeps, NAME_END after a
# $name that a quote ends ($x"b"), and QUOTED after a $name in double quotes,
# whose value stays one word ("$x"). A known value (``Shell.variables``) holds
# marks only after a $, so checks that refuse a $ in it never see one. In a
# command itself, such a character only joins the text around it when the marks
# go, which makes the gate no less strict
LITERAL = "\x01"
ESCAPED = "\x02"
NAME_END = "\x03"
MARKS = str.maketrans("", "", LITERAL + ESCAPED + NAME_END + QUOTED)
# Stands for the spaces in the value of an unquoted variable, where the shell
# splits the word (see ``expand_words``)
SPLIT = "\x05"
# What ends a $name, though shlex may join what comes after it to the name
NAME_ENDERS = ('"', "'", "\\", "$")
# A backslash that the shell takes out of an unquoted here-document's body and
# of `...` before the inner shell reads the text (see ``unescape``)
INNER_ESCAPE = re.compile(r"\\([$`\\\n])")
# A $ that the shell may expand: one without a mark
EXPANDING = re.compile(rf"\$(?![{LITERAL}{ESCAPED}])")
# A redirection into a repository's .git directory
GIT_DIR_REDIRECTION = re.compile(r">[>|]?\s*[\"']?(?:[^\s;&|<>()\"']*/)?\.git(?:/|[\s\"';&|)]|$)")
# Shell keywords that open and close compound commands, whose parts may not run
BLOCK_OPENERS = frozenset({"if", "while", "until", "for", "select", "case"})
BLOCK_CLOSERS = frozenset({"fi", "done", "esac"})
# Words that start or end a block or group: a pipeline or & next to one
# joins all of its commands (see ``concurrent_commands``)
GROUP_WORDS = BLOCK_OPENERS | BLOCK_CLOSERS | {"{", "}", "then", "do", "else", "elif"}
# Words that start a compound command: after ``coproc NAME``, they make NAME
# the coprocess's name (``coproc ship { ...; }``), not its command
COMPOUND_STARTS = BLOCK_OPENERS | {"{", "[["}
# Variables that decide which repository and settings git reads; the
# GIT_CONFIG prefix covers GIT_CONFIG, GIT_CONFIG_GLOBAL, GIT_CONFIG_COUNT, ...
# A deliberate, best-effort subset: others that change what git reads
# (GIT_OBJECT_DIRECTORY, GIT_CEILING_DIRECTORIES, PATH, GIT_EXEC_PATH, ...)
# aren't checked; the docs' Limits say so
GIT_ENV_NAMES = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_NAMESPACE", "HOME"}
    | {"XDG_CONFIG_HOME"}
)
GIT_ENV_PREFIXES = ("GIT_CONFIG",)
# Openers of blocks that may run their commands more than once
LOOP_OPENERS = frozenset({"while", "until", "for", "select"})
# Reserved words of bash that may stand before a block's opener or closer
# (``do if ...``, ``then while ...``); fish's and/or/not are commands in bash,
# so a ``done`` after them is an argument
LEADING_KEYWORDS = frozenset({"{", "!", "then", "do", "else", "elif", "time"})
# Words that may stand before a group's ``{`` or fish's ``begin``: the
# leading keywords and fish's and/or/not (a group opener after them only
# makes the group conditional, never less so)
GROUP_PREFIXES = LEADING_KEYWORDS | {"begin", "and", "or", "not"}
# Fish's conditional prefixes: the command after them may not run
FISH_CONDITIONS = frozenset({"and", "or"})
# Words after which a literal git starts a command, for literal_git_denials
LITERAL_PREFIXES = KEYWORDS | GROUP_PREFIXES | {"command", "exec", "env", "nohup", "sudo"}
# Git options whose separate value is a path, where the shell expands a leading ~
GIT_PATH_OPTIONS = frozenset({"-C", "--git-dir", "--work-tree"})
# Most commands that the ``for`` loops of a command line may add by unrolling
MAX_LOOP_COMMANDS = 256
# Checks of quoted substitutions with other values of their variables, in a
# whole command line: they multiply with each nesting level
MAX_RECHECKS = 200
# Commands that change the working directory
DIR_CHANGERS = frozenset({"cd", "pushd", "popd"})
# Words that may stand before ``function`` (``time``, ``!``, ``then``, ...)
FUNCTION_PREFIXES = LEADING_KEYWORDS | KEYWORDS
# Signals whose traps run between a line's commands, in its shell (zsh's
# ZERR is bash's ERR), and zsh's functions that run as such traps
MID_LINE_SIGNALS = frozenset({"DEBUG", "ERR", "ZERR", "RETURN"})
MID_LINE_TRAP_FUNCTIONS = frozenset({"TRAPDEBUG", "TRAPZERR", "TRAPERR", "TRAPRETURN"})
# Commands that a mid-line trap may run without changing the directory or
# variables (printf only without -v)
HARMLESS_TRAP_COMMANDS = frozenset({":", "true", "false", "echo", "printf", "rm", "test", "["})
# Values that turn a boolean git setting off
FALSE_VALUES = frozenset({"false", "no", "off", "0"})
# Line ends that continue a command on the next line
CONTINUATIONS = ("|", "&&", "||", "|&", "\\")
# A brace expansion ({a,b}, {1..3}), which may turn into a forced refspec
BRACE_EXPANSION = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")
# An expansion that may add an option to an API call: {a,-X} and ${A:-b -X} in
# the endpoint, and -{X,f} or a ${ that the reader splits in any word
HIDDEN_OPTION = re.compile(r"\{[^{}]*,-|\{-[^{}]*,|\$\{[^}]*\s")
OPEN_EXPANSION = re.compile(r"^-[^=\s]*\{[^{}]*,|\$\{[^}]*$")
# Characters that start a substitution, whose output the gate can't know
SUBSTITUTION_CHARS = frozenset("$`")
# Characters that make a word a glob, which the shell may expand to file names
GLOB_CHARS = frozenset("*?[")
# Glob characters of a gh api endpoint: its ? starts the query string
ENDPOINT_GLOB_CHARS = GLOB_CHARS - {"?"}
GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})
# Hosts that an SSH alias of GitHub resolves to
GITHUB_SSH_HOSTS = frozenset({"github.com", "ssh.github.com"})
# A host name that may be passed to ssh -G
SSH_HOST = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_.-]*")
VARIABLE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
# An argument of a function or script, which bash splits if it isn't quoted
FUNCTION_ARGUMENT = re.compile(r"\$(?:[1-9]|\{[1-9]\d*\})")
# Any expansion in a field ($1, ${x:0:9}, ${x[0]}), and what xargs fills in
FIELD_EXPANSION = re.compile(rf"\$[\w{{@*]|{XARGS_INPUT}")
# The same as VARIABLE with the marks after the name, which go with it
MARKED_VARIABLE = re.compile(rf"{VARIABLE.pattern}{NAME_END}?{QUOTED}?")

GH_PR_MERGE_VALUE_OPTIONS = frozenset(
    {
        "-R",
        "--repo",
        "-b",
        "--body",
        "-F",
        "--body-file",
        "-t",
        "--subject",
        "-A",
        "--author-email",
        "--match-head-commit",
    }
)
GH_API_VALUE_OPTIONS = frozenset(
    {
        "-X",
        "--method",
        "-f",
        "--raw-field",
        "-F",
        "--field",
        "-H",
        "--header",
        "--input",
        "-q",
        "--jq",
        "-t",
        "--template",
        "--hostname",
        "--cache",
        "-p",
        "--preview",
    }
)
GH_API_FIELD_OPTIONS = frozenset({"-f", "--raw-field", "-F", "--field"})
# Options whose values can't change the method, endpoint or target of a gh
# api call: an unexpanded value there needs no ask (fields are checked apart)
GH_API_TEXT_OPTIONS = GH_API_FIELD_OPTIONS | {
    "-H",
    "--header",
    "--input",
    "-q",
    "--jq",
    "-t",
    "--template",
    "--cache",
    "-p",
    "--preview",
}
# Larger GraphQL query files ask rather than being read
MAX_QUERY_BYTES = 1_000_000
# gh picks the default repository from these remotes, in this order
GH_REMOTE_ORDER = ("upstream", "github", "origin")
# Body files that gh api may read (-F key=@file, --input file) must be in one
# of these folders: Claude Code's temporary folder (the sandbox's $TMPDIR and
# the scratchpads) and the folders this variable names (colon-separated,
# absolute or ~/)
FILE_ROOTS_ENV = "PROFILE_GATE_FILE_ROOTS"
_UID = os.getuid() if hasattr(os, "getuid") else 0
# Claude Code's own folder there, with copies of files that any session edits
CLAUDE_OWN = "bash-edit-diff"
CLAUDE_TMP = Path("/tmp") / f"claude-{_UID}"  # noqa: S108 (the fixed folder Claude Code uses)
# Paths that name the standard input, which the hook can't read
STDIN_PATHS = frozenset({"-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"})
# Hidden folders that body files may be in (repository content)
BODY_HIDDEN_ALLOWED = frozenset({".git", ".github"})
GRAPHQL_MUTATIONS: dict[str, Kind] = {
    "mergePullRequest": "merge",
    "enablePullRequestAutoMerge": "merge",
    "mergeBranch": "merge",
    "createRef": "push",
    "updateRef": "push",
    "updateRefs": "push",
    "deleteRef": "push",
    "createCommitOnBranch": "push",
    "updatePullRequestBranch": "push",
    # Creates a branch with the revert commit (for the revert PR)
    "revertPullRequest": "push",
    # Adds the PR to the merge queue, which merges it
    "enqueuePullRequest": "merge",
    # Creates a branch linked to an issue
    "createLinkedBranch": "push",
}
# REST routes below repos/<owner>/<repo>/, matched in any case
API_RULES: tuple[tuple[re.Pattern[str], frozenset[str], Kind], ...] = (
    (re.compile(r"^pulls/\d+/merge$", re.I), frozenset({"PUT"}), "merge"),
    (re.compile(r"^merges$", re.I), frozenset({"POST"}), "merge"),
    (re.compile(r"^git/refs(/.*)?$", re.I), frozenset({"POST", "PATCH", "DELETE"}), "push"),
    (re.compile(r"^contents/.+$", re.I), frozenset({"PUT", "DELETE"}), "push"),
    (re.compile(r"^branches/.+/rename$", re.I), frozenset({"POST"}), "push"),
    (re.compile(r"^pulls/\d+/update-branch$", re.I), frozenset({"PUT"}), "push"),
    # Syncs a fork's branch with its upstream
    (re.compile(r"^merge-upstream$", re.I), frozenset({"POST"}), "push"),
    # Edits a release (see publish_actions for publishing one)
    (re.compile(r"^releases/\d+$", re.I), frozenset({"PATCH"}), "push"),
)
URL_PATTERNS = (
    # ssh://, git://, https://, with optional user and port
    re.compile(r"^[a-z][a-z0-9+.-]*://(?:[^@/]+@)?(?P<host>[^:/]+)(?::\d+)?/(?P<path>.*)$"),
    # scp-like: git@github.com:owner/repo.git
    re.compile(r"^(?:[^@/]+@)?(?P<host>[^:/]+):(?P<path>[^/].*)$"),
)

# Variables that set glab's GitLab host, in glab's order
GITLAB_HOST_ENVS = ("GITLAB_HOST", "GITLAB_URI", "GITLAB_URL", "GL_HOST")
DEFAULT_GITLAB_HOST = "gitlab.com"
GLAB_REPO_FLAGS = ("-R", "--repo")
GLAB_REPO_OPTIONS = frozenset(GLAB_REPO_FLAGS)
GLAB_MR_MERGE_VALUE_OPTIONS = GLAB_REPO_OPTIONS | {"-m", "--message", "--sha", "--squash-message"}
GLAB_MR_CREATE_VALUE_OPTIONS = GLAB_REPO_OPTIONS | {
    "-a",
    "--assignee",
    "--attach",
    "-d",
    "--description",
    "--description-file",
    "-H",
    "--head",
    "-l",
    "--label",
    "-m",
    "--milestone",
    "-i",
    "--related-issue",
    "--reviewer",
    "-s",
    "--source-branch",
    "-b",
    "--target-branch",
    "--template",
    "-t",
    "--title",
}
GLAB_MR_FOR_VALUE_OPTIONS = GLAB_REPO_OPTIONS | {"-b", "--target-branch", "-l", "--label"}
GLAB_RELEASE_CREATE_VALUE_OPTIONS = GLAB_REPO_OPTIONS | {
    "-a",
    "--assets-links",
    "-m",
    "--milestone",
    "-n",
    "--name",
    "-N",
    "--notes",
    "-F",
    "--notes-file",
    "-r",
    "--ref",
    "-D",
    "--released-at",
    "-T",
    "--tag-message",
}
# glab commands that push or create refs on the project they act on
GLAB_PUSH_COMMANDS: dict[tuple[str, ...], frozenset[str]] = {
    ("mr", "rebase"): GLAB_REPO_OPTIONS,
    ("mr", "for"): GLAB_MR_FOR_VALUE_OPTIONS,
    ("release", "create"): GLAB_RELEASE_CREATE_VALUE_OPTIONS,
    ("stack", "sync"): GLAB_REPO_OPTIONS,
}
GLAB_API_VALUE_OPTIONS = frozenset(
    {
        "-F",
        "--field",
        "--form",
        "-H",
        "--header",
        "--hostname",
        "--input",
        "-X",
        "--method",
        "--output",
        "--placeholder",
        "-f",
        "--raw-field",
    }
)
# Placeholders that glab fills from the repository of the working directory
GLAB_PLACEHOLDERS = frozenset({"id", "fullpath", "namespace", "repo", "group", "user", "username"})
# GitLab REST routes below projects/<id>/ that merge or change refs
GITLAB_API_RULES: tuple[tuple[re.Pattern[str], frozenset[str], Kind], ...] = (
    (re.compile(r"^merge_requests/\d+/merge$"), frozenset({"PUT"}), "merge"),
    (
        re.compile(r"^merge_requests/\d+/merge_when_pipeline_succeeds$"),
        frozenset({"POST", "PUT"}),
        "merge",
    ),
    (re.compile(r"^merge_trains/merge_requests/\d+$"), frozenset({"POST"}), "merge"),
    (re.compile(r"^merge_requests/\d+/rebase$"), frozenset({"PUT"}), "push"),
    (re.compile(r"^repository/branches(/.*)?$"), frozenset({"POST", "DELETE"}), "push"),
    (re.compile(r"^repository/merged_branches$"), frozenset({"DELETE"}), "push"),
    (re.compile(r"^repository/tags(/.*)?$"), frozenset({"POST", "DELETE"}), "push"),
    (re.compile(r"^repository/files/.+$"), frozenset({"POST", "PUT", "DELETE"}), "push"),
    (
        re.compile(r"^repository/commits(/[^/]+/(cherry_pick|revert))?$"),
        frozenset({"POST"}),
        "push",
    ),
    (re.compile(r"^repository/submodules/.+$"), frozenset({"PUT"}), "push"),
    # Commits the changelog to a branch
    (re.compile(r"^repository/changelog$"), frozenset({"POST"}), "push"),
    # Creates the release's tag if it doesn't exist
    (re.compile(r"^releases$"), frozenset({"POST"}), "push"),
)
# A PATCH of a PR, gated where it may set the base (see gh_api)
PULL_BASE_RULE: tuple[re.Pattern[str], frozenset[str], Kind] = (
    re.compile(r"^pulls/\d+$", re.I),
    frozenset({"PATCH"}),
    "push",
)
# Options whose values only carry text (titles, bodies): an unexpanded value
# there can't change what the gate checks
GLAB_TEXT_OPTIONS = frozenset(
    {
        "-a",
        "--assignee",
        "-d",
        "--description",
        "-l",
        "--label",
        "-m",
        "--message",
        "--milestone",
        "-n",
        "--name",
        "-N",
        "--notes",
        "--tag-message",
        "--reviewer",
        "-t",
        "--title",
        "--squash-message",
        "-f",
        "--raw-field",
        "-F",
        "--field",
        "--placeholder",
        "--output",
    }
)


@dataclass(frozen=True)
class Action:
    """An action in a command that the gate checks.

    Attributes:
        kind: ``push`` (pushes and other ref changes) or ``merge``.
        repos: The repositories the action may target (``owner/repo``, or
            ``host/path`` outside github.com, e.g. ``host/group/sub/repo``);
            the strictest one counts.
        what: A short description for messages, e.g. ``git push``.
        force: Whether the push may overwrite remote history (``--force``,
            ``-f``, ``--force-with-lease``, ``--mirror``, ``+refspec``).
    """

    kind: Kind
    repos: tuple[str, ...]
    what: str
    force: bool = False


@dataclass(frozen=True)
class Denied(Action):
    """An action that no profile allows (``gh api`` admin writes, #123).

    Attributes:
        reason: Why, shown to the user and the agent.
    """

    reason: str = ""


@dataclass(frozen=True)
class Asked(Action):
    """An action that asks in every profile (risky git options, #159).

    Attributes:
        reason: Why, shown to the user and the agent.
    """

    reason: str = ""


@dataclass(frozen=True)
class Decision:
    """A verdict on one action.

    Attributes:
        verdict: ``deny`` or ``ask``.
        reason: Why, shown to the user and the agent.
    """

    verdict: Verdict
    reason: str


@dataclass
class Shell:
    """What earlier commands of the same command line set up.

    Attributes:
        variables: Shell variables assigned on their own (``S=/tmp/x``) or
            exported, with their values expanded; used to resolve ``$S`` in
            later commands.
        remotes: Remotes added with ``git remote add`` (or changed with
            ``git remote set-url``): name to URLs. Consulted only when git
            can't resolve a remote yet, e.g. in a repository that the same
            command line creates, and next to the URLs git reports.
        remote_config: Whether an earlier ``git config`` wrote ``remote.*``
            or ``url.*`` keys, so that git's answers may be outdated.
        alias_config: Whether an earlier ``git config`` wrote ``alias.*``
            keys, which can't be looked up before the command runs.
        env_change: Whether a command changed git's environment so far
            (``GIT_ENV_NAMES``): assigned, exported, un-exported or unset
            such a variable, ran ``env -u`` or ``env -i``, or turned on
            ``set -a``, so that the gate's git calls may read another
            repository or other settings than git does.
        exported: Variables exported earlier in the command line, which the
            commands after it see in their environment.
        unrolled: How many commands unrolling ``for`` loops has added so far,
            limited to ``MAX_LOOP_COMMANDS`` for the whole command line.
        compound: Whether another command runs before the current one or
            alongside it (an earlier command of a list or a shell string, a
            pipeline or ``&`` in the line, a substitution, a loop or a
            here-document body read as commands, with other commands), so
            that it may change a file, the current branch or other local
            state before a gated command reads it. Commands after it don't
            count; comments aren't commands. A push of the current branch
            or a ``{branch}`` API write asks only where, in addition, a
            command may switch the branch (``branch_doubt``; docs: "Pushes
            after other commands").
        ran: Whether a command of the line was checked already, so that
            the commands after it count as compound.
        opaque: Whether the commands checked now stand in a function body,
            which expands its variables only where the function is called:
            variables count as unknown there, and its assignments as not
            set.
        volatile: Variables that a function body assigns: the function may
            run anywhere later in the line, so they count as unknown for
            the rest of it, also after a later assignment.
        all_volatile: Whether a mid-line trap (``DEBUG``, ``ERR``,
            ``RETURN``) may assign any variable before any later command,
            so that every variable counts as unknown for the rest of the
            line (see ``trap_effects``).
        lost_dir: Whether such a trap may change the directory, so that it
            counts as unknown for the rest of the line.
        sourced: Whether a file was sourced (``source``, ``.``), which may
            have set any variable: those not assigned since count as
            unknown, also where the environment has a value (see
            ``sourced``).
        switched: Whether a command checked so far may switch the current
            branch, move a branch or change push settings (``may_switch``).
        line_switches: Whether a command of the line that may run
            alongside the others may do so (``concurrent_commands``: a
            pipeline, ``&``, ``coproc``; any command of a line with a loop
            or a here-document body read as commands).
        any_switches: Whether any command of the line may do so, wherever
            it stands.
        gh_default: Whether an earlier ``gh repo set-default`` changed the
            repository that gh targets (see ``gh_default_repos``).
        later: Whether a command may run after or alongside a command that
            follows it in the line (a pipeline, ``&``, ``coproc``, a loop, a
            here-document body read as commands, a function body or a
            trap), so that ``line_switches`` counts for it too.
        anywhere: Whether a command stands in a function body or a trap,
            which may run after any command of the line, so that
            ``any_switches`` counts for it too.
        printed: Files that the line prints or reads with ``<``, as written
            (see ``printed_files``): a ``gh api`` call that sends its
            standard input or a substitution's output may send any of them.
        fed: Programs whose output may reach a ``gh api`` call's standard
            input, but whose output the gate can't tell (see ``feeders``).
        written: Words that may name a file that the line writes, each with
            whether the gate can't tell what goes into it, and the files that
            do (see ``written_files`` and ``writers``).
        spaced: Variables that some assignment of the line gives a value with
            spaces, or one the gate doesn't follow (``A+=...``).
        rechecks: The number of repeated checks of substitutions (see
            ``Nested``), one count for the line and all shells in it.
    """

    variables: dict[str, str] = field(default_factory=dict)
    remotes: dict[str, list[str]] = field(default_factory=dict)
    remote_config: bool = False
    alias_config: bool = False
    env_change: bool = False
    exported: set[str] = field(default_factory=set)
    unrolled: int = 0
    compound: bool = False
    ran: bool = False
    opaque: bool = False
    volatile: set[str] = field(default_factory=set)
    all_volatile: bool = False
    lost_dir: bool = False
    sourced: bool = False
    switched: bool = False
    line_switches: bool = False
    any_switches: bool = False
    gh_default: bool = False
    later: bool = False
    anywhere: bool = False
    printed: set[str] = field(default_factory=set)
    fed: set[str] = field(default_factory=set)
    written: set[Written] = field(default_factory=set)
    spaced: set[str] = field(default_factory=set)
    rechecks: Rechecks = field(default_factory=lambda: Rechecks())


class Block(NamedTuple):
    """An open block or ``{ }`` group (see ``enter_blocks``).

    Attributes:
        conditional: Whether its commands may not run.
        cwd: The directory before it, or None if unknown.
        function: Whether it is a function's body, which runs only where
            the function is called.
    """

    conditional: bool
    cwd: Path | None
    function: bool = False


class PendingTrap(NamedTuple):
    """A ``trap`` string, checked again where the line ends (see ``recheck_traps``).

    Attributes:
        raw: The string as given, without expansion; in single quotes, its
            variables expand only when it runs.
        checked: The string with the variables known where it was set put in
            whatever its quotes.
        cwd: The directory where it was set.
    """

    raw: str
    checked: str
    cwd: Path | None


class FunctionTracker:
    """Follow function headers and bodies through a line's commands (see ``actions_in``).

    A header without its body on the same simple command (``f()``,
    ``function f``, ``function f()``) leaves the body to the next command.

    Attributes:
        pending: A header was the last command: its body comes next.
        loose: The rest of the line counts as a function body. Set when a
            header's body isn't a ``{ }`` group (fish's ``function f; ...;
            end``, ``f() ( ... )``): the gate can't tell where such a body
            ends (fish's ``end`` closes nothing, see ``enter_blocks``), so
            it is never reset, which only makes the gate stricter.
        opens: Whether the current command opens a header's ``{ }`` body.
        previous: The words of the last command, to tell ``f ( )``.
    """

    def __init__(self) -> None:
        """Start before the line's first command."""
        self.pending = self.loose = self.opens = False
        self.previous: list[str] = []

    def step(self, words: Sequence[str]) -> None:
        """Follow one command, ``(`` and ``)`` included, before it is checked.

        Args:
            words: The words of the command.
        """
        header = words == [")"] and self.previous == ["("]
        self.opens = False
        if self.pending and words != ["("] and not header:
            self.opens, self.pending = words[:1] == ["{"], False
            self.loose = self.loose or not self.opens
        self.pending = self.pending or header
        self.previous = list(words)

    def define(self, body: Sequence[str]) -> None:
        """Note a definition with the keyword (``function f ...``).

        Args:
            body: Its body on the same command (see ``function_body``); if
                empty, the body follows.
        """
        self.pending = self.pending or not body

    def inside(self, header: bool, blocks: Sequence[Block]) -> bool:
        """Tell whether the current command stands in a function body.

        Args:
            header: Whether the command defines a function with the keyword.
            blocks: The open blocks (see ``enter_blocks``).

        Returns:
            Whether it opens, defines or stands in a body.
        """
        return self.loose or self.opens or header or any(b.function for b in blocks)


@dataclass
class Context:
    """Where a simple command runs.

    Attributes:
        cwd: The working directory, or None once it can no longer be told
            (e.g. after ``cd -``).
        env: Variables set for the command (``VAR=value`` prefixes).
        shell: State from earlier commands of the command line.
        env_unset: Whether the command runs under ``env -u``, ``env -i`` or
            ``env -``, which unset variables or start from an empty
            environment (set by ``strip_wrappers``).
        substituted: Whether a field of a ``gh api`` call holds a
            substitution, so that it may send files the line prints.
    """

    cwd: Path | None
    env: dict[str, str] = field(default_factory=dict)
    shell: Shell = field(default_factory=Shell)
    env_unset: bool = False
    substituted: bool = False


@dataclass(frozen=True)
class RepoEntry:
    """One repository entry of ``profiles.yaml``.

    Attributes:
        pattern: The repository name or glob, lower case.
        profile: The profile name.
        data: The whole entry, for the profile's fields.
        allowed: The entry's ``allowed_actions``.
        merge_asks: The entry's guarded paths, if any.
        unknown_host: Whether the entry stands in for a host that no entry
            names (``contributor``), rather than coming from the file.
    """

    pattern: str
    profile: str
    data: Mapping[str, Any]
    allowed: frozenset[str] = frozenset()
    merge_asks: MergeAsks | None = None
    unknown_host: bool = False


@dataclass(frozen=True)
class Profiles:
    """The parsed ``profiles.yaml``.

    Attributes:
        path: Where the file is.
        listed: Entries of ``repositories`` (a list; first match wins).
        mapped: Entries of ``repos`` (a mapping; exact name, then first glob).
        allowed: Actions each profile allows (``allowed_actions`` in
            ``profiles``).
        unknown: What to do for unknown repositories: ``ask`` (once per
            session) or ``deny``.
    """

    path: Path
    listed: tuple[RepoEntry, ...]
    mapped: tuple[RepoEntry, ...]
    allowed: Mapping[str, frozenset[str]]
    unknown: Verdict = "ask"

    def lookup(self, repo: str) -> RepoEntry | None:
        """Find the entry for a repository.

        Args:
            repo: The repository, as normalised by ``normalise_repo``.

        Returns:
            The matching entry, or None if the repository is unknown. A
            repository outside github.com that has no entry of its own is
            unknown if another entry names its host; it is looked up as
            ``owner/repo`` if its host is an SSH alias of github.com, so that
            such aliases get the GitHub profile; on any other host it gets
            the ``contributor`` profile.
        """
        entry = self._lookup(repo)
        if entry is not None or repo.count("/") < 2:
            return entry
        host, rest = repo.split("/", 1)
        if any(glob_match(known, host) for known in self.hosts()):
            return None
        if rest.count("/") == 1 and ssh_hostname(host) in GITHUB_SSH_HOSTS:
            return self._lookup(rest)
        return RepoEntry(host, "contributor", {}, unknown_host=True)

    def hosts(self) -> set[str]:
        """List the hosts that host-qualified entries name.

        Returns:
            The first part of every pattern with three or more parts.
        """
        patterns = (e.pattern for e in (*self.listed, *self.mapped))
        return {p.split("/", 1)[0] for p in patterns if p.count("/") >= 2}

    def _lookup(self, repo: str) -> RepoEntry | None:
        """Find the entry for a repository name as given.

        Args:
            repo: The repository.

        Returns:
            The matching entry, or None.
        """
        for entry in self.listed:
            if glob_match(entry.pattern, repo):
                return entry
        for entry in self.mapped:
            if entry.pattern == repo:
                return entry
        for entry in self.mapped:
            is_glob = "*" in entry.pattern or "?" in entry.pattern
            if is_glob and glob_match(entry.pattern, repo):
                return entry
        return None


def glob_match(pattern: str, name: str) -> bool:
    """Match a repository glob, where ``*`` and ``?`` don't match ``/``.

    Args:
        pattern: The glob, lower case.
        name: The repository name, lower case.

    Returns:
        Whether the name matches.
    """
    regex = "".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(regex, name) is not None


def normalise_repo(host: str, path: str) -> str | None:
    """Turn a host and a repository path into the name used in profiles.

    Args:
        host: The host, e.g. ``github.com``.
        path: ``owner/repo`` (outside github.com also ``group/sub/repo``),
            possibly with ``.git`` or a trailing ``/``.

    Returns:
        ``owner/repo`` (``host/path`` outside github.com), lower case, or None
        if the path names no repository.
    """
    path = path.strip("/")
    path = path.removesuffix(".git")
    parts = path.split("/")
    host = host.lower()
    github = host in GITHUB_HOSTS
    if len(parts) < 2 or (github and len(parts) != 2) or not all(parts):
        return None
    name = "/".join(parts).lower()
    return name if github else f"{host}/{name}"


@functools.lru_cache(maxsize=64)
def ssh_hostname(host: str) -> str | None:
    """Resolve an SSH host alias with ``ssh -G``, which only reads the configuration.

    Args:
        host: The host or alias of a remote URL.

    Returns:
        The host name the alias stands for, lower case, or None if ssh fails or
        the host is no plain name.
    """
    if not SSH_HOST.fullmatch(host):
        return None
    try:
        result = subprocess.run(
            ["ssh", "-G", "--", host],
            capture_output=True,
            text=True,
            timeout=SSH_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        key, _, value = line.partition(" ")
        if key == "hostname":
            return value.strip().lower()
    return None


def host_of(value: str) -> str | None:
    """Get the host from a host setting such as ``GITLAB_HOST``.

    Args:
        value: A host or a URL, possibly with a port and a path.

    Returns:
        The host, lower case, or None if the value is empty.
    """
    if "://" in value:
        value = value.split("://", 1)[1]
    host = value.split("/", 1)[0].rpartition("@")[2].split(":", 1)[0].lower()
    return host or None


def repo_from_url(url: str) -> str | None:
    """Get the repository from a remote URL.

    Args:
        url: A git remote URL (https, ssh or scp-like).

    Returns:
        The normalised repository, or None for local paths, ``file://``
        URLs (also with a host, which git reads as a local path) and URLs
        that don't name ``owner/repo``.
    """
    if url[:7].lower() == "file://":
        return None
    for pattern in URL_PATTERNS:
        m = pattern.match(url)
        if m:
            return normalise_repo(m["host"], m["path"])
    return None


def repo_from_gh_arg(value: str) -> str | None:
    """Get the repository from a gh ``--repo`` value or a GitHub URL.

    Args:
        value: ``owner/repo``, ``host/owner/repo`` or a URL such as
            ``https://github.com/owner/repo/pull/1``.

    Returns:
        The normalised repository, or None if the value names none.
    """
    m = re.match(r"^https?://([^/]+)/([^/]+)/([^/]+)", value)
    if m:
        return normalise_repo(m[1], f"{m[2]}/{m[3]}")
    parts = value.strip("/").split("/")
    if len(parts) == 3:
        return normalise_repo(parts[0], f"{parts[1]}/{parts[2]}")
    return normalise_repo("github.com", value)


def tokenize(command: str, marks: bool = False, quoted: bool = False) -> list[str]:
    """Split a shell command into words and operators.

    Args:
        command: The command line.
        marks: Whether the words keep the marks of ``mark_literals``, for
            ``substitute``.
        quoted: Whether they keep ``QUOTED`` at least (see ``expand_words``).

    Returns:
        The tokens; operators (``&&``, ``;``, newline, ...) are tokens of
        their own.

    Raises:
        ValueError: If the command has unbalanced quotes.
    """
    text = decode_quotes(join_continuations(command), marks=marks, quoted=quoted)
    lexer = shlex.shlex(
        split_backquotes(text),
        posix=True,
        punctuation_chars="();<>|&\n",
    )
    lexer.whitespace = " \t\r"
    lexer.commenters = ""
    lexer.whitespace_split = True
    return list(lexer)


def split_backquotes(text: str) -> str:
    """Make backquotes and ``${ ...; }`` separators, for ``shlex``, as ``tokenize`` reads them.

    Each backquote becomes `` ; ``, so that the backquoted command is a
    command of its own; outside single quotes, a pair becomes ``$ ( cmd ) ``,
    as shlex reads an unquoted ``$(``: the word it stands in
    (``pulls/`cat n`/merge``) or the word it is (``git push origin `echo
    main```) ends in ``$``, so the gate knows that it isn't expanded (see
    ``cut_at_substitution``). ``${ cmd; }`` and ``${| cmd; }`` become
    ``$ ( cmd; )`` in the same way.

    Args:
        text: The command line, with ``$'...'`` decoded.

    Returns:
        The text for ``shlex``.
    """
    out: list[str] = []
    quote = ""
    opening = True
    braces: list[bool] = []  # open { from the first ${ on: whether each is a ${
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if quote == "'":
            quote = "" if c == "'" else quote
            c = " ; " if c == "`" else c
        elif c == "\\":
            out.append(text[i : i + 2].replace("`", " ; "))
            i += 2
            continue
        elif c == "`":
            out.append(CUT if opening else " ) ")
            opening = not opening
            i += 1
            continue
        elif c == "$" and re.match(r"\{[\s|]", text[i + 1 : i + 3]):
            out.append(CUT)
            braces.append(True)
            i += 3
            continue
        elif c == "{" and braces:
            braces.append(False)
        elif c == "}" and braces:
            c = " ) " if braces.pop() else c
        elif c == '"':
            quote = "" if quote == '"' else '"'
        elif c == "'" and not quote:
            quote = "'"
        out.append(c)
        i += 1
    return "".join(out)


def join_directories(tokens: Sequence[str]) -> list[str]:
    """Join a command cut by an unquoted substitution in its directory option.

    In ``env -C $(x) git push`` and ``git -C $(x)/y push``, the words after
    the substitution belong to the command before it. The option's value
    keeps a ``$``, so it is an unknown directory, and the substitution's
    commands move to the end of the line, in a subshell of their own.

    Args:
        tokens: Output of ``tokenize``.

    Returns:
        The tokens, with such commands in one piece.
    """
    out: list[str] = []
    moved: list[str] = []
    rest = split_operators(tokens)
    start = 0  # of the current simple command in out
    while rest:
        out.append(rest.pop(0))
        if out[-1] in SEPARATORS:
            start = len(out)
        if rest[:1] != ["("] or not any(command_name(w) in DIR_COMMANDS for w in out[start:-1]):
            continue
        while DIR_VALUE.search(" ".join(out[start:][-2:])) and (size := group_size(rest)):
            moved += ["\n", *rest[:size]]
            del rest[:size]
            if rest and rest[0].startswith("/") and Path(rest[0]).name not in DIR_COMMANDS:
                # $(x)/y: the rest of the directory
                out[-1] += rest.pop(0)
    return out + moved


def group_size(tokens: Sequence[str]) -> int:
    """Count the tokens of the substitution that comes next.

    Args:
        tokens: Tokens after a word that ends in ``$``.

    Returns:
        The number of tokens from its ``(`` to the matching ``)``; 0 if none
        comes next or it isn't closed.
    """
    if tokens[:1] != ["("]:
        return 0
    depths = itertools.accumulate((t == "(") - (t == ")") for t in tokens)
    return next((size for size, depth in enumerate(depths, 1) if depth == 0), 0)


def may_gate(command: str) -> bool:
    """Tell whether a command may run a gated action: the hook's quick filter.

    Args:
        command: The command line.

    Returns:
        Whether it may name ``git``, ``gh`` or ``glab`` (see ``mentions``),
        or names a gated verb (``push``, ``merge``, ``api``, ``mr``) and holds
        a glob character or ``${``, which may hide the name
        (``/usr/bin/gi[t] push``, ``${:-git} push``).
    """
    if mentions(GATED_NAMES, command):
        return True
    hides = not GLOB_CHARS.isdisjoint(command) or "${" in command
    return hides and mentions(GATED_VERBS, command)


def join_continuations(command: str) -> str:
    r"""Join the lines that a backslash at their end continues, as the shell does.

    A line continuation (backslash and newline) joins the words around it
    (``gi\<newline>t`` is ``git``), outside single quotes, ANSI-C strings
    (``$'...'``) and comments, where it is text or ends with the line. A
    ``$(...)`` or backquoted substitution in double quotes has quotes of
    its own (see ``Nesting``).

    One of the scanners that track quotes and comments, with
    ``split_heredocs`` and ``decode_quotes``: a change to how one reads
    quotes, comments or parentheses belongs in the others too.

    Args:
        command: The command line.

    Returns:
        The command line with those continuations taken out.

    Raises:
        ValueError: If the gate can't tell whether a ``#`` starts a comment
            (see ``Parens``).
    """
    out: list[str] = []
    quote = ""  # "'", "$'" or '"'
    comment = backquoted = False
    braces = 0  # open ${...}
    parens = Parens()
    nest = Nesting()
    i, n = 0, len(command)
    while i < n:
        c = command[i]
        step = 1
        if comment:
            comment = c != "\n"
        elif quote in ("'", "$'"):
            step = 2 if quote == "$'" and c == "\\" else 1
            quote = "" if c == "'" else quote
        elif command.startswith("\\\n", i):
            i += 2
            continue
        elif c == "\\":
            step = 2
        elif quote:
            if nest.enters(command, i, parens):
                quote, backquoted = "", c == "`"
            else:
                quote = "" if c == '"' else quote
        elif command.startswith("$'", i) or c in "'\"":
            quote = command[i : i + 2] if c == "$" else c
            step = len(quote)
        elif command.startswith("${", i):
            braces, step = braces + 1, 2
        elif c == "}" and braces:
            braces -= 1
        elif c == "`":
            backquoted = not backquoted
            quote = nest.leaves_backquotes(backquoted)
        elif c == "(" and not braces:
            parens.opening(out)
        elif c == ")" and not braces:
            parens.closing(out)
            quote = nest.leaves(parens)
        elif c == "#" and not braces and not backquoted:
            comment = parens.comment_at(out)
        out.append(command[i : i + step])
        i += step
    return "".join(out)


def mentions(pattern: re.Pattern[str], command: str) -> bool:
    r"""Tell whether a command may hold one of a pattern's words, as the shell reads it.

    The quick filter before the full check. The command counts as it is,
    with its lines joined (see ``join_continuations``, and also at every
    backslash and newline), and with the escapes in its ``$'...'`` strings
    decoded the way either shell may read them (``decode_quotes`` with
    ``strict=False``); quotes and backslashes go from each reading, since
    the shell joins ``g""it`` and ``g\it`` into ``git``. Outside
    ``$'...'``, a backslash only quotes the next character (``\t`` is
    ``t``).

    Args:
        pattern: The words, e.g. ``GATED_NAMES``.
        command: The command line.

    Returns:
        Whether one of the readings holds one of them.
    """
    joined = [command.replace("\\\n", "")]
    with contextlib.suppress(ValueError):
        joined.append(join_continuations(command))
    decoded = [decode_quotes(text, strict=False) for text in joined]
    return any(pattern.search(UNQUOTE.sub("", text)) for text in (command, *joined, *decoded))


def _any_reading(m: re.Match[str]) -> str:
    """Decode an escape as bash or zsh may read it in ``$'...'`` (see ``ANY_ESCAPE``).

    The lenient sibling of ``_ansi_c_char``, for the quick filter.

    Args:
        m: The escape's match.

    Returns:
        The character it stands for; for an escape that stands for none,
        the escaped character, as zsh reads it (bash keeps the backslash,
        which ``mentions`` drops anyway).
    """
    code = m[1]
    if code[0] in "01234567":
        value = int(code, 8)
    elif code[0] in "xuU" and len(code) > 1:
        value = int(code[1:].strip("{}"), 16)
    else:
        return ANSI_C_LETTERS.get(code, code)
    return chr(value) if value <= sys.maxunicode else ""


def decode_quotes(
    command: str, strict: bool = True, marks: bool = False, quoted: bool = False
) -> str:
    r"""Turn ``$'...'`` into a single-quoted string with its escapes decoded, and ``$"`` into ``"``.

    Bash and zsh read ``$'...'`` (ANSI-C quoting) as one quoted string with
    backslash escapes (``$'\x67it'`` is ``git``), and bash reads ``$"..."``
    (locale translation) as a double-quoted string. Both count only outside
    other quotes and where the ``$`` isn't escaped. Strictly, only escapes
    that both shells decode alike are read (see ``ANSI_C_ESCAPE``).

    A ``$(...)`` or backquoted substitution in double quotes has quotes of
    its own (see ``Nesting``), so ``"$(echo 'a"b')" $'\x67it'`` decodes the
    second string.

    One of the scanners that track quotes, with ``join_continuations`` and
    ``split_heredocs``: a change to how one reads quotes or escapes belongs
    in the others too.

    Args:
        command: The command line.
        strict: If False, read every escape as either shell may (see
            ``ANY_ESCAPE``), and an unclosed ``$'`` up to the end, for the
            quick filter.
        marks: Whether to mark what the shell doesn't expand (see
            ``mark_literals``).
        quoted: Whether to mark variables in double quotes (``QUOTED``) also
            where ``mark_literals`` doesn't, and to escape the quotes of a
            substitution in double quotes, so that ``shlex`` keeps it in one
            word.

    Returns:
        The command line for ``shlex``.

    Raises:
        ValueError: If ``strict`` and an ``$'`` has no closing quote, or
            holds an escape that bash and zsh read differently.
    """
    out: list[str] = []
    quote = ""
    backquoted = False
    braces = 0  # open ${...}
    parens = Parens()
    nest = Nesting()
    i, n = 0, len(command)

    def inner(text: str) -> str:
        # Not before a backquote, whose escape split_backquotes reads
        if not (quoted and nest.stack) or command.startswith("`", i + 1):
            return text
        return text.replace("\\", "\\\\").replace('"', '\\"')

    while i < n:
        c = command[i]
        # Not in a substitution in double quotes: every known value goes in
        # there, whatever its quotes; its command is checked on its own
        marking = marks and not nest.stack
        if quoted and not marking and (nest.stack or quote == '"'):
            if name := VARIABLE.match(command, i):
                # The value stays in the quoted word
                out.append(name[0] + QUOTED)
                i = name.end()
                continue
        elif marking and c in "$\\" and (marked := mark_literals(command, i, quote, backquoted)):
            out.append(marked)
            i += len(marked.translate(MARKS))
            continue
        if quote == "'":
            quote = "" if c == "'" else quote
        elif c == "\\":
            out.append(inner(command[i : i + 2]))
            i += 2
            continue
        elif quote == '"':
            if nest.enters(command, i, parens):
                quote, backquoted = "", c == "`"
            else:
                quote = "" if c == '"' else quote
        elif command.startswith("${", i):
            braces += 1
        elif c == "}" and braces:
            braces -= 1
        elif c == "`":
            backquoted = not backquoted
            quote = nest.leaves_backquotes(backquoted)
        elif c == "(" and not braces:
            parens.opening(out)
        elif c == ")" and not braces:
            parens.closing(out)
            quote = nest.leaves(parens)
        elif command.startswith("$'", i):
            body, i = _ansi_c_body(command, i + 2, strict)
            body = body.replace("$", "$" + LITERAL) if marking else body
            out.append(inner("'" + body.replace("'", "'\"'\"'") + "'"))
            continue
        elif command.startswith('$"', i):
            quote = '"'
            out.append(inner('"'))
            i += 2
            continue
        elif c in "'\"":
            quote = c
        out.append(inner(c))
        i += 1
    return "".join(out)


def mark_literals(command: str, i: int, quote: str, backquoted: bool) -> str:
    r"""Mark a ``$`` or a name at ``command[i]`` that the shell reads unlike the joined word.

    ``shlex`` drops the quotes, so the words don't tell ``'$x'`` from ``$x``,
    nor ``$x"b"`` from ``$xb``. The marks keep that for ``substitute``.

    Args:
        command: The command line.
        i: The index.
        quote: The quote the index is in: ``'``, ``"`` or none.
        backquoted: Whether it is in backquotes, where the inner shell expands
            an escaped ``$``.

    Returns:
        The text there with its mark, or an empty string if it needs none: a
        ``$`` in single quotes, an escaped one (outside backquotes), and one before a closing
        quote or a backslash (``"$"x``, ``$\x``) stay literal, and a quote or
        backslash after ``$name`` ends the name.
    """
    if quote == "'":
        return "$" + LITERAL if command[i] == "$" else ""
    if command.startswith("\\$", i):
        return "" if backquoted else "\\$" + (ESCAPED if quote else LITERAL)
    if command.startswith('$"' if quote else "$\\", i):
        return "$" + LITERAL
    name = VARIABLE.match(command, i)
    if not name:
        return ""
    ends = command.startswith(NAME_ENDERS, name.end())
    marks = NAME_END * ends + QUOTED * bool(quote)
    return name[0] + marks if marks else ""


def _ansi_c_body(command: str, start: int, strict: bool) -> tuple[str, int]:
    """Read and decode the text of an ``$'...'`` string.

    Args:
        command: The command line.
        start: The index after ``$'``.
        strict: Whether to read only escapes that bash and zsh decode alike
            (see ``decode_quotes``).

    Returns:
        The decoded text and the index after the closing quote.

    Raises:
        ValueError: If ``strict`` and there is no closing quote, or an
            escape that bash and zsh read differently.
    """
    i, n = start, len(command)
    while i < n and command[i] != "'":
        i += 2 if command[i] == "\\" else 1
    if not strict:
        return ANY_ESCAPE.sub(_any_reading, command[start:i]), i + 1
    if i >= n:
        raise ValueError("No closing quotation")
    return ANSI_C_ESCAPE.sub(_ansi_c_char, command[start:i]), i + 1


def _ansi_c_char(m: re.Match[str]) -> str:
    r"""Decode one escape of an ``$'...'`` string (see ``ANSI_C_ESCAPE``).

    The strict sibling of ``_any_reading``.

    Args:
        m: The escape's match.

    Returns:
        The character.

    Raises:
        ValueError: If bash and zsh read the escape differently: zsh drops
            the backslash of an unknown escape and reads ``\x`` without a
            digit as NUL, where an argument ends; bash keeps the backslash,
            reads ``\x{HH}`` (5.3) and drops the rest of the string after a
            NUL.
    """
    code = m[1]
    if code in ANSI_C_LETTERS:
        return ANSI_C_LETTERS[code]
    value = 0
    if code[0] == "x" and len(code) > 1:
        value = int(code[1:], 16)
    elif code[0] in "01234567":
        value = int(code, 8)
    if not 0 < value <= 0xFF:
        raise ValueError(f"cannot read the escape {m[0]!r}: bash and zsh decode it differently")
    return chr(value)


def simple_commands(tokens: Sequence[str]) -> list[list[str]]:
    """Split tokens into simple commands and drop redirections.

    Args:
        tokens: Output of ``tokenize``.

    Returns:
        The words of each simple command; ``(`` and ``)`` are commands of
        their own, so that a ``cd`` in a subshell doesn't leak out of it.
    """
    return [words for words, _, _ in command_list(tokens)]


def command_list(tokens: Sequence[str]) -> list[Command]:
    """Split tokens into simple commands and tell which surely run in this shell.

    A command runs surely when it stands in a plain sequence (``;`` or a
    newline on both sides), outside subshells, pipelines, ``&&``/``||``
    chains and compound commands (``if``, loops, ``case``). Only such
    commands may set variables that later commands rely on.

    A command is steady when it runs whenever the command before it in its
    sequence ran, in the same shell as the commands after it: it doesn't
    follow ``&&``, ``||`` or ``|``, and isn't followed by ``|`` or ``&``;
    fish's ``and``/``or`` commands, ``function`` headers, the command
    after a header (the body, which only defines the function) and
    coprocesses (``coproc``, which run in the background) aren't steady
    either. It may still stand in a block or a subshell;
    ``actions_in`` tracks those.
    Only a steady ``cd`` sets the directory of later commands.

    Commands in a comment (see ``command_items``) start with the word
    ``COMMENT``; they are neither sure nor steady, and change neither
    chains nor blocks.

    Args:
        tokens: Output of ``tokenize``.

    Returns:
        The words of each simple command (as ``simple_commands``), whether
        it surely runs in the command line's own shell and whether it is
        steady.
    """
    items = command_items(tokens)
    out: list[Command] = []
    depth = block = 0
    before = "\n"
    # After a function header (``f ( )``, ``function f``), the body only
    # defines the function
    header = False
    for index, item in enumerate(items):
        if isinstance(item, str):
            # A newline after && or | continues the chain (empty commands
            # between them are skipped below); separators in a comment
            # don't count
            if not ((item == "\n" and before in CHAINS) or item.startswith(COMMENT)):
                before = item
            continue
        if item[:1] == [COMMENT]:
            # A comment neither breaks a chain nor runs anything. An
            # unbalanced ( in it counts as a subshell (``actions_in`` makes
            # the directory unknown), its ) doesn't
            if item == [COMMENT, "("]:
                depth += 1
            if len(item) > 1:
                out.append((item, False, False))
            continue
        if item in (["("], [")"]):
            depth += 1 if item == ["("] else -1
            header = item == [")"] and bool(out) and out[-1][0] == ["("]
            out.append((item, False, True))
            before = item[0]
            continue
        if not item:
            continue
        if item[0].startswith("#"):
            # A quoted "#..." or one after ) ((x)#y: a comment in bash, a
            # word in fish): it neither breaks a chain nor runs anything
            out.append((item, False, False))
            continue
        after = next(
            (i for i in items[index + 1 :] if isinstance(i, str) and not i.startswith(COMMENT)),
            "\n",
        )
        head = block_word(item)
        if head in BLOCK_OPENERS:
            block += 1
        # A coprocess runs alongside the line, in a subshell, like ``&``
        coproc = is_coproc(item)
        sure = (
            depth <= 0
            and block == 0
            and before in (";", "\n")
            and after in (";", "\n")
            and not coproc
        )
        steady = (
            not coproc
            and before not in CHAINS
            and after not in PIPES
            and not header
            and item[0] not in FISH_CONDITIONS
            and item[0] != "function"
        )
        header = item[0] == "function" and "{" not in item
        if head in BLOCK_CLOSERS:
            block = max(block - 1, 0)
        out.append((item, sure, steady))
        before = ";"
    return out


def command_items(tokens: Sequence[str]) -> list[list[str] | str]:
    """Split tokens into simple commands and the separators between them.

    Redirections are dropped; ``(`` and ``)`` are commands of their own and
    separators too.

    A comment runs from a ``COMMENT`` word (see ``split_heredocs``) to the
    end of the line. Its words are no arguments of the command before it:
    its commands start with ``COMMENT`` and its separators are prefixed with
    it, so that they can't open or close blocks or chains. Parentheses in a
    comment are dropped when they balance, and kept as ``[COMMENT, "("]``
    or ``[COMMENT, ")"]`` otherwise.

    The ``)`` that ends a ``case`` pattern becomes a ``;``, and a ``(``
    before a pattern is dropped (see ``CaseTracker``): neither opens or
    closes a subshell.

    Args:
        tokens: Output of ``tokenize``.

    Returns:
        The words of each simple command and the separator tokens, in order.
    """
    words: list[str] = []
    items: list[list[str] | str] = [words]
    skip = comment = False
    parens: list[int] = []  # indices of the parentheses in the comment
    cases = CaseTracker()
    last = "\n"
    for part in split_operators(tokens):
        previous, last = last, part
        if skip:
            skip = False
        elif part == COMMENT:
            if not comment:
                comment, parens = True, []
                if words:
                    words = [COMMENT]
                    items += [COMMENT + ";", words]
                else:
                    words.append(COMMENT)
        elif comment and part in SEPARATORS and part != "\n":
            if part in ("(", ")"):
                parens.append(len(items))
                items.append([COMMENT, part])
            words = [COMMENT]
            items += [COMMENT + part, words]
        elif part in SEPARATORS:
            if comment:
                _drop_balanced(items, parens)
                comment = False
            sep = cases.separator(part, previous)
            if sep is None:
                continue
            words = []
            items += [[sep], sep, words] if sep in ("(", ")") else [sep, words]
        elif part and set(part) <= set("<>&|"):
            # A redirection: drop the target and a file descriptor before it
            if words and words[-1].isdigit():
                words.pop()
            skip = True
        else:
            if not comment:
                cases.word(part, words)
            words.append(part)
    if comment:
        _drop_balanced(items, parens)
    return items


class CaseTracker:
    """Track bash ``case`` commands, so that a pattern's ``)`` isn't taken for a subshell's.

    Each open case is in one of the states ``case`` (after the word
    ``case``), ``subject`` (after the word it matches), ``pattern`` (before
    a pattern's ``)``) or ``body`` (in a pattern's commands). A case whose
    words or separators bash wouldn't accept (``"case" x in;``, a quoted
    word that the tokenizer can't tell from the keyword, or fish's
    ``case PATTERN``) is dropped, so that it changes nothing.

    Attributes:
        states: The state of each open case, innermost last.
        fresh: Whether the next token starts a pattern, where a ``(`` belongs
            to it.
    """

    def __init__(self) -> None:
        """Start without open cases."""
        self.states: list[str] = []
        self.fresh = False

    def word(self, word: str, words: Sequence[str]) -> None:
        """Follow one word outside comments.

        Args:
            word: The word.
            words: The words of its simple command before it.
        """
        state = self.states[-1] if self.states else ""
        fresh, self.fresh = self.fresh, False
        first = leading(words, LEADING_KEYWORDS) == len(words)
        if state == "case":
            self.states[-1] = "subject"
        elif state == "subject":
            if word == "in":
                self.states[-1], self.fresh = "pattern", True
            else:
                self.states.pop()
        elif word == "esac" and first and (fresh or state == "body"):
            self.states.pop()
        elif word == "case" and first and state != "pattern":
            self.states.append("case")

    def separator(self, sep: str, previous: str) -> str | None:
        """Follow one separator outside comments.

        Args:
            sep: The separator (``;``, ``)``, a newline, ...).
            previous: The token before it.

        Returns:
            The separator to use: ``;`` for a pattern's ``)``, None for a
            ``(`` before a pattern, else the separator itself.
        """
        state = self.states[-1] if self.states else ""
        fresh = self.fresh
        if state == "subject" and sep == "\n":
            return sep
        if state in ("case", "subject"):
            self.states.pop()
        elif state == "pattern":
            if sep == "(" and fresh:
                self.fresh = False
                return None
            if sep == ")" and not fresh:
                self.states[-1] = "body"
                return ";"
            if not (sep in ("\n", "|") or (sep == "&" and previous == ";;")):
                self.states.pop()
        elif state == "body" and (sep == ";;" or (sep == "&" and previous == ";")):
            self.states[-1], self.fresh = "pattern", True
        return sep


def _drop_balanced(items: list[list[str] | str], parens: Sequence[int]) -> None:
    """Drop the parentheses of a comment if they balance.

    Args:
        items: The items so far (see ``command_items``); updated in place.
        parens: The indices of the comment's parentheses in ``items``.
    """
    depth = 0
    for index in parens:
        depth += 1 if items[index] == [COMMENT, "("] else -1
        if depth < 0:
            return
    if depth == 0:
        for index in parens:
            items[index] = [COMMENT]


def block_word(words: Sequence[str]) -> str | None:
    """Find the word that may open or close a block in a simple command.

    Args:
        words: The words of a simple command.

    Returns:
        The first word after keywords such as ``do`` or ``then`` (``if`` in
        ``do if x``) and a ``coproc`` with its name (``while`` in ``coproc
        while x``), or None if there is none.
    """
    start = coproc_command(words)
    if start is None:
        start = leading(words, LEADING_KEYWORDS)
    return next(iter(words[start:]), None)


def coproc_command(words: Sequence[str], start: int = 0) -> int | None:
    """Find the command of a coprocess (``coproc [NAME] command``).

    Bash takes the word after ``coproc`` for the name only if a compound
    command follows it (``coproc ship { ...; }``); otherwise it is the
    command (``coproc git push``). Keywords before ``coproc`` (``then``,
    ``do``, ...) are skipped.

    Args:
        words: The words of a simple command.
        start: Where to look for ``coproc`` (after assignments and
            wrappers, see ``strip_wrappers``).

    Returns:
        The index of the coprocess's command (after ``coproc`` and its
        name), or None if no coprocess starts there.
    """
    index = start + leading(words[start:], LEADING_KEYWORDS)
    if words[index : index + 1] != ["coproc"]:
        return None
    index += 1
    name, following = words[index : index + 1], words[index + 1 : index + 2]
    if name and name[0] not in COMPOUND_STARTS and following and following[0] in COMPOUND_STARTS:
        index += 1
    return index


def is_coproc(words: Sequence[str]) -> bool:
    """Tell whether a simple command starts a coprocess.

    Args:
        words: The words of a simple command.

    Returns:
        Whether ``coproc`` stands first, after keywords.
    """
    return coproc_command(words) is not None


def function_header(words: Sequence[str]) -> bool:
    """Tell whether a simple command defines a function with the keyword.

    Args:
        words: The words of a simple command.

    Returns:
        Whether ``function`` stands first, after keywords and ``time``
        (``time function f { ...``).
    """
    start = leading(words, FUNCTION_PREFIXES)
    return words[start : start + 1] == ["function"]


def function_body(words: Sequence[str]) -> list[str]:
    """Get the body of a function defined with the keyword (``function f { ...``).

    The tokenizer keeps ``function f { git push`` in one simple command
    (``function f() {`` splits at the parentheses). zsh takes every word
    up to the body for a name (``function f g { ...``), and runs an
    anonymous ``function { ...`` at once. Nested definitions (``function f
    { function g { ...``) give the innermost body.

    Args:
        words: The words of a simple command that ``function_header``
            accepts.

    Returns:
        The words of the body's first command, from the word that starts
        it (``{``, ``if``, ...); empty for a header without body
        (``function f``, ``function f()``, fish's ``function f -d x``),
        whose body follows.
    """
    while True:
        rest = words[leading(words, FUNCTION_PREFIXES) + 1 :]
        end = next((i for i, w in enumerate(rest) if w in COMPOUND_STARTS), None)
        if end is None:
            return []
        words = list(rest[end:])
        if not function_header(words):
            return list(words)


def trap_function(words: Sequence[str]) -> bool:
    """Tell whether a simple command defines a zsh function that runs as a mid-line trap.

    Args:
        words: The words of a simple command.

    Returns:
        Whether it names ``TRAPDEBUG``, ``TRAPZERR`` or the like: as the
        command (``TRAPDEBUG() {``) or as a name after ``function``.
    """
    start = leading(words, FUNCTION_PREFIXES)
    names = list(words[start : start + 1])
    if function_header(words):
        names = list(itertools.takewhile(lambda w: w not in COMPOUND_STARTS, words[start + 1 :]))
    return not MID_LINE_TRAP_FUNCTIONS.isdisjoint(names)


def leading(words: Sequence[str], keywords: frozenset[str]) -> int:
    """Count the keywords at the start of a simple command.

    Args:
        words: The words of a simple command.
        keywords: The words that count, e.g. ``LEADING_KEYWORDS``.

    Returns:
        How many words from the start are keywords; ``-p`` after ``time``
        counts too.
    """
    index = 0
    while index < len(words) and (
        words[index] in keywords or (words[index] == "-p" and words[index - 1 : index] == ["time"])
    ):
        index += 1
    return index


def strip_wrappers(words: list[str], ctx: Context) -> list[str]:
    """Drop variable assignments and wrappers such as ``env``, ``sudo`` or ``coproc``.

    Assignments are recorded in the context's environment.

    Args:
        words: The words of a simple command.
        ctx: The command's context, updated in place.

    Returns:
        The words from the command name on.
    """
    i = 0
    while i < len(words):
        word = words[i]
        assigned = assignment(word)
        if assigned:
            name, value = assigned
            ctx.env[name] = expand_tilde(value, ctx.cwd)
            i += 1
            continue
        if word in KEYWORDS:
            i += 1
            continue
        command = coproc_command(words, i)
        if command is not None:
            i = command
            continue
        name = command_name(word)
        if name == "mise" and (inner := mise_command(words[i:], ctx)):
            words, i = inner, 0
            continue
        if name not in WRAPPERS:
            break
        positionals = WRAPPER_POSITIONALS.get(name, 0)
        replace = ""
        i += 1
        while i < len(words):
            arg = words[i]
            if arg == "--":
                i += 1
                break
            if name == "env" and env_option_unsets(arg):
                ctx.env_unset = True
            if name == "env" and arg == "-":
                # env - is env -i
                i += 1
                continue
            if arg.startswith("-") and arg != "-":
                if name == "xargs":
                    replace = xargs_replace(arg, words[i + 1 : i + 2]) or replace
                words = words[:i] + wrapper_option(name, words[i:], ctx)
            elif positionals:
                positionals -= 1
                i += 1
            else:
                break
        if replace:
            # xargs fills its input in for the replace string: the gate can't read it
            words = words[:i] + [w.replace(replace, XARGS_INPUT) for w in words[i:]]
        elif name == "xargs" and i < len(words):
            # Without one, it appends its input as more arguments
            words = [*words, XARGS_WORDS]
    return words[i:]


def mise_command(words: Sequence[str], ctx: Context) -> list[str]:
    """Get the command that ``mise exec`` (``mise x``) runs, if the gate reads it.

    Args:
        words: The words from ``mise`` on.
        ctx: The command's context; its directory is unknown after ``-C``.

    Returns:
        The words after ``--``, or a shell with the string of ``--command``;
        nothing for other mise commands and for commands the gate doesn't
        check (linters and other tools, which mise mostly runs): they stay
        an unknown runner, like ``uv run`` and ``npx``.
    """
    end = words.index("--") if "--" in words else len(words)
    head, command = list(words[1:end]), list(words[end + 1 :])
    runs = moved = False
    while head:
        option, attached, value = head.pop(0).partition("=")
        if option in MISE_VALUE_OPTIONS:
            value = value if attached else "".join(head[:1])
            head = head if attached else head[1:]
            moved = moved or option in ("-C", "--cd")
            if option in ("-c", "--command"):
                command = ["sh", "-c", value]
        elif not option.startswith("-") and not runs:
            if option not in MISE_RUNNERS:
                return []
            runs = True
    name = command_name(command[0]) if command else ""
    script = name in SHELLS and shell_script(command[1:]) is not None
    if not runs or not (script or name in ("git", "gh", "glab") or name in WRAPPERS):
        return []
    if moved:
        ctx.cwd = None
    return command


def wrapper_option(name: str, args: Sequence[str], ctx: Context) -> list[str]:
    """Read an option of a wrapper, and follow the directory it sets.

    ``env -C <dir>``, ``sudo -D <dir>`` and ``--chdir`` start the command in
    another directory, also at the end of a cluster (``env -iC <dir>``).

    Args:
        name: The wrapper.
        args: The option and the words after it.
        ctx: The command's context; its directory is updated.

    Returns:
        The words after the option and its value. The value of ``env -S``
        is split into words that come first: more options or the command.
    """
    word = args[0]
    if word.startswith("--"):
        option, attached, value = word.partition("=")
        options = [option]
    else:
        options = []
        for k, char in enumerate(word[1:], 2):
            options.append(f"-{char}")
            attached = value = word[k:]
            if options[-1] in WRAPPERS[name] | OPTIONAL_VALUES.get(name, set()):
                break
    option, rest = options[-1], list(args[1:])
    if option in WRAPPERS[name] and not attached:
        value, rest = "".join(rest[:1]), rest[1:]
    if LOST_DIR_OPTIONS.get(name, set()).intersection(options):
        ctx.cwd = None
    elif option in CHDIR_OPTIONS.get(name, ()):
        target = expand_tilde(expand(value, ctx.shell), ctx.cwd)
        unclear = may_expand(target, GLOB_CHARS) or "`" in target
        ctx.cwd = None if unclear else change_dir(ctx.cwd, ["--", target])
    elif option in SPLIT_OPTIONS.get(name, ()):
        # env -S expands ${NAME} itself, also where the shell quotes it
        value = expand(value.translate(MARKS), ctx.shell)
        try:
            rest[:0] = shlex.split(value)
        except ValueError:
            rest[:0] = value.split()
    return rest


def assignment(word: str) -> tuple[str, str] | None:
    """Read a variable assignment word.

    Args:
        word: A word of a command.

    Returns:
        The variable's name and its value, or None if the word assigns
        nothing. An append (``NAME+=...``) or an array element
        (``NAME[i]=...``, ``NAME[i]+=...``) gets ``UNKNOWN_VALUE``: the
        gate doesn't follow what it makes of ``$NAME``.
    """
    m = ASSIGNMENT.match(word)
    if not m:
        return None
    return m[1], UNKNOWN_VALUE if m[2] or m[3] else word[m.end() :]


def variable_name(word: str) -> str:
    """Get the variable that an argument of ``export``, ``unset`` and the like names.

    Args:
        word: The argument (``NAME``, ``NAME=value``, ``NAME+=value``,
            ``NAME[i]``).

    Returns:
        The name, or the word as it is if it starts with none.
    """
    m = IDENTIFIER.match(word)
    return m[0] if m else word


def env_option_unsets(arg: str) -> bool:
    """Tell whether an option of ``env`` unsets variables.

    Args:
        arg: One word after ``env``.

    Returns:
        True for ``-u``, ``--unset``, ``-i``, ``--ignore-environment`` and
        ``-``, also in a cluster of short options (``-vi``) before an
        option that takes the rest as its value (``-C``, ``-S``).
    """
    if arg == "-" or arg.partition("=")[0] in ("--unset", "--ignore-environment"):
        return True
    if not arg.startswith("-") or arg.startswith("--"):
        return False
    for char in arg[1:]:
        if char in "iu":
            return True
        if char in "CS":
            return False
    return False


def is_comment(words: Sequence[str]) -> bool:
    """Tell whether a command stands in a comment (see ``command_items``).

    Args:
        words: The words of a simple command.

    Returns:
        Whether they start with ``COMMENT``.
    """
    return words[:1] == [COMMENT]


def xargs_replace(arg: str, rest: Sequence[str]) -> str:
    """Get the replace string an ``xargs`` option sets.

    Args:
        arg: The option (``-I R``, ``-IR``, ``-i``, ``-iR``, ``--replace``,
            ``--replace=R``).
        rest: The word after it, if any: the value of ``-I R``.

    Returns:
        The replace string, or an empty string for other options.
    """
    if arg == "-I":
        return rest[0] if rest else ""
    if arg.startswith(("-I", "-i")):
        return arg[2:] or "{}"
    if arg == "--replace":
        return "{}"
    return arg.removeprefix("--replace=") if arg.startswith("--replace=") else ""


def run_git(args: Sequence[str], ctx: Context) -> str | None:
    """Run a read-only git command to resolve configuration.

    Args:
        args: Arguments after ``git``, context options included.
        ctx: The context to run in.

    Returns:
        The stripped output, or None if git failed or is missing.
    """
    if ctx.cwd is None:
        return None
    # Variables exported earlier in the line reach git like prefixes do; a
    # value the gate can't tell ($NAME) is left out
    exported = {
        name: value
        for name, value in ctx.shell.variables.items()
        if name in ctx.shell.exported and "$" not in value
    }
    env = {**os.environ, **exported, **ctx.env, "GIT_TERMINAL_PROMPT": "0"}
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=ctx.cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def remote_repos(remote: str, git_opts: Sequence[str], ctx: Context) -> tuple[str, ...]:
    """Resolve a remote name or URL to the repositories a push reaches.

    A remote with several push URLs pushes to all of them.

    Args:
        remote: A remote name or URL.
        git_opts: Global git options of the command (``-C``, ``-c``, ...).
        ctx: The command's context.

    Returns:
        The normalised repositories; none for local paths (also remotes
        whose URLs are local paths).

    Raises:
        GateError: If the remote can't be resolved.
    """
    if ctx.shell.remote_config:
        raise GateError("the command changes remote settings before it pushes")
    urls = run_git([*git_opts, "remote", "get-url", "--push", "--all", remote], ctx)
    found = urls.splitlines() if urls else []
    # Added or changed earlier in the same command line, e.g. in a repository
    # that doesn't exist yet when the hook runs: both old and new URLs count
    found += ctx.shell.remotes.get(remote, [])
    if not found:
        if "/" not in remote and ":" not in remote:
            raise GateError(f"cannot resolve the remote {remote!r}")
        found = [remote]
    repos = (repo_from_url(url) for url in found)
    return tuple(dict.fromkeys(r for r in repos if r))


def may_expand(word: str, chars: frozenset[str] = frozenset()) -> bool:
    """Tell whether the shell may turn a word into something else.

    Args:
        word: The word as written.
        chars: Characters that count too, besides a brace expansion
            (``{a,b}``, ``{1..3}``), e.g. ``SUBSTITUTION_CHARS`` or
            ``GLOB_CHARS``.

    Returns:
        Whether the word has a brace expansion or one of ``chars``.
    """
    return bool(BRACE_EXPANSION.search(word) or chars & set(word))


def push_action(args: Sequence[str], git_opts: Sequence[str], ctx: Context) -> list[Action]:
    """Turn ``git push`` arguments into an action.

    Args:
        args: Arguments after ``push``.
        git_opts: Global git options of the command.
        ctx: The command's context.

    Returns:
        The push action, or nothing for a push to a local path.

    Raises:
        GateError: If the target repository can't be determined.
    """
    check_env(ctx, "`git push`")
    remote: str | None = None
    positionals: list[str] = []
    force = False
    every_branch = False
    tags = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            positionals.extend(args[i + 1 :])
            break
        if arg.startswith("--repo="):
            remote = arg.partition("=")[2]
        elif arg in PUSH_VALUE_OPTIONS:
            if arg == "--repo" and i + 1 < len(args):
                remote = args[i + 1]
            i += 1
        elif arg.startswith("--"):
            # git accepts unique abbreviations of long options (--forc, --mirr)
            name = arg.partition("=")[0]
            force = force or (len(name) > 2 and any(o.startswith(name) for o in PUSH_FORCE_OPTIONS))
            # An ambiguous abbreviation counts as all branches: stricter
            every_branch = every_branch or (
                len(name) > 2 and any(o.startswith(name) for o in PUSH_ALL_OPTIONS)
            )
            tags = tags or name == "--tags"
        elif arg.startswith("-"):
            # A cluster of short flags, e.g. -fu; -o takes the rest of the
            # cluster as its value (-ofoo, -oci.force), so only flags before it count
            force = force or "f" in arg[1:].partition("o")[0]
        else:
            positionals.append(arg)
        i += 1
    if positionals:
        remote = positionals[0]
        force = force or any(spec.startswith("+") for spec in positionals[1:])
    force = force or config_forces(git_opts)
    if remote is None:
        remote = default_push_remote(git_opts, ctx)
    force = force or stored_forces(remote, len(positionals) > 1, git_opts, ctx)
    repos = remote_repos(remote, git_opts, ctx)
    if repos and any(may_expand(a, SUBSTITUTION_CHARS | GLOB_CHARS) for a in args):
        # A substitution, expansion or glob may turn into -f, +refspec or another branch
        raise GateError("cannot tell what `git push` pushes: an argument isn't expanded")
    if not repos:
        return []
    if every_branch:
        branches = local_branches(git_opts, ctx)
        if branches is not None:
            more = refspec_targets(positionals[1:], remote, git_opts, ctx)
            branches = None if more is None else branches + more
    elif positionals[1:] or tags:
        branches = refspec_targets(positionals[1:], remote, git_opts, ctx)
    else:
        branches = default_targets(remote, git_opts, ctx)
    return [
        GitPush(
            "push",
            repos,
            "git push",
            force,
            branches=None if branches is None else tuple(dict.fromkeys(branches)),
            remote_head=remote_head(remote, git_opts, ctx),
            doubt=push_doubt(positionals, every_branch, tags, ctx),
            remedy="run it in a command of its own, or name the remote and the destination "
            "literally (`git push origin HEAD:<branch>`)",
        )
    ]


def check_env(ctx: Context, what: str) -> None:
    """Refuse to read git's state after an earlier change of its environment.

    Args:
        ctx: The command's context.
        what: The gated command, for the message.

    Raises:
        GateError: If another command runs before the gated one or alongside
            it and the line changed git's environment so far.
    """
    if ctx.shell.compound and ctx.shell.env_change:
        raise GateError(
            f"cannot tell what {what} updates: an earlier command in the same line changes "
            "git's environment (GIT_DIR, GIT_CONFIG*, HOME, ...); run it in a command of its own"
        )


def push_doubt(positionals: Sequence[str], every_branch: bool, tags: bool, ctx: Context) -> str:
    """Tell whether an earlier command may change what a push updates.

    The gate reads the current branch, the local branches and the push
    settings when the hook runs, but the commands before ``git push`` in the
    same line run first and may change them (``git checkout -B main && git
    push origin HEAD``). Only commands that may switch the branch or change
    push settings count (``may_switch``, ``branch_doubt``); a pipe to
    ``tail``, ``sleep`` or ``git commit`` doesn't. A destination named
    literally (``HEAD:feat``, ``feat:feat``) doesn't depend on them: git
    may push a refspec without one elsewhere, through its upstream,
    ``push.default``, the remote's stored refspecs or a symbolic ref.

    Args:
        positionals: The remote and the refspecs, as given.
        every_branch: Whether the push names ``--all`` or ``--branches``.
        tags: Whether the push names ``--tags``.
        ctx: The command's context.

    Returns:
        Why the branches may differ, or an empty string.
    """
    if not branch_doubt(ctx.shell):
        return ""
    changed = "an earlier command in the same line may change {}".format
    if not positionals:
        # The remote comes from the current branch's settings
        return changed("the current branch")
    if every_branch:
        return changed("the local branches")
    refspecs = positionals[1:]
    if not refspecs and not tags:
        return changed("the current branch or the push settings")
    for spec in refspecs:
        src, colon, dst = spec.removeprefix("+").partition(":")
        if dst:
            continue
        if colon and not src:
            return changed("the local branches")
        if src in ("HEAD", "@"):
            return changed("the current branch")
        return changed(f"where git pushes {src!r}")
    return ""


@dataclass(frozen=True)
class BranchUpdate(Action):
    """An action that creates, updates or deletes branches on a remote.

    Attributes:
        branches: The remote branches the action creates, updates or deletes
            (names without ``refs/heads/``); empty if it updates no branch
            (e.g. only tags), None if the gate can't tell.
        remote_head: The remote's default branch as the local clone knows it
            (``refs/remotes/<remote>/HEAD``), or None.
        doubt: Why the branches the gate read may not be the ones the action
            updates (a word the shell expands, a file, the current branch or
            other local state that an earlier command may change), or an
            empty string.
        remedy: What to do instead, for the ``ask`` that a doubt brings.
    """

    branches: tuple[str, ...] | None = ()
    remote_head: str | None = None
    doubt: str = ""
    remedy: str = "name the branch literally, in a command of its own"


@dataclass(frozen=True)
class GitPush(BranchUpdate):
    """A ``git push``, with the branches it updates on the remote."""


@dataclass(frozen=True)
class ApiBranchWrite(BranchUpdate):
    """A ``gh api`` call that writes a branch.

    A ``git/refs`` or ``contents`` write or a rename (``branches/<b>/rename``).
    Branch merges (``merges``) and fork syncs (``merge-upstream``) are denied
    in ``gh_api`` before; their routes stay here for calls whose method the
    gate can't expand, which ask.

    Attributes:
        default: Whether the call writes the repository's default branch,
            whatever its name (a contents write without ``branch``).
        unclear: Why the gate can't tell the branch, if ``branches`` is None.
        hint: How to name the branch for the route, for an ``ask``.
    """

    default: bool = False
    unclear: str = ""
    hint: str = ""


def refspec_targets(
    refspecs: Sequence[str], remote: str | None, git_opts: Sequence[str], ctx: Context
) -> list[str] | None:
    """Find the remote branches that refspecs update.

    git may push a refspec without a destination (``feat``) to another
    name: the destination that ``remote.<name>.push`` maps it to, or the
    branch's upstream (``branch.<name>.merge``) with
    ``push.default=upstream``. Such a push counts these names too. git
    doesn't rename ``HEAD`` or ``@``.

    Args:
        refspecs: The refspecs (``main``, ``+main``, ``HEAD:main``,
            ``refs/heads/main``, ``:main``, ``src:dst``).
        remote: The remote of the command, for the renames above; None for
            the stored refspecs of a remote, which git doesn't rename.
        git_opts: Global git options of the command.
        ctx: The command's context.

    Returns:
        The branch names (tags and other refs left out), or None if a
        refspec's destination can't be told: a pattern (``*``), ``:`` alone
        (matching branches) where the local branches can't be listed,
        ``HEAD`` on a detached HEAD, a destination ``HEAD``.
    """
    found: list[str] = []
    renames: tuple[list[str], bool] | None = None
    for spec in refspecs:
        spec = spec.removeprefix("+")
        src, colon, dst = spec.partition(":")
        if colon and not src and not dst:
            branches = local_branches(git_opts, ctx)
            if branches is None:
                return None
            found += branches
            continue
        # git renames a local branch named without destination, never HEAD
        # (or @), and rejects an empty destination (feat:)
        renamed = not colon and src not in ("HEAD", "@")
        if not colon or not dst:
            dst = src
            if dst in ("HEAD", "@"):
                current = current_branch(git_opts, ctx)
                if current is None:
                    return None
                dst = current
            else:
                found += symref_target(dst, git_opts, ctx)
        if renamed and remote is not None:
            if renames is None:
                renames = push_renames(remote, git_opts, ctx)
            stored, upstream_mode = renames
            local = dst.removeprefix("refs/heads/").removeprefix("heads/")
            mapped = mapped_targets(stored, f"refs/heads/{local}")
            if mapped is None:
                return None
            found += mapped
            if upstream_mode:
                upstream = run_git([*git_opts, "config", "--get", f"branch.{local}.merge"], ctx)
                if upstream:
                    found.append(upstream.removeprefix("refs/heads/"))
        if "*" in dst or dst in ("HEAD", "@"):
            return None
        if dst.startswith("refs/"):
            if not dst.startswith("refs/heads/"):
                continue
            dst = dst.removeprefix("refs/heads/")
        elif dst.startswith("heads/"):
            # git also takes heads/<name> for a branch
            dst = dst.removeprefix("heads/")
        found.append(dst)
    return found


def symref_target(src: str, git_opts: Sequence[str], ctx: Context) -> list[str]:
    """Find the branch that a local branch points to as a symbolic ref.

    git pushes a symbolic branch ref (``refs/heads/feat`` pointing to
    ``refs/heads/main``) like ``HEAD``: to the branch it points to. The
    lookup runs for every refspec without destination, also in a push of
    its own, because the symbolic ref may exist before the line runs (no
    earlier command needed), and a push of ``feat`` would then update a
    protected ``main`` unseen.

    Args:
        src: The source of a refspec without destination.
        git_opts: Global git options of the command.
        ctx: The command's context.

    Returns:
        The target branch's name, or nothing if ``src`` is no symbolic ref
        to a branch.
    """
    if src.startswith("refs/") and not src.startswith("refs/heads/"):
        return []
    local = src.removeprefix("refs/heads/").removeprefix("heads/")
    target = run_git([*git_opts, "symbolic-ref", "-q", f"refs/heads/{local}"], ctx)
    if not target or not target.startswith("refs/heads/"):
        return []
    return [target.removeprefix("refs/heads/")]


def is_remote_name(remote: str, git_opts: Sequence[str], ctx: Context) -> bool:
    """Tell a remote name from a URL or a path.

    Args:
        remote: The remote of the command.
        git_opts: Global git options of the command.
        ctx: The command's context.

    Returns:
        True for a plain word, and for a word with ``/`` (``my/fork``)
        that ``git remote`` lists; False for URLs and paths.
    """
    if "/" not in remote and ":" not in remote:
        return True
    if ":" in remote:
        return False
    names = run_git([*git_opts, "remote"], ctx) or ""
    return remote in names.splitlines()


def push_renames(remote: str, git_opts: Sequence[str], ctx: Context) -> tuple[list[str], bool]:
    """Find the settings by which git may rename a refspec without destination.

    Args:
        remote: The remote name or URL.
        git_opts: Global git options of the command.
        ctx: The command's context.

    Returns:
        The refspecs of ``remote.<name>.push`` (none for a URL), and
        whether ``push.default`` is ``upstream`` or ``tracking``.
    """
    stored = ""
    if is_remote_name(remote, git_opts, ctx):
        stored = run_git([*git_opts, "config", "--get-all", f"remote.{remote}.push"], ctx) or ""
    mode = (run_git([*git_opts, "config", "--get", "push.default"], ctx) or "").lower()
    return stored.splitlines(), mode in ("upstream", "tracking")


def mapped_targets(stored: Sequence[str], ref: str) -> list[str] | None:
    """Map a local branch through the refspecs of ``remote.<name>.push``.

    Args:
        stored: The stored refspecs.
        ref: The local branch's full name (``refs/heads/<name>``).

    Returns:
        The destinations of the refspecs whose source matches the branch
        (branch names; other refs left out), or None if a matching refspec has no
        destination the gate can tell (``HEAD`` or a pattern).
    """
    found: list[str] = []
    for spec in stored:
        src, colon, dst = spec.removeprefix("+").partition(":")
        if not colon or not dst:
            dst = src
        if src in ("HEAD", "@"):
            # The current branch's own refspec; the command names it already
            continue
        if not src.startswith("refs/"):
            src = f"refs/heads/{src.removeprefix('heads/')}"
        if "*" in src:
            head, _, tail = src.partition("*")
            if not (ref.startswith(head) and ref.endswith(tail) and len(ref) >= len(src) - 1):
                continue
            dst = dst.replace("*", ref[len(head) : len(ref) - len(tail)])
        elif src != ref:
            continue
        if dst in ("HEAD", "@") or "*" in dst:
            return None
        if dst.startswith("refs/"):
            if not dst.startswith("refs/heads/"):
                continue
            dst = dst.removeprefix("refs/heads/")
        found.append(dst.removeprefix("heads/"))
    return found


def default_targets(remote: str, git_opts: Sequence[str], ctx: Context) -> list[str] | None:
    """Find the remote branches that a push without refspecs updates.

    Args:
        remote: The remote name or URL.
        git_opts: Global git options of the command.
        ctx: The command's context.

    Returns:
        The destinations of ``remote.<name>.push`` if set, all local
        branches for ``push.default=matching``, none for ``nothing``, else
        the current branch, plus its upstream branch for ``upstream``
        (``tracking``) and, for ``simple`` (the default), where the branch's
        remote is the push's remote; None if the HEAD is detached or a
        stored refspec can't be read.
    """
    if is_remote_name(remote, git_opts, ctx):
        stored = run_git([*git_opts, "config", "--get-all", f"remote.{remote}.push"], ctx)
        if stored:
            return refspec_targets(stored.splitlines(), None, git_opts, ctx)
    mode = (run_git([*git_opts, "config", "--get", "push.default"], ctx) or "").lower()
    if mode == "nothing":
        return []
    if mode == "matching":
        return local_branches(git_opts, ctx)
    current = current_branch(git_opts, ctx)
    if current is None:
        return None
    found = [current]
    if mode not in ("upstream", "tracking", "simple", ""):
        # current: the branch's own name
        return found
    if mode not in ("upstream", "tracking"):
        # simple: the upstream counts where the push goes to the branch's
        # remote (git refuses a differing name there); a fork's doesn't
        tracked = run_git([*git_opts, "config", "--get", f"branch.{current}.remote"], ctx)
        if tracked != remote:
            return found
    upstream = run_git([*git_opts, "config", "--get", f"branch.{current}.merge"], ctx)
    if upstream:
        found.append(upstream.removeprefix("refs/heads/"))
    return found


def current_branch(git_opts: Sequence[str], ctx: Context) -> str | None:
    """Get the current branch.

    Args:
        git_opts: Global git options of the command.
        ctx: The command's context.

    Returns:
        The branch name, or None on a detached HEAD or outside a repository.
    """
    return run_git([*git_opts, "symbolic-ref", "--short", "-q", "HEAD"], ctx) or None


def local_branches(git_opts: Sequence[str], ctx: Context) -> list[str] | None:
    """List the local branches, which ``--all``, ``:`` and ``matching`` push.

    Args:
        git_opts: Global git options of the command.
        ctx: The command's context.

    Returns:
        The branch names, or None if git can't list them.
    """
    listed = run_git([*git_opts, "for-each-ref", "--format=%(refname:short)", "refs/heads/"], ctx)
    return None if listed is None else listed.splitlines()


def remote_head(remote: str, git_opts: Sequence[str], ctx: Context) -> str | None:
    """Get a remote's default branch as the local clone records it.

    Args:
        remote: The remote name (a URL has no such record).
        git_opts: Global git options of the command.
        ctx: The command's context.

    Returns:
        The branch name from ``refs/remotes/<remote>/HEAD``, or None.
    """
    if not is_remote_name(remote, git_opts, ctx):
        return None
    head = run_git([*git_opts, "symbolic-ref", "--short", "-q", f"refs/remotes/{remote}/HEAD"], ctx)
    if not head or not head.startswith(f"{remote}/"):
        return None
    return head.removeprefix(f"{remote}/")


def config_forces(git_opts: Sequence[str]) -> bool:
    """Tell whether ``-c`` settings make a push force (or hide its target).

    Args:
        git_opts: Global git options of the command.

    Returns:
        True if ``remote.<name>.push`` holds a ``+`` refspec or
        ``remote.<name>.mirror`` is set to anything but false.

    Raises:
        GateError: If ``url.<base>.pushInsteadOf`` redirects the push.
    """
    force = False
    for opt, value in itertools.pairwise(git_opts):
        if opt != "-c":
            continue
        key, _, setting = value.partition("=")
        key = key.lower()
        if re.fullmatch(r"remote\..+\.push", key):
            force = force or "+" in setting
        elif re.fullmatch(r"remote\..+\.mirror", key):
            force = force or setting.lower() not in FALSE_VALUES
        elif re.fullmatch(r"url\..+\.pushinsteadof", key):
            raise GateError("cannot tell where `git push` goes: -c sets pushInsteadOf")
    return force


def stored_forces(remote: str, refspecs: bool, git_opts: Sequence[str], ctx: Context) -> bool:
    """Tell whether a remote's stored settings make a push force.

    Args:
        remote: The remote name (a URL has no settings).
        refspecs: Whether the command names refspecs, which replace
            ``remote.<name>.push``.
        git_opts: Global git options of the command.
        ctx: The command's context.

    Returns:
        True if ``remote.<name>.mirror`` is set to anything but false, or
        ``remote.<name>.push`` holds a ``+`` refspec that the push uses.
    """
    if not is_remote_name(remote, git_opts, ctx):
        return False
    found = run_git([*git_opts, "config", "--get-regexp", r"^remote\."], ctx) or ""
    for entry in found.splitlines():
        key, _, value = entry.partition(" ")
        if key == f"remote.{remote}.mirror" and value.lower() not in FALSE_VALUES:
            return True
        if key == f"remote.{remote}.push" and not refspecs and "+" in value:
            return True
    return False


def default_push_remote(git_opts: Sequence[str], ctx: Context) -> str:
    """Find the remote that a bare ``git push`` uses.

    Args:
        git_opts: Global git options of the command.
        ctx: The command's context.

    Returns:
        The remote name.

    Raises:
        GateError: If the working directory is not a git repository.
    """
    if run_git([*git_opts, "rev-parse", "--git-dir"], ctx) is None:
        raise GateError("cannot tell which repository `git push` targets")
    branch = run_git([*git_opts, "symbolic-ref", "--short", "-q", "HEAD"], ctx)
    keys = ["remote.pushDefault"]
    if branch:
        keys = [f"branch.{branch}.pushRemote", *keys, f"branch.{branch}.remote"]
    for key in keys:
        value = run_git([*git_opts, "config", "--get", key], ctx)
        if value:
            return value
    return "origin"


def git_actions(words: Sequence[str], ctx: Context, depth: int) -> list[Action]:
    """Find gated actions in a git command: risky options, pushes and aliases.

    Risky options (``profile_gate_git``) are denied or asked about whatever
    the repository; where they are found, a push whose target can't be told
    asks instead of hiding their denial.

    Args:
        words: The words from ``git`` on.
        ctx: The command's context.
        depth: The nesting depth (shell strings, aliases).

    Returns:
        The gated actions.

    Raises:
        GateError: If a gated action's target can't be determined and the
            command has no risky option.
    """
    risks: list[Action] = []
    for finding in git_findings(words, ctx.cwd):
        kind = Denied if finding.verdict == "deny" else Asked
        # Kind "push" only fills the field: evaluate decides Denied and Asked
        # by their class, whatever the repository
        risks.append(kind("push", (), "git", finding.force, reason=finding.reason))
    if help_only(words):
        # git prints the usage and acts on nothing
        return risks
    try:
        actions = repo_actions(words, ctx, depth)
    except GateError as exc:
        if not risks:
            raise
        actions = [Asked("push", (), "git", reason=str(exc))]
    if any(a.force for a in actions):
        # The push check names the repository: its denial says it better
        risks = [r for r in risks if not r.force]
    return risks + actions


def repo_actions(words: Sequence[str], ctx: Context, depth: int) -> list[Action]:
    """Find the pushes in a git command, through its aliases.

    Args:
        words: The words from ``git`` on.
        ctx: The command's context.
        depth: The nesting depth (shell strings, aliases).

    Returns:
        The gated actions.

    Raises:
        GateError: If a gated action's target can't be determined.
    """
    git_opts: list[str] = []
    i = 1
    while i < len(words) and words[i].startswith("-"):
        opt = words[i]
        name = opt.partition("=")[0]
        takes_value = opt in GIT_VALUE_OPTIONS and i + 1 < len(words)
        if name in GIT_CONTEXT_OPTIONS:
            if takes_value:
                value = words[i + 1]
                if opt in GIT_PATH_OPTIONS:
                    # After an earlier -C, a literal ~ would be relative to another directory
                    base = None if "-C" in git_opts else ctx.cwd
                    value = expand_tilde(value, base)
                git_opts.extend([opt, value])
            else:
                git_opts.append(opt)
        i += 2 if takes_value else 1
    if i >= len(words):
        return []
    sub, args = words[i], list(words[i + 1 :])
    if may_expand(sub, GLOB_CHARS):
        # git {push,origin} main, git pu?h: the shell may make a push of it
        raise GateError(f"cannot tell which git command {sub!r} runs")
    if sub == "push":
        return [] if asks_help(args) else push_action(args, git_opts, ctx)
    if sub == "remote":
        record_remote(args, ctx)
    if sub == "config":
        record_config(args, ctx)
    if sub in GIT_BUILTINS:
        return []
    if ctx.shell.alias_config:
        raise GateError(f"cannot check `git {sub}`: the command sets git aliases first")
    alias = run_git([*git_opts, "config", "--get", f"alias.{sub}"], ctx)
    if not alias:
        return []
    if alias.startswith("!"):
        # The alias runs in a shell of its own, after the commands before it
        shell = Shell(
            compound=ctx.shell.compound,
            env_change=ctx.shell.env_change,
            switched=ctx.shell.switched,
            line_switches=ctx.shell.line_switches,
            any_switches=ctx.shell.any_switches,
            gh_default=ctx.shell.gh_default,
            later=ctx.shell.later,
            anywhere=ctx.shell.anywhere,
        )
        return actions_in(alias[1:] + " " + shlex.join(args), ctx.cwd, depth + 1, shell)
    return git_actions(["git", *git_opts, *shlex.split(alias), *args], ctx, depth + 1)


def record_config(args: Sequence[str], ctx: Context) -> None:
    """Note a ``git config`` call that changes remotes or aliases.

    Reads (``--get``, ``--list``, ``get``, ``list``) change nothing.

    Args:
        args: Arguments after ``config``.
        ctx: The command's context; its shell state is updated.
    """
    if any(
        a in ("--get", "--get-all", "--get-regexp", "--list", "-l", "get", "list") for a in args
    ):
        return
    keys = [a.lower() for a in args if not a.startswith("-")]
    if any(k.startswith(("remote.", "url.")) for k in keys):
        ctx.shell.remote_config = True
    if any(k.startswith("alias.") for k in keys):
        ctx.shell.alias_config = True


def record_remote(args: Sequence[str], ctx: Context) -> None:
    """Remember a remote that ``git remote add`` or ``set-url`` defines.

    Options are skipped (``-f``, ``-t <branch>``, ``--push``, ...); an added
    URL is kept next to earlier ones, so that every URL a name was given in
    the command line counts.

    Args:
        args: Arguments after ``remote``.
        ctx: The command's context; its shell state is updated.
    """
    value_options = {"-t", "-m", "--track", "--master"}
    positionals: list[str] = []
    i = 1
    while i < len(args):
        arg = args[i]
        if arg in value_options:
            i += 1
        elif not arg.startswith("-"):
            positionals.append(arg)
        i += 1
    if args[:1] in (["add"], ["set-url"]) and len(positionals) >= 2:
        name, url = positionals[0], positionals[1]
        ctx.shell.remotes.setdefault(name, []).append(url)


def gh_default_repos(ctx: Context) -> tuple[str, ...]:
    """Find the repositories that gh may pick as the default.

    ``GH_REPO`` wins; then a remote marked by ``gh repo set-default``;
    otherwise every remote counts, so that the strictest profile applies.
    After ``gh repo set-default`` or a ``git config`` of ``remote.*`` keys
    (``gh-resolved``) earlier in the line, the gate can't read the default.

    Args:
        ctx: The command's context.

    Returns:
        The candidate repositories.

    Raises:
        GateError: If there are none.
    """
    gh_repo = ctx.env.get("GH_REPO", os.environ.get("GH_REPO"))
    if gh_repo:
        repo = repo_from_gh_arg(gh_repo)
        if repo:
            return (repo,)
    if ctx.shell.gh_default or ctx.shell.remote_config:
        raise GateError(
            "cannot tell which repository gh targets: an earlier command in the same line"
            " changes gh's default repository or the remotes; name it with --repo"
        )
    names = (run_git(["remote"], ctx) or "").split()
    names.sort(key=lambda n: GH_REMOTE_ORDER.index(n) if n in GH_REMOTE_ORDER else 3)
    repos: list[str] = []
    for name in names:
        url = run_git(["remote", "get-url", name], ctx)
        repo = repo_from_url(url) if url else None
        if repo is None:
            continue
        if run_git(["config", "--get", f"remote.{name}.gh-resolved"], ctx) == "base":
            return (repo,)
        repos.append(repo)
    if not repos:
        raise GateError("cannot tell which repository gh targets")
    return tuple(dict.fromkeys(repos))


def asks_help(args: Sequence[str]) -> bool:
    """Tell whether a git, gh or glab command only prints its help.

    ``git push --help`` and ``-h``, and cobra's ``--help`` and ``-h`` in gh
    and glab, print help instead of running the command, wherever they
    stand before ``--``; not as the value of an option
    (``--body -h``, see ``HELP_VALUE_OPTIONS``).

    Args:
        args: The command's arguments.

    Returns:
        Whether one of them asks for help.
    """
    value = False
    for arg in args:
        if arg == "--":
            return False
        if not value and (arg in ("-h", "--help") or arg.startswith("--help=")):
            return True
        value = not value and arg in HELP_VALUE_OPTIONS
    return False


def command_head(words: Sequence[str]) -> tuple[list[str], list[str]]:
    """Split a gh or glab command into its command words and its arguments.

    The first two words that aren't options name the command (``api`` takes
    no subcommand); options before them (``-R x``, ``--yes=true``) go behind
    it, as cobra passes them on to the subcommand.

    Args:
        words: The words from ``gh`` or ``glab`` on.

    Returns:
        The command words (e.g. ``["pr", "merge"]``) and the other arguments.

    Raises:
        GateError: If a word up to the command words may expand into others
            (``gh {pr,merge}``, ``gh p? merge``).
    """
    head: list[str] = []
    moved: list[str] = []
    i = 1
    while i < len(words) and len(head) < 2 and head != ["api"]:
        arg = words[i]
        if arg in ("-R", "--repo"):
            moved += words[i : i + 2]
            i += 2
        elif arg.startswith("-") and arg != "-":
            moved.append(arg)
            i += 1
        else:
            head.append(arg)
            i += 1
    for word in words[1:i]:
        if may_expand(word, GLOB_CHARS):
            tool = command_name(words[0])
            raise GateError(f"cannot tell which {tool} command {word!r} runs")
    return head, list(words[i:]) + moved


def gh_actions(words: Sequence[str], ctx: Context) -> list[Action]:
    """Find gated actions in a gh command.

    Args:
        words: The words from ``gh`` on.
        ctx: The command's context.

    Returns:
        The gated actions.

    Raises:
        GateError: If a gated action's target can't be determined.
    """
    head, rest = command_head(words)
    if asks_help(rest):
        return []
    if head == ["repo", "set-default"] and not {"-v", "--view"} & set(rest):
        # Changes the repository that later gh commands of the line target
        ctx.shell.gh_default = True
    if head == ["pr", "merge"]:
        cut = next((i for i, w in enumerate(rest) if cut_at_substitution([w])), None)
        if cut is not None and not any(
            a in ("-R", "--repo") or a.startswith(("--repo=", "-R")) for a in rest[:cut]
        ):
            # The words after the substitution (--repo, ...) are lost; with
            # --repo before it, they would have to name another one
            raise GateError(
                "cannot tell what gh pr merge does: an argument isn't expanded and may hide"
                " the ones after it; quote it or put it in a variable first"
            )
        return gh_pr_merge(rest, ctx)
    if head == ["pr", "edit"]:
        return gh_pr_edit(rest, ctx)
    if head[:1] == ["api"]:
        return api_actions(gh_api, head[1:] + rest, ctx, GH_API_VALUE_OPTIONS)
    return []


@dataclass(frozen=True)
class PullMerge(Action):
    """A merge of a pull request, for the guarded paths check (``merge_asks``).

    Attributes:
        pr: The PR number, or None if the command doesn't name one (a branch,
            the current branch, a branch merge through the API).
        auto: Whether the merge is an auto-merge, which happens later.
        gitlab: Whether it merges a GitLab merge request, whose files the
            gate can't list.
    """

    pr: str | None = None
    auto: bool = False
    gitlab: bool = False


@dataclass(frozen=True)
class PullEdit(Action):
    """A change of a PR's base branch, which changes the files a merge lands.

    The gate never objects to it on its own; a guarded merge in the same
    command asks (``merge_asks``).
    """


GH_PR_EDIT_VALUE_OPTIONS = frozenset(
    {
        "-R",
        "--repo",
        "-B",
        "--base",
        "-b",
        "--body",
        "-F",
        "--body-file",
        "-t",
        "--title",
        "-m",
        "--milestone",
        "--add-assignee",
        "--remove-assignee",
        "--add-label",
        "--remove-label",
        "--add-project",
        "--remove-project",
        "--add-reviewer",
        "--remove-reviewer",
    }
)
# Options of the gated commands that take a value: a -h or --help after one
# is its value, not a request for help (see ``asks_help``)
HELP_VALUE_OPTIONS = (
    PUSH_VALUE_OPTIONS
    | GH_PR_MERGE_VALUE_OPTIONS
    | GH_PR_EDIT_VALUE_OPTIONS
    | GH_API_VALUE_OPTIONS
    | GLAB_MR_MERGE_VALUE_OPTIONS
    | GLAB_MR_CREATE_VALUE_OPTIONS
    | GLAB_API_VALUE_OPTIONS
    | frozenset().union(*GLAB_PUSH_COMMANDS.values())
)


def gh_pr_edit(args: Sequence[str], ctx: Context) -> list[Action]:
    """Turn ``gh pr edit`` arguments into an action if they change the base.

    Args:
        args: Arguments after ``edit``.
        ctx: The command's context.

    Returns:
        A base change, or nothing for other edits.

    Raises:
        GateError: If the repository of a base change can't be determined.
    """
    options, positionals = split_cobra(args, GH_PR_EDIT_VALUE_OPTIONS)
    if not ({"-B", "--base"} & set(options)):
        return []
    repo_values = options.get("-R", []) + options.get("--repo", [])
    repos: tuple[str, ...] = ()
    if repo_values:
        repo = repo_from_gh_arg(repo_values[-1])
        if repo is None:
            raise GateError(f"cannot read the repository {repo_values[-1]!r}")
        repos = (repo,)
    if positionals and positionals[0].startswith(("http://", "https://")):
        url_repo = repo_from_gh_arg(positionals[0])
        repos = tuple(dict.fromkeys((*repos, *((url_repo,) if url_repo else ()))))
    return [PullEdit("push", repos or gh_default_repos(ctx), "gh pr edit --base")]


def gh_pr_merge(args: Sequence[str], ctx: Context) -> list[Action]:
    """Turn ``gh pr merge`` arguments into an action.

    Args:
        args: Arguments after ``merge``.
        ctx: The command's context.

    Returns:
        The merge action, or nothing for ``--disable-auto``.

    Raises:
        GateError: If the repository can't be determined.
    """
    options, positionals = split_cobra(args, GH_PR_MERGE_VALUE_OPTIONS)
    if "--disable-auto" in options:
        return []
    repo_values = options.get("-R", []) + options.get("--repo", [])
    repo: str | None = None
    if repo_values:
        repo = repo_from_gh_arg(repo_values[-1])
        if repo is None:
            raise GateError(f"cannot read the repository {repo_values[-1]!r}")
    elif positionals and positionals[0].startswith(("http://", "https://")):
        repo = repo_from_gh_arg(positionals[0])
    selector = positionals[0] if positionals else ""
    if repo and selector.startswith(("http://", "https://")):
        # gh takes the repository from a PR URL even with --repo: check both
        url_repo = repo_from_gh_arg(selector)
        repos: tuple[str, ...] = tuple(dict.fromkeys(r for r in (repo, url_repo) if r))
    else:
        repos = (repo,) if repo else gh_default_repos(ctx)
    number = re.fullmatch(r"#?(\d+)|https?://.*/pull/(\d+)/?(?:[?#].*)?", selector)
    pr = (number[1] or number[2]) if number else None
    return [PullMerge("merge", repos, "gh pr merge", pr=pr, auto="--auto" in options)]


def api_actions(
    read: Callable[[dict[str, list[str]], str, Context], list[Action]],
    args: Sequence[str],
    ctx: Context,
    value_options: frozenset[str],
) -> list[Action]:
    """Turn the arguments of ``gh api`` or ``glab api`` into actions.

    Args:
        read: ``gh_api`` or ``glab_api``.
        args: Arguments after ``api``.
        ctx: The command's context.
        value_options: The options that take a value.

    Returns:
        The actions for every positional argument as the endpoint: a call
        takes one, so another may be the rest of a word that a substitution
        cut, or an unexpanded variable. One that starts with an unknown
        variable is also read without it (``without_leading_variables``).
        Where one can't be told, an action that asks stands for it, which
        hides no denial.
    """
    options, positionals = split_cobra(args, value_options)
    actions: list[Action] = body_file_asks(options, positionals, ctx) if read is gh_api else []
    unread = [a for a in args if holds_arguments(a) or OPEN_EXPANSION.search(a)]
    unread += [p for p in positionals if HIDDEN_OPTION.search(p)]
    # The endpoint is one word: another that isn't known may be an option
    several = len(positionals) > 1
    unread += [p for p in positionals if FUNCTION_ARGUMENT.fullmatch(p)]
    unread += [p for p in positionals if several and p.startswith(("$", "`"))]
    if unread:
        reason = f"cannot tell what the api call does: {unread[0]!r} may hold a method"
        actions.append(Asked("push", (), "an api call", reason=reason))
    bare = filter(None, map(without_leading_variables, positionals))
    for endpoint in dict.fromkeys([*positionals, *bare]):
        try:
            actions += read(options, endpoint, ctx)
        except GateError as error:
            actions.append(Asked("push", (), "an api call", reason=str(error)))
    return list(dict.fromkeys(actions))


def gh_api(options: dict[str, list[str]], endpoint: str, ctx: Context) -> list[Action]:
    """Turn a ``gh api`` call into actions.

    Args:
        options: The call's options (see ``split_cobra``).
        endpoint: The endpoint as given.
        ctx: The command's context.

    Returns:
        A ``Denied`` action for a hard-denied call (a merge, a delete, a
        settings, secret, access, key or webhook write, a GraphQL mutation
        outside the allow-list, a body file outside the allowed folders);
        else the gated actions: ref changes, contents writes and renames.

    Raises:
        GateError: If a gated call's repository can't be determined, a word
            that decides what the call does isn't expanded, or the call is a
            GraphQL mutation that changes refs or whose query can't be read.
    """
    # Body files are read and sent with any method, GET included
    denied = method_override_denials("gh", options, endpoint)
    denied = denied or body_file_denials(options, ctx)
    if denied:
        return denied
    given = api_methods(options, GH_API_BODY_OPTIONS)
    # A DELETE given literally is denied, even where a substitution may add
    # another -X later (agents don't write that)
    methods = option_values(options, "-X", "--method")
    literal = {m.upper() for m in methods}
    if "DELETE" in literal:
        what = f"gh api DELETE {endpoint}"
        return [Denied("push", (), what, reason=never(what, "a resource (DELETE)"))]
    known = None if cut_at_substitution(call_words(options, endpoint)) else given
    if known == frozenset({"GET"}):
        # A read: no gated route takes GET
        return []
    keys = [f.partition("=")[0] for f in option_values(options, *GH_API_FIELD_OPTIONS)]
    rules = API_RULES + DENY_RULES
    if any(k == "base" or "$" in k or "`" in k for k in keys) or "--input" in options:
        rules += (PULL_BASE_RULE,)
    # Reads returned above: without -X, fields or --input make it a POST. Of
    # several methods, each counts
    verbs = sorted(literal or {"POST"})
    endpoints = gh_endpoints(endpoint)
    denied = route_denials(endpoints, verbs)
    if denied and len(methods) > 1 and mark_unexpanded(endpoint) == endpoint:
        # An unknown method beside a known one hides no denial
        return denied
    check_api_expanded(options, [endpoint], GH_API_TEXT_OPTIONS, "gh", rules)
    check_denied_expanded(options, [endpoint])
    check_shell_expanded(options, [endpoint], methods)
    if denied:
        return denied
    fields = option_values(options, "-f", "--raw-field", "-F", "--field")
    inputs = options.get("--input", [])
    # GitHub.com serves GraphQL at graphql, GitHub Enterprise Server at
    # api/graphql, and gh sends the fields as the body at any spelling. The
    # REST rules below still apply, e.g. to a file named graphql
    if any(GRAPHQL_ROUTE.search(e) for e in endpoints):
        check_graphql_url(endpoint)
        denied = graphql_actions(fields + [f"query=@{i}" for i in inputs], ctx)
        if denied:
            return denied
    # A PATCH of a PR's base changes the files a later merge lands; a field
    # whose key isn't expanded, or an --input body, may set the base
    keys = [f.partition("=")[0] for f in fields]
    sets_base = any(k == "base" or "$" in k or "`" in k for k in keys) or any(
        input_sets(i, frozenset({"base"}), ctx) for i in inputs
    )
    raw = [(f, False) for f in option_values(options, "-f", "--raw-field")]
    typed = [(f, True) for f in option_values(options, "-F", "--field")]
    query = endpoint.partition("#")[0].partition("?")[2]
    params = tuple(urllib.parse.parse_qsl(query, keep_blank_values=True))
    body = ApiBody(tuple(raw + typed), tuple(inputs), params, endpoint)
    actions: list[Action] = []
    release = next(filter(RELEASE_ROUTE.search, endpoints), None)
    # GitHub may take a POST for a PATCH, and gh sends one without -X
    if release and not {"PATCH", "POST"}.isdisjoint(verbs):
        actions = publish_actions(f"gh api {'/'.join(verbs)} {release}", body, ctx)
        if any(isinstance(action, Denied) for action in actions):
            return actions
    for route, method in itertools.product(endpoints, verbs):
        actions += gh_rest_actions(route, method, sets_base, ctx, body)
    return list(dict.fromkeys(actions))


def route_denials(endpoints: Sequence[str], verbs: Sequence[str]) -> list[Action]:
    """Deny a ``gh api`` write that no profile allows.

    Args:
        endpoints: The readings of the endpoint (see ``gh_endpoints``).
        verbs: The methods the call names, upper case.

    Returns:
        A ``Denied`` action for the first denied route, or nothing.
    """
    for route, method in itertools.product(endpoints, verbs):
        change = api_denial(route, method)
        if change:
            call = f"gh api {method} {route}"
            return [Denied("push", (), call, reason=never(call, change))]
    return []


def publish_actions(what: str, body: ApiBody, ctx: Context) -> list[Action]:
    """Stop an edit of a release that publishes it.

    Args:
        what: The call, e.g. ``gh api PATCH repos/o/r/releases/1``.
        body: The call's fields, ``--input`` files and query parameters.
        ctx: The command's context.

    Returns:
        A ``Denied`` action if the call sets one of ``PUBLISHING_KEYS``, an
        ``Asked`` one if a field's name isn't expanded or an ``--input`` body
        may set one, or nothing: other edits (the notes) go by the profile.
    """
    names = [item.partition("=")[0] for item, _ in body.fields] + [key for key, _ in body.query]
    keys = {name.partition("[")[0].strip().lower() for name in names}
    if keys & PUBLISHING_KEYS:
        return [Denied("push", (), what, reason=never(what, "whether a release is published"))]
    unknown = any("$" in name or "`" in name for name in names)
    if unknown or any(input_sets(i, PUBLISHING_KEYS, ctx) for i in body.inputs):
        reason = f"cannot tell whether {what} publishes the release (draft, make_latest)"
        return [Asked("push", (), what, reason=reason)]
    return []


def call_words(options: Mapping[str, list[str]], endpoint: str) -> list[str]:
    """List the words of an API call.

    Args:
        options: The call's options.
        endpoint: The endpoint.

    Returns:
        The endpoint, the options and their values.
    """
    return [endpoint, *options, *(v for values in options.values() for v in values)]


def method_override_denials(
    tool: str, options: Mapping[str, list[str]], endpoint: str
) -> list[Action]:
    """Deny an API call that asks the server to take it for another method.

    Args:
        tool: ``gh`` or ``glab``.
        options: The call's options.
        endpoint: The endpoint as given.

    Returns:
        A ``Denied`` action if a header, field or query parameter overrides
        the method, or nothing.
    """
    what = f"{tool} api with a method override"
    reason = f"{what}: name the method with -X, so that the gate can check it"
    return [Denied("push", (), what, reason=reason)] if overrides_method(options, endpoint) else []


def never(what: str, change: str) -> str:
    """Say why a ``gh api`` write is denied in every profile.

    Args:
        what: The call, e.g. ``gh api PUT repos/o/r/hooks``.
        change: What it would change, e.g. ``a webhook``.

    Returns:
        The reason.
    """
    return (
        f"{what} changes {change}: agents never do this through gh api "
        "(merge with gh pr merge; settings, secrets, access, keys, webhooks, "
        "releases, deployment approvals and deletes stay with the user)"
    )


def file_roots() -> list[Path]:
    """List the folders that ``gh api`` body files may be in.

    Returns:
        ``CLAUDE_TMP`` and the absolute or ``~/`` folders of
        ``FILE_ROOTS_ENV``, with symlinks resolved. The hook's own
        ``$TMPDIR`` doesn't count: outside the sandbox it is often unset or
        ``/tmp``, which holds other users' and tools' files.
    """
    names = [str(CLAUDE_TMP)]
    names += os.environ.get(FILE_ROOTS_ENV, "").split(":")
    roots: list[Path] = []
    for name in filter(None, names):
        if name == "~" or name.startswith("~/"):
            name = os.path.expanduser(name)
        if os.path.isabs(name):
            roots.append(Path(os.path.realpath(name)))
    return roots


def body_files(options: Mapping[str, list[str]]) -> list[str]:
    """List the files that a ``gh api`` call names (``-F key=@file``, ``--input file``).

    Args:
        options: The call's options.

    Returns:
        The paths as given.
    """
    fields = (value.partition("=")[2] for value in option_values(options, "-F", "--field"))
    named = [value[1:] for value in fields if value.startswith("@")]
    return named + option_values(options, "--input")


def printed_names(words: Iterable[str], shell: Shell) -> list[str]:
    """Expand the words of files that the line prints (``Shell.printed``).

    Args:
        words: The words.
        shell: The shell state.

    Returns:
        The words. A filter's file (``FILTER_FILE``) counts here only if it
        stays unknown: like a reader's file, it is then in an unknown folder.
    """
    names: list[str] = []
    for word in sorted(words):
        given = word.removeprefix(FILTER_FILE)
        if given == word or EXPANDING.search(substitute(given, shell)):
            names.append(expand(given, shell))
    return names


def writers(path: str, ctx: Context) -> list[tuple[bool, frozenset[str]]]:
    """Find what earlier commands of the line write into a file (``Shell.written``).

    Args:
        path: The file, as the call or a command names it.
        ctx: The call's context.

    Returns:
        For each command that may write it, whether the gate can't tell what
        (otherwise it is the line's own text or files that the line prints),
        and the words of the files that go into it.
    """
    if not ctx.shell.compound or path in STDIN_PATHS:
        return []
    target = os.path.join(ctx.cwd or "/", os.path.expanduser(path))
    # Named inside a script (python3 -c "open('b.json', 'w')")
    inside = re.compile(rf"(?<![\w./-])(?:{re.escape(path)}|{re.escape(target)})(?![\w-])")
    found: list[tuple[bool, frozenset[str]]] = []
    for word, unknown, sources, by in ctx.shell.written:
        runs = expand(by, ctx.shell)
        if by and command_name(runs) in PLAIN - {"sed"}:
            continue
        name = expand(word, ctx.shell)
        named = name == path or names_file(name, target, ctx.cwd)
        if unknown and not named:
            full = os.path.normpath(os.path.join(ctx.cwd or "/", os.path.expanduser(name)))
            copied = "*" in name and fnmatch.fnmatchcase(os.path.normpath(target), full)
            named = copied or bool(inside.search(name))
        if named:
            found.append((unknown, frozenset(ctx.shell.printed) if sources is None else sources))
    return found


def sent_words(options: Mapping[str, list[str]], ctx: Context) -> set[str]:
    """List the files whose content the line's commands may pass on to a ``gh api`` call.

    Args:
        options: The call's options.
        ctx: The command's context.

    Returns:
        The words (see ``printed_files``): every file that the line prints if
        the call reads its standard input or a field holds a substitution, an
        unknown variable or what ``xargs`` fills in; and the files that go
        into a file that the line writes first and the call sends.
    """
    paths = body_files(options)
    fields = option_values(options, *GH_API_FIELD_OPTIONS)
    # An expansion the gate can't tell may hold what a substitution printed
    unknown = any(FIELD_EXPANSION.search(value) for value in fields)
    words: set[str] = set()
    if ctx.substituted or unknown or STDIN_PATHS.intersection(paths):
        words |= ctx.shell.printed
    todo = paths + word_names(words, ctx.shell)
    seen: set[str] = set()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        for _, sources in writers(path, ctx):
            words |= sources
            todo += word_names(sources, ctx.shell)
    return words


def word_names(words: Iterable[str], shell: Shell) -> list[str]:
    """Get the names that words of printed files may stand for, whether or not they exist yet.

    Args:
        words: The words (see ``printed_files``).
        shell: The shell state.

    Returns:
        The words, expanded and without their marks.
    """
    return [expand(w.lstrip(COUNT_WORD + FILTER_WORD + FILTER_FILE), shell) for w in words]


def body_file_asks(
    options: Mapping[str, list[str]], endpoints: Sequence[str], ctx: Context
) -> list[Action]:
    """Ask where the gate can't tell what the files or the input of a ``gh api`` call hold.

    Args:
        options: The call's options.
        endpoints: The endpoints that the call may have.
        ctx: The command's context.

    Returns:
        An action that asks if an earlier command of the line writes a file
        that the call sends, itself or through other commands
        (``sent_words``), and either the gate can't tell what (``writers``)
        or the file may hold a GraphQL query, or if a program feeds the
        call's standard input (``Shell.fed``); else nothing.
    """
    paths = body_files(options)
    queries: list[str] = []
    if any(GRAPHQL_ROUTE.search(e) for given in endpoints for e in gh_endpoints(given)):
        fields = option_values(options, "-F", "--field")
        queries = [f.removeprefix("query=@") for f in fields if f.startswith("query=@")]
        queries += option_values(options, "--input")
    reason = ""
    # A name in an unknown folder is denied anyway, or not a file
    passed = (n for n in word_names(sent_words(options, ctx), ctx.shell) if n[:1] != "$")
    for path in sorted({*paths, *passed}):
        how = writers(path, ctx)
        if any(unknown for unknown, _ in how) or (how and path in queries):
            reason = (
                f"an earlier command in the same line may write {path!r}, which gh api sends:"
                " write it in a command of its own"
            )
    # The name may come from a variable (C=cat; $C file | gh api ...)
    names = (command_name(expand(name, ctx.shell)) for name in ctx.shell.fed)
    fed = sorted(name for name in names if name not in PLAIN)
    if fed and {*STDIN_PATHS, PROCESS.translate(MARKS)}.intersection(paths):
        reason = (
            f"cannot tell what {fed[0]} sends through gh api: write it to a file"
            f" in {CLAUDE_TMP} in a command of its own, then name the file"
        )
    return [Asked("push", (), "gh api", reason=reason)] if reason else []


def body_file_denials(options: Mapping[str, list[str]], ctx: Context) -> list[Action]:
    """Deny ``gh api`` body files outside the allowed folders.

    gh reads ``-F key=@file`` and ``--input file`` and sends their content,
    so a file elsewhere (``~/.ssh``, ``/etc``, a dotfile) may leak a secret.
    The same holds for the files whose content other commands of the line
    may pass on to the call (``sent_words``).
    A file name the gate can't expand (``$D/$i.md`` in a loop) passes in an
    allowed folder named literally; a folder it can't expand is denied.

    Args:
        options: The call's options.
        ctx: The command's context.

    Returns:
        A ``Denied`` action for the first file outside the allowed folders,
        or nothing.

    Raises:
        GateError: If the shell may expand a file's path to several words, or
            a relative path has no working directory.
    """
    paths = body_files(options)
    paths += file_names(printed_names(sent_words(options, ctx), ctx.shell), ctx.cwd)
    for value in option_values(options, "-F", "--field"):
        if "=" not in value and value.startswith(("$", "`")):
            what = f"gh api with the field {value}"
            reason = (
                f"{what}: the gate can't tell whether it sends a file; write the field's name "
                f"and the file's folder out (-F body=@{CLAUDE_TMP}/<name>)"
            )
            return [Denied("push", (), what, reason=reason)]
    for path in paths:
        if path in STDIN_PATHS or path == "/dev/null" or path == PROCESS.translate(MARKS):
            continue
        folder, _, base = path.rpartition("/")
        if "$" in path or "`" in path:
            # A leading variable may hold a whole path
            lead = not folder and not path.startswith("/") and base.startswith(("$", "`"))
            if "$" in folder or "`" in folder or base.startswith(".") or lead:
                what = f"gh api with the file {path}"
                reason = (
                    f"{what}: the gate can't tell which folder the file is in; name the folder "
                    f"literally (an absolute path such as -F body=@{CLAUDE_TMP}/<name>), so "
                    "that it can check it"
                )
                return [Denied("push", (), what, reason=reason)]
            # Each unexpanded part counts as one file name: check the folder
            path = f"{folder}/x" if folder or path.startswith("/") else "x"
        if may_expand(path, GLOB_CHARS):
            raise GateError(f"cannot tell what gh does: the shell may expand {path!r}")
        name = os.path.expanduser(path) if path.startswith("~") else path
        if not os.path.isabs(name):
            if ctx.cwd is None:
                raise GateError(f"cannot tell which file gh api sends: {path!r} is relative")
            name = str(ctx.cwd / name)
        roots = file_roots()
        for candidate in (Path(os.path.abspath(name)), Path(os.path.realpath(name))):
            hidden = {p for p in candidate.parts[:-1] if p.startswith(".")} - BODY_HIDDEN_ALLOWED
            inside = any(candidate.is_relative_to(root) for root in roots)
            inside = inside and not candidate.is_relative_to(CLAUDE_TMP / CLAUDE_OWN)
            if hidden or candidate.name.startswith(".") or not inside:
                what = f"gh api with the file {path}"
                return [
                    Denied(
                        "push",
                        (),
                        what,
                        reason=(
                            f"{what}: gh api sends only files in Claude Code's temporary "
                            f"folder ({CLAUDE_TMP}) or {FILE_ROOTS_ENV}, never hidden files or "
                            "files elsewhere (secrets in ~, /etc, dotfiles)"
                        ),
                    )
                ]
    return []


def check_shell_expanded(
    options: Mapping[str, list[str]], positionals: Sequence[str], methods: Sequence[str]
) -> None:
    """Make sure the shell expands no word that decides what ``gh api`` does.

    A brace expansion in a positional (``{a,-fbranch=main}``), the method
    (``-X{PATCH,PATCH}``), an ``--input`` path or another option that isn't
    text may turn into more words, flags or another endpoint; so may a glob
    in the method (``-X PU?``). Field values are checked where they name a
    branch (``expansion_doubt``); headers, ``--jq`` and templates are text.

    Args:
        options: The command's options.
        positionals: The command's positional arguments.
        methods: The values of ``-X`` and ``--method``.

    Raises:
        GateError: If such a word may expand.
    """
    words = [*positionals, *options]
    words += [
        v
        for name, values in options.items()
        if name not in GH_API_TEXT_OPTIONS or name == "--input"
        for v in values
    ]
    expanding = [w for w in words if may_expand(w)] + [
        m for m in methods if may_expand(m, GLOB_CHARS)
    ]
    if expanding:
        raise GateError(f"cannot tell what gh does: the shell may expand {expanding[0]!r}")


def check_graphql_url(endpoint: str) -> None:
    """Make sure a GraphQL URL carries no query string.

    A query string may hold the GraphQL query itself (``graphql?query=...``),
    which the gate doesn't read.

    Args:
        endpoint: The endpoint as given.

    Raises:
        GateError: If the endpoint has a query string.
    """
    if "?" in endpoint.partition("#")[0]:
        raise GateError(f"cannot read the GraphQL query in the URL {endpoint!r}")


def input_sets(path: str, keys: frozenset[str], ctx: Context) -> bool:
    """Tell whether an ``--input`` body may set a key, e.g. a PR's ``base``.

    Args:
        path: The ``--input`` value (``-`` for stdin).
        keys: The keys.
        ctx: The command's context.

    Returns:
        False only for a JSON object without the keys, in a file that no
        earlier command of the line may write; True if the body has one or
        can't be read.
    """
    try:
        body = json.loads(read_body(path, ctx))
    except (GateError, ValueError):
        return True
    return not isinstance(body, dict) or not keys.isdisjoint(body) or bool(writers(path, ctx))


def read_body(path: str, ctx: Context) -> str:
    """Read a query or body file that gh or glab will send.

    Only a regular file is read: stdin (``-``, ``/dev/stdin``), devices and
    FIFOs either were already read by the hook or would block it.

    Args:
        path: The path, relative to the command's working directory.
        ctx: The command's context.

    Returns:
        The file's text.

    Raises:
        GateError: If the path is ``-``, isn't a regular file, is larger than
            ``MAX_QUERY_BYTES`` or can't be read as UTF-8 text.
    """
    if path == "-":
        raise GateError("cannot read a body from stdin")
    file = (ctx.cwd or Path.cwd()) / path
    try:
        if not file.is_file():
            raise GateError(f"cannot read {path!r}: it isn't a regular file")
        if file.stat().st_size > MAX_QUERY_BYTES:
            raise GateError(f"{path!r} is too large to check")
        return file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise GateError(f"cannot read {path!r}") from None


@dataclass(frozen=True)
class ApiBody:
    """What a ``gh api`` call sends besides its endpoint's path.

    Attributes:
        fields: The ``-f``/``--raw-field`` and ``-F``/``--field`` values
            (``key=value``), each with whether it is typed (``-F``: gh reads
            ``@file`` values from the file and fills in ``{branch}``).
        inputs: The ``--input`` files; with one, gh sends it as the body and
            the fields as query parameters.
        query: The ``key=value`` parameters of the endpoint's query string.
        endpoint: The endpoint as given, before the shell expands it.
    """

    fields: tuple[tuple[str, bool], ...] = ()
    inputs: tuple[str, ...] = ()
    query: tuple[tuple[str, str], ...] = ()
    endpoint: str = ""


class JsonPairs(list[tuple[str, Any]]):
    """A JSON object as its key-value pairs, duplicate keys included."""


# gh fills these in with the current branch, in the endpoint and in -F values
BRANCH_PLACEHOLDER = re.compile(r"\{branch\}|:branch\b")


def fill_branch(text: str, ctx: Context) -> tuple[str, str]:
    """Fill in gh's ``{branch}`` and ``:branch`` placeholders, as gh does.

    Args:
        text: An endpoint or a typed field value.
        ctx: The command's context.

    Returns:
        The text with the current branch filled in, and an empty string; or
        the text and why it can't be filled in (a detached HEAD).
    """
    if not BRANCH_PLACEHOLDER.search(text):
        return text, ""
    current = current_branch([], ctx)
    if current is None:
        return text, "{branch} on a detached HEAD"
    return BRANCH_PLACEHOLDER.sub(lambda _: current, text), ""


def gh_rest_actions(
    endpoint: str, method: str, sets_base: bool, ctx: Context, body: ApiBody
) -> list[Action]:
    """Turn one reading of a ``gh api`` REST endpoint into actions.

    Args:
        endpoint: The normalised endpoint.
        method: The HTTP method, upper case.
        sets_base: Whether the call's fields or body may set a PR's base.
        ctx: The command's context.
        body: The call's fields, ``--input`` files and query parameters, for
            the branch that a ref update or contents write targets.

    Returns:
        The gated actions: ref changes and merges.

    Raises:
        GateError: If a gated call's repository can't be determined.
    """
    m = re.match(r"^repos/([^/]+)/([^/]+)/(.+)$", endpoint, re.IGNORECASE)
    by_id = re.match(r"^repositories/\d+/(.+)$", endpoint, re.IGNORECASE)
    rest = m[3] if m else by_id[1] if by_id else None
    if rest is None:
        return []
    kinds = [k for p, ms, k in API_RULES if method in ms and p.match(rest)]
    pr = re.match(r"^pulls/\d+$", rest, re.IGNORECASE)
    base_change = method == "PATCH" and sets_base and pr is not None
    if not kinds and not base_change:
        return []
    kind = kinds[0] if kinds else "push"
    what = f"gh api {method} {endpoint}"
    if m is None:
        return [Action(kind, (), what)]
    owner, name = m[1], m[2]
    if any(p.startswith(("{", ":")) for p in (owner, name)):
        repos = gh_default_repos(ctx)
    else:
        repo = normalise_repo("github.com", f"{owner}/{name}")
        repos = (repo,) if repo else ()
    # PR merges (pulls/<n>/merge) are denied before, in gh_api
    if base_change:
        return [PullEdit(kind, repos, what)]
    write = api_branch_write(ApiBranchWrite(kind, (), what), rest, method, body, ctx)
    if write is None or not repos:
        return [Action(kind, repos, what)]
    return [
        dataclasses.replace(write, repos=(repo,), remote_head=clone_head(repo, ctx))
        for repo in repos
    ]


@dataclass(frozen=True)
class BranchRoute:
    """A ``gh api`` route that writes a branch, below ``repos/<owner>/<repo>/``.

    Attributes:
        pattern: The route; its first group, if any, is the branch or ref in
            the endpoint.
        key: The body key that names a branch, if any.
        key_methods: The methods that send ``key``; other methods ask (a
            ``PATCH`` of ``git/refs`` without a ref in the endpoint).
        refs: Whether the route reads refs (``refs/heads/<b>``, ``heads/<b>``;
            tags and other refs are no branches) rather than branch names.
        default: Whether a call without ``key`` writes the default branch;
            otherwise it asks.
    """

    pattern: re.Pattern[str]
    key: str | None = None
    key_methods: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})
    refs: bool = False
    default: bool = False


# The routes the protected-branch check covers, first match counts
BRANCH_ROUTES = (
    BranchRoute(re.compile(r"^git/refs/(.+)$", re.IGNORECASE), refs=True),
    BranchRoute(re.compile(r"^git/refs$", re.IGNORECASE), "ref", frozenset({"POST"}), refs=True),
    BranchRoute(re.compile(r"^branches/(.+)/rename$", re.IGNORECASE), "new_name"),
    BranchRoute(re.compile(r"^contents/", re.IGNORECASE), "branch", default=True),
    BranchRoute(re.compile(r"^merges$", re.IGNORECASE), "base"),
    BranchRoute(re.compile(r"^merge-upstream$", re.IGNORECASE), "branch"),
)


def api_branch_write(
    write: ApiBranchWrite, rest: str, method: str, body: ApiBody, ctx: Context
) -> ApiBranchWrite | None:
    """Find the branches that a ``gh api`` call writes.

    The routes are ``BRANCH_ROUTES``. ``ref`` and ``branch`` parameters in
    the endpoint's query string count too, in case GitHub reads them, but
    never stand in for a missing body key.

    Args:
        write: The call, without branches.
        rest: The endpoint below ``repos/<owner>/<repo>/``.
        method: The HTTP method, upper case.
        body: The call's fields, ``--input`` files and query parameters.
        ctx: The command's context.

    Returns:
        None for other routes, else the call with its branches, or with
        why the gate can't tell them.
    """
    matched = ((r, r.pattern.match(rest)) for r in BRANCH_ROUTES)
    route, m = next(((r, m) for r, m in matched if m), (None, None))
    if route is None or m is None:
        return None
    check_env(ctx, write.what)
    path = m[1] if route.pattern.groups else None
    hint = (
        "git/refs/heads/<branch> in the endpoint, or -f ref=refs/heads/<branch> for a POST"
        if route.refs
        else f"-f {route.key}=<branch>"
    )
    write = dataclasses.replace(write, hint=hint)
    if route.key and method not in route.key_methods:
        return dataclasses.replace(write, branches=None, unclear=f"no {route.key} in the endpoint")
    branches, default, unclear = read_branches(route, path, body, ctx)
    if branches is None:
        return dataclasses.replace(write, branches=None, unclear=unclear)
    doubt = late_doubt(route.key, path, body, ctx) or expansion_doubt(route.key, body, ctx)
    return dataclasses.replace(write, branches=branches, default=default, doubt=doubt)


def read_branches(
    route: BranchRoute, path: str | None, body: ApiBody, ctx: Context
) -> tuple[tuple[str, ...] | None, bool, str]:
    """Read the branches of a call to a branch-writing route.

    Args:
        route: The route.
        path: The branch or ref in the endpoint, if the route has one.
        body: The call's fields, ``--input`` files and query parameters.
        ctx: The command's context.

    Returns:
        The branches (None if the gate can't tell them), whether the call
        writes the default branch, and why the gate can't tell the branches
        (or an empty string).
    """
    names = ref_to_branch if route.refs else branch_candidates
    found, unclear = query_branches(body, ctx)
    if path is not None and not unclear:
        path, unclear = fill_branch(path, ctx)
    if unclear:
        return None, False, unclear
    if path is not None:
        # A branches/<b>/rename path may encode slashes (release%2F1)
        found = (names(path) if route.refs else [path, urllib.parse.unquote(path)]) + found
    missing = False
    if route.key is not None:
        values, missing, unclear = body_values(route.key, body, ctx)
        if not unclear and not values and not route.default:
            unclear = f"no {route.key} field"
        if unclear:
            return None, False, unclear
        found = [b for v in values for b in names(v)] + found
    # Only a route with a default (contents) writes it when the body lacks the key
    return tuple(dict.fromkeys(found)), missing and route.default, ""


def expansion_doubt(key: str | None, body: ApiBody, ctx: Context) -> str:
    """Tell whether the shell may expand a word that names the branch.

    The gate reads the words as written; the shell expands brace
    expansions (``-fbranch={feat,main}``, also into more fields) and globs
    that match file names (``-f branch=ma?n``) first. Quoting would stop it,
    but the gate can't tell quoted from unquoted words.

    Args:
        key: The body key that names a branch, if the route has one.
        body: The call's fields and its endpoint as given.
        ctx: The command's context.

    Returns:
        Why the branches may differ, or an empty string.
    """
    for item, _ in body.fields:
        name, _, value = item.partition("=")
        if may_expand(item) or may_expand(name, GLOB_CHARS):
            return f"the shell may expand {item!r}"
        if name == key and may_expand(value, GLOB_CHARS):
            return f"the shell may expand {item!r}"
    endpoint = body.endpoint
    if may_expand(endpoint, ENDPOINT_GLOB_CHARS):
        return f"the shell may expand {endpoint!r}"
    # A ? usually starts the query string; it expands only if a file matches
    if "?" in endpoint and (
        ctx.cwd is None or ctx.shell.compound or glob.glob(endpoint, root_dir=ctx.cwd)
    ):
        return f"the shell may expand {endpoint!r}"
    return ""


def late_doubt(key: str | None, path: str | None, body: ApiBody, ctx: Context) -> str:
    """Tell whether an earlier command may change what names the branch.

    The gate reads ``--input`` files, ``-F key=@file`` files and the current
    branch (``{branch}``, ``:branch``) when the hook runs, but the commands
    before gh in the same line run first and may change them.

    Args:
        key: The body key that names a branch, if the route has one.
        path: The branch or ref in the endpoint, if the route has one.
        body: The call's fields, ``--input`` files and endpoint as given.
        ctx: The command's context.

    Returns:
        Why the branches may differ, or an empty string.
    """
    if not ctx.shell.compound:
        return ""
    changed = "an earlier command in the same line may change {}".format
    if key is not None and body.inputs:
        return changed("the --input file")
    query = body.endpoint.partition("?")[2]
    texts = [path or "", query]
    for item, typed in body.fields:
        name, _, value = item.partition("=")
        if typed and name == key and value.startswith("@"):
            return changed(repr(value[1:]))
        if typed and name == key:
            texts.append(value)
    if branch_doubt(ctx.shell) and any(BRANCH_PLACEHOLDER.search(t) for t in texts):
        return changed("the current branch")
    return ""


def query_branches(body: ApiBody, ctx: Context) -> tuple[list[str], str]:
    """Read the branches named by ``ref`` and ``branch`` query parameters.

    Args:
        body: The call's fields, ``--input`` files and query parameters.
        ctx: The command's context.

    Returns:
        The branches and an empty string, or none and why the gate can't
        tell them (``{branch}`` on a detached HEAD).
    """
    found: list[str] = []
    for key, value in body.query:
        if key not in ("ref", "branch"):
            continue
        value, unclear = fill_branch(value, ctx)
        if unclear:
            return [], unclear
        found += branch_candidates(value)
    return found, ""


def heads_branch(value: str) -> str | None:
    """Strip ``refs/heads/`` or ``heads/`` (``heads`` in any case) off a ref.

    Args:
        value: A ref or branch name.

    Returns:
        The branch ``<b>`` of ``refs/heads/<b>`` or ``heads/<b>``, else None.
    """
    rest = value.removeprefix("refs/")
    return rest[len("heads/") :] if rest.lower().startswith("heads/") else None


def branch_candidates(value: str) -> list[str]:
    """List the branches a ``branch`` value may name.

    Args:
        value: The value, a branch name or a full ref.

    Returns:
        The value itself and, for ``refs/heads/<b>`` or ``heads/<b>``, the
        branch ``<b>``.
    """
    branch = heads_branch(value)
    return [value] if branch is None else [value, branch]


def ref_to_branch(ref: str) -> list[str]:
    """Get the branch a ref names, as the git/refs API reads it.

    Args:
        ref: A ref, e.g. ``refs/heads/main`` (a ``ref`` field) or
            ``heads/main`` (the endpoint after ``git/refs/``).

    Returns:
        The branch for ``heads/...``; none for tags and other ``refs/...``
        namespaces; else the ref itself, which GitHub rejects, but which the
        gate checks as a branch to be on the safe side.
    """
    branch = heads_branch(ref)
    if branch is not None:
        return [branch]
    if ref.startswith("refs/") or ref.lower().startswith("tags/"):
        return []
    return [ref]


def body_values(key: str, body: ApiBody, ctx: Context) -> tuple[list[str], bool, str]:
    """Collect the values a ``gh api`` call sends for a top-level body key.

    Fields count, and so does every ``--input`` file (with one, gh sends the
    fields as query parameters, which the gate checks too).

    Args:
        key: The key, e.g. ``branch``.
        body: The call's fields and ``--input`` files.
        ctx: The command's context.

    Returns:
        The values; whether the body that gh sends lacks the key (the fields
        without ``--input``, else an ``--input`` file); and why the values
        can't be told (a field name or value that isn't expanded, an
        ``--input`` file that can't be read or isn't a JSON object, a value
        that isn't a string), or an empty string.
    """
    values: list[str] = []
    for item, typed in body.fields:
        name, _, value = item.partition("=")
        if "$" in name or "`" in name:
            return [], False, f"field {item!r} isn't expanded"
        if name != key:
            continue
        value, unclear = field_value(value, typed, ctx)
        if unclear:
            return [], False, unclear
        values.append(value)
    missing = not values and not body.inputs
    for path in body.inputs:
        try:
            data = json.loads(read_body(path, ctx), object_pairs_hook=JsonPairs)
        except GateError as error:
            return [], False, str(error)
        except ValueError:
            return [], False, f"{path!r} isn't JSON"
        if not isinstance(data, JsonPairs):
            return [], False, f"{path!r} isn't a JSON object"
        found = [v for k, v in data if k == key]
        if not all(isinstance(v, str) and v for v in found):
            return [], False, f"{key} in {path!r} isn't a branch name"
        missing = missing or not found
        values += found
    return values, missing, ""


def field_value(value: str, typed: bool, ctx: Context) -> tuple[str, str]:
    """Read a field's value as gh sends it.

    Args:
        value: The value after ``key=``.
        typed: Whether the field is typed (``-F``/``--field``): gh reads
            ``@file`` from the file, fills in ``{branch}`` and ``:branch``
            and sends ``true``, ``false``, ``null`` and integers as JSON
            values.
        ctx: The command's context.

    Returns:
        The value and an empty string, or an empty value and why the gate
        can't tell it (not expanded, an unreadable file, a JSON value that
        isn't a string, ``{branch}`` on a detached HEAD).
    """
    # An empty value is what the tokenizer leaves of `...`
    if not value or "$" in value or "`" in value:
        return "", f"{value!r} isn't expanded"
    if not typed:
        return value, ""
    if value.startswith("@"):
        try:
            return read_body(value[1:], ctx).strip(), ""
        except GateError as error:
            return "", str(error)
    if value in ("true", "false", "null") or re.fullmatch(r"-?\d+", value):
        return "", f"{value} isn't a branch name"
    value, unclear = fill_branch(value, ctx)
    return ("", unclear) if unclear else (value, "")


def clone_head(repo: str, ctx: Context) -> str | None:
    """Get a repository's default branch as the local clone records it.

    Args:
        repo: The repository.
        ctx: The command's context.

    Returns:
        The branch from ``refs/remotes/<remote>/HEAD`` of the first remote
        whose URL names the repository, or None.
    """
    for remote in (run_git(["remote"], ctx) or "").split():
        url = run_git(["remote", "get-url", remote], ctx)
        if url and repo_from_url(url) == repo:
            head = remote_head(remote, [], ctx)
            if head:
                return head
    return None


def graphql_actions(fields: Sequence[str], ctx: Context) -> list[Action]:
    """Check a GraphQL call's mutations.

    Mutations in ``ALLOWED_MUTATIONS`` pass; the ref changes of
    ``GRAPHQL_MUTATIONS`` ask, since their repository is given by node IDs,
    which the gate can't resolve without calling GitHub; every other
    mutation (merges and deletes included) is denied.

    Args:
        fields: The ``-f``/``-F`` values (``key=value``).
        ctx: The command's context.

    Returns:
        A ``Denied`` action for denied mutations, or nothing.

    Raises:
        GateError: If the call holds a ref change and nothing denied, or its
            query can't be read.
    """
    denied: list[str] = []
    asks: list[str] = []
    doubts: list[str] = []
    for text in graphql_queries(fields, ctx):
        names, doubt = graphql_mutations(text)
        doubts += filter(None, [doubt])
        # In a script for another shell, one reading puts known values in for
        # $name even in single quotes (see ``scan_script``), where gh sends
        # $name as it is; a value that closes a string may hide a field from
        # the parser, there and in double quotes. A merging or ref-changing
        # name the parser didn't find, anywhere in a text that runs
        # mutations, asks
        hidden = [
            m
            for m in GRAPHQL_MUTATIONS
            if names and m not in names and re.search(rf"\b{m}\b", with_json_decoded(text))
        ]
        doubts += [f"cannot tell whether the GraphQL query runs {m}" for m in hidden]
        for name in names:
            if name in ALLOWED_MUTATIONS:
                continue
            if GRAPHQL_MUTATIONS.get(name) == "push" and name != "deleteRef":
                asks.append(name)
            else:
                denied.append(name)
    if denied:
        what = f"the GraphQL mutation {', '.join(dict.fromkeys(denied))}"
        return [
            Denied(
                "push",
                (),
                what,
                reason=(
                    f"{what}: agents never run it through gh api (allowed: review threads, "
                    "reviews, comments, reactions, issue and PR edits, labels, assignees, "
                    "issue links and project items; merge with gh pr merge)"
                ),
            )
        ]
    if doubts:
        raise GateError(doubts[0])
    # A change of a PR's base changes the files a later merge lands. The base
    # may come in the query, in a variable's field (-f i[baseRefName]=main) or
    # in a whole input variable the gate doesn't read (input: $i)
    texts = list(map(with_json_decoded, graphql_queries(fields, ctx)))
    keys = [f.partition("=")[0] for f in fields if not f.startswith("query=")]
    if any(re.search(r"\bupdatePullRequest\b", t) for t in texts) and (
        any(("name", "baseRefName") in graphql_tokens(t) for t in texts)
        or any(re.search(r"\bbaseRefName\b", k) for k in keys)
        or any(
            re.search(r"\bupdatePullRequest\s*\([\s,]*input[\s,]*:[\s,]*\\?\$", t) for t in texts
        )
    ):
        raise GateError("the GraphQL mutation updatePullRequest changes a PR's base by node ID")
    if asks:
        raise GateError(f"the GraphQL mutation {asks[0]} targets a repository by node ID")
    return []


def with_json_decoded(text: str) -> str:
    r"""Add the decoded form of a JSON body to a GraphQL query text.

    A JSON body may spell a query with escapes (``\u006dutation``), which
    hide names from a plain text search.

    Args:
        text: The query text, or a JSON body that holds the query.

    Returns:
        The text, followed by its decoded JSON if it is JSON, and by the text
        with its ``\uXXXX`` escapes decoded (for bodies that aren't strict
        JSON, e.g. with comments).
    """
    decoded = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), text)
    with contextlib.suppress(ValueError):
        text += json.dumps(json.loads(text), ensure_ascii=False)
    return text + decoded


def graphql_queries(fields: Sequence[str], ctx: Context) -> list[str]:
    """Read the GraphQL queries of a gh or glab API call.

    Args:
        fields: The field values (``key=value``); ``query=@file`` is read
            from the file.
        ctx: The command's context.

    Returns:
        The query texts.

    Raises:
        GateError: If a field's name isn't expanded (it may be ``query``), a
            query comes from stdin, its file can't be read or is larger than
            ``MAX_QUERY_BYTES``, or it holds a command substitution or is a
            variable the gate can't expand (GraphQL variables such as ``$id``
            are fine).
    """
    texts: list[str] = []
    for value in fields:
        key, _, text = value.partition("=")
        if not key.strip() or "$" in key or "`" in key:
            raise GateError(f"cannot read the GraphQL query: field {value!r} isn't expanded")
        if key != "query":
            continue
        if text == "@-":
            raise GateError("cannot read a GraphQL query from stdin")
        # A value cut at a substitution (query=`...`, query=$(...)) ends in $
        if (
            not text.strip()
            or cut_at_substitution([text])
            or CUT in text
            or "$(" in text
            or "`" in text
            or re.fullmatch(r"\s*\$\{?\w+\}?\s*", text)
        ):
            raise GateError("cannot read the GraphQL query: it isn't expanded")
        if text.startswith("@"):
            try:
                text = read_body(text[1:], ctx)
            except GateError as error:
                raise GateError(f"cannot read the GraphQL query: {error}") from None
        texts.append(text)
    return texts


def split_cobra(
    args: Sequence[str], value_options: Iterable[str]
) -> tuple[dict[str, list[str]], list[str]]:
    """Split gh or glab arguments into options and positionals, as cobra reads them.

    A cluster of short flags (``-fy``) counts as each flag; a short option
    that takes a value takes the rest of the cluster (``-yRgroup/repo``,
    ``-R=group/repo``) or the next argument.

    Args:
        args: The arguments.
        value_options: Options that take a value.

    Returns:
        The values of each option (an empty string for flags) and the
        positional arguments.
    """
    value_options = frozenset(value_options)
    options: dict[str, list[str]] = {}
    positionals: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            positionals.extend(args[i + 1 :])
            break
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            if not eq and name in value_options:
                value = args[i + 1] if i + 1 < len(args) else ""
                i += 1
            options.setdefault(name, []).append(value)
        elif arg.startswith("-") and arg != "-":
            for j, char in enumerate(arg[1:], start=1):
                name = "-" + char
                if name in value_options:
                    # -Rvalue and, as pflag reads it, -R=value
                    value = arg[j + 1 :].removeprefix("=")
                    if not value:
                        value = args[i + 1] if i + 1 < len(args) else ""
                        i += 1
                    options.setdefault(name, []).append(value)
                    break
                options.setdefault(name, []).append("")
        else:
            positionals.append(arg)
        i += 1
    return options, positionals


def flag_value(values: Sequence[str]) -> bool | None:
    """Read a boolean flag as cobra does: the last value counts.

    Args:
        values: The flag's values (an empty string for the bare flag).

    Returns:
        None if the flag isn't given, False for a false value (``false``,
        ``0``, ``f``), True otherwise, also for a value cobra would reject.
    """
    if not values:
        return None
    return values[-1].lower() not in ("false", "0", "f")


def gitlab_hosts(ctx: Context, default: bool = True) -> tuple[str, ...]:
    """Find the GitLab hosts that glab may use for a project path without a host.

    Args:
        ctx: The command's context.
        default: Whether glab's default host may apply: for ``--repo``, glab
            takes the host from its configuration (which the gate doesn't
            read) or ``gitlab.com``; ``glab api`` takes the working
            directory's host instead.

    Returns:
        The host from ``GITLAB_HOST`` (or ``GITLAB_URI``, ``GITLAB_URL``,
        ``GL_HOST``) as glab sees it; else the hosts of the working
        directory's remotes outside github.com, and ``gitlab.com`` where the
        default applies or no remote names a host.

    Raises:
        GateError: If a host variable holds a value the gate can't expand.
    """
    shell = ctx.shell
    for name in GITLAB_HOST_ENVS:
        if name in ctx.env:
            value = ctx.env[name]
        elif name in shell.variables and (
            name in shell.exported or name in os.environ or "$" in shell.variables[name]
        ):
            # An unknown value may also be a prefix the tokenizer split off
            # (GITLAB_HOST=$(pick) glab ...)
            value = shell.variables[name]
        else:
            # A plain assignment without export isn't in glab's environment
            value = os.environ.get(name, "")
        if "$" in value or "`" in value:
            raise GateError(f"cannot tell the GitLab host: {name} isn't expanded")
        host = host_of(value)
        if host:
            return (host,)
    hosts = [r.split("/", 1)[0] for r in working_dir_repos(ctx) if r.count("/") >= 2]
    # An SSH alias of github.com is no GitLab host
    hosts = [h for h in hosts if ssh_hostname(h) not in GITHUB_SSH_HOSTS]
    if default or not hosts:
        hosts.append(DEFAULT_GITLAB_HOST)
    return tuple(dict.fromkeys(hosts))


def working_dir_repos(ctx: Context) -> list[str]:
    """List the repositories of the working directory's remotes.

    Args:
        ctx: The command's context.

    Returns:
        The normalised repositories of all remotes, in git's order; remotes
        with local paths or unreadable URLs are left out.
    """
    repos: list[str] = []
    for name in (run_git(["remote"], ctx) or "").split():
        repo = repo_from_url(run_git(["remote", "get-url", name], ctx) or "")
        if repo:
            repos.append(repo)
    return repos


def glab_repo(value: str, ctx: Context) -> tuple[str, ...]:
    """Get the repositories a glab ``--repo`` value may name.

    Args:
        value: ``OWNER/REPO``, ``GROUP/NAMESPACE/REPO``, a URL (also of a
            merge request) or a git URL.
        ctx: The command's context.

    Returns:
        The normalised candidates. A path without a host gets each host of
        ``gitlab_hosts``; a path whose first part looks like a host (has a
        dot) is also read as ``host/path``.

    Raises:
        GateError: If the value names no repository.
    """
    candidates: list[str | None] = []
    if re.match(r"^[^/]*:", value):
        # A URL or a git URL, possibly of a merge request
        candidates.append(repo_from_url(value.split("/-/", 1)[0]))
    else:
        candidates += [normalise_repo(host, value) for host in gitlab_hosts(ctx)]
        first, _, rest = value.strip("/").partition("/")
        if "." in first:
            candidates.append(normalise_repo(first, rest))
    repos = tuple(dict.fromkeys(r for r in candidates if r))
    if not repos:
        raise GateError(f"cannot read the repository {value!r}")
    return repos


def glab_default_repos(ctx: Context) -> tuple[str, ...]:
    """Find the repositories that glab may pick from the working directory.

    Every remote counts, so that the strictest profile applies.

    Args:
        ctx: The command's context.

    Returns:
        The candidate repositories.

    Raises:
        GateError: If there are none.
    """
    repos = working_dir_repos(ctx)
    if not repos:
        raise GateError("cannot tell which repository glab targets")
    return tuple(dict.fromkeys(repos))


def glab_target(options: Mapping[str, list[str]], selector: str, ctx: Context) -> tuple[str, ...]:
    """Find the project a glab ``mr`` command acts on.

    Args:
        options: The command's options.
        selector: The first positional argument (an MR number, branch or URL),
            or an empty string.
        ctx: The command's context.

    Returns:
        The repositories of ``--repo`` and of a merge request URL (both
        count), else those of the working directory.

    Raises:
        GateError: If the project can't be determined.
    """
    values = option_values(options, *GLAB_REPO_FLAGS)
    repos = glab_repo(values[-1], ctx) if values else ()
    if re.match(r"^https?://", selector):
        repos = (*repos, *glab_repo(selector, ctx))
    return tuple(dict.fromkeys(repos)) or glab_default_repos(ctx)


def check_expanded(
    options: Mapping[str, list[str]],
    positionals: Sequence[str],
    text_options: frozenset[str] = GLAB_TEXT_OPTIONS,
    tool: str = "glab",
) -> None:
    """Make sure no word that decides what gh or glab does is left unexpanded.

    An unexpanded word (an unknown variable, a command substitution) may turn
    into a flag such as ``--push``, a method, an endpoint or a project.
    Values of text options (titles, descriptions, fields) can't.

    Args:
        options: The command's options.
        positionals: The command's positional arguments.
        text_options: The options whose values only carry text.
        tool: The command's name, for the message.

    Raises:
        GateError: If such a word holds ``$`` or a backquote.
    """
    words = [*positionals, *options]
    words += [v for name, values in options.items() if name not in text_options for v in values]
    for word in words:
        if "$" in word or "`" in word:
            raise GateError(f"cannot tell what {tool} does: {word!r} isn't expanded")


def glab_actions(words: Sequence[str], ctx: Context) -> list[Action]:
    """Find gated actions in a glab command.

    Args:
        words: The words from ``glab`` on.
        ctx: The command's context.

    Returns:
        The gated actions.

    Raises:
        GateError: If a gated action's target can't be determined.
    """
    head, rest = command_head(words)
    if asks_help(rest):
        return []
    if head in (["mr", "merge"], ["mr", "accept"]):
        options, positionals = split_cobra(rest, GLAB_MR_MERGE_VALUE_OPTIONS)
        check_expanded(options, positionals)
        selector = positionals[0] if positionals else ""
        repos = glab_target(options, selector, ctx)
        number = re.fullmatch(r"!?(\d+)|https?://.*/-/merge_requests/(\d+)/?(?:[?#].*)?", selector)
        pr = (number[1] or number[2]) if number else None
        # glab merges once the pipeline passes unless --auto-merge=false
        auto = flag_value(options.get("--auto-merge", [])) is not False
        return [PullMerge("merge", repos, "glab mr merge", pr=pr, auto=auto, gitlab=True)]
    if head in (["mr", "create"], ["mr", "new"]):
        return glab_mr_create(rest, ctx)
    key = tuple(head)
    if key in GLAB_PUSH_COMMANDS:
        options, positionals = split_cobra(rest, GLAB_PUSH_COMMANDS[key])
        check_expanded(options, positionals)
        # An MR URL names the project; a release's tag or an MR number doesn't
        selector = positionals[0] if positionals and key[0] == "mr" else ""
        return [Action("push", glab_target(options, selector, ctx), f"glab {' '.join(key)}")]
    if head[:1] == ["api"]:
        return api_actions(glab_api, head[1:] + rest, ctx, GLAB_API_VALUE_OPTIONS)
    return []


def glab_mr_create(args: Sequence[str], ctx: Context) -> list[Action]:
    """Turn ``glab mr create`` arguments into actions.

    The command pushes the source branch with ``--push``, or with ``--fill``
    unless ``--push=false`` is given; ``--create-source-branch`` creates it
    through the API; ``--auto-merge`` merges the MR once its checks pass.

    Args:
        args: Arguments after ``create``.
        ctx: The command's context.

    Returns:
        A push to the head project (``--head``, else ``--repo`` and the
        working directory's remotes) and a merge of the target project, as
        far as the options call for them.

    Raises:
        GateError: If a gated action's project can't be determined.
    """
    options, positionals = split_cobra(args, GLAB_MR_CREATE_VALUE_OPTIONS)
    check_expanded(options, positionals)
    push = flag_value(options.get("--push", []))
    fill = flag_value(option_values(options, "-f", "--fill"))
    branch = flag_value(options.get("--create-source-branch", []))
    pushes = bool(push or (fill and push is None))
    actions: list[Action] = []
    if pushes or branch:
        heads = option_values(options, "-H", "--head")
        repos = option_values(options, *GLAB_REPO_FLAGS)
        if heads:
            targets = glab_repo(heads[-1], ctx)
        else:
            targets = glab_repo(repos[-1], ctx) if repos else ()
            try:
                targets = (*targets, *glab_default_repos(ctx))
            except GateError:
                if not targets:
                    raise
        what = "glab mr create --push" if pushes else "glab mr create --create-source-branch"
        actions.append(Action("push", tuple(dict.fromkeys(targets)), what))
    if flag_value(options.get("--auto-merge", [])):
        merged = glab_target(options, "", ctx)
        actions.append(
            PullMerge("merge", merged, "glab mr create --auto-merge", auto=True, gitlab=True)
        )
    return actions


def glab_api(options: dict[str, list[str]], endpoint: str, ctx: Context) -> list[Action]:
    """Turn a ``glab api`` call into actions.

    Args:
        options: The call's options (see ``split_cobra``).
        endpoint: The endpoint as given.
        ctx: The command's context.

    Returns:
        The gated actions: ref changes and merges below ``projects/<id>/``.

    Raises:
        GateError: If a gated call's project can't be determined, or the call
            is a GraphQL mutation (whose target the gate can't tell).
    """
    denied = method_override_denials("glab", options, endpoint)
    if denied:
        return denied
    if not cut_at_substitution(call_words(options, endpoint)) and api_methods(
        options, GLAB_API_BODY_OPTIONS
    ) == frozenset({"GET"}):
        # A read: no gated route takes GET
        return []
    check_api_expanded(options, [endpoint], GLAB_TEXT_OPTIONS, "glab", GITLAB_API_RULES)
    fields = option_values(options, "-f", "--raw-field", "-F", "--field")
    methods = option_values(options, "-X", "--method")
    # Reads returned above: without -X, fields, --form or --input make it a POST
    # Of several methods, each counts
    verbs = {m.upper() for m in methods} or {"POST"}
    given = endpoint
    hostnames = options.get("--hostname", [])
    url = re.match(r"^https?://([^/]+)/(.*)$", endpoint, re.IGNORECASE)
    if url:
        hostnames = [url[1]]
        endpoint = url[2]
    # Normalise as the server does: no query or fragment, no empty path parts,
    # no format suffix; also below a relative URL root (https://host/gitlab/api/v4/...)
    endpoint = re.sub(r"/+", "/", re.split(r"[?#]", endpoint, maxsplit=1)[0]).strip("/")
    endpoint = re.sub(r"^(?:[^/]+/)*?api/v4/", "", endpoint).strip("/").removesuffix(".json")
    if re.search(r"(?:^|/)graphql$", endpoint):
        # Broader than for gh: any GitLab mutation asks, since mutations name
        # their project by ID or path and GitLab has many that change refs or
        # merge. --input files are read as plain text, so a JSON body counts
        check_graphql_url(given)
        inputs = [f"query=@{i}" for i in options.get("--input", [])]
        for text in map(with_json_decoded, graphql_queries(fields + inputs, ctx)):
            if re.search(r"\bmutation\b", text):
                raise GateError("a GitLab GraphQL mutation names its target by ID or path")
        # The REST rules below still apply, e.g. to a file named graphql
    m = re.match(r"^projects/([^/]+)/(.+)$", endpoint)
    if m is None:
        return []
    kinds = [k for p, ms, k in GITLAB_API_RULES if verbs & ms and p.match(m[2])]
    if not kinds:
        return []
    what = f"glab api {'/'.join(sorted(verbs))} {endpoint}"
    project = urllib.parse.unquote(m[1])
    repos: tuple[str, ...] = ()
    if ":" in project:
        if not set(re.findall(r":(\w+)", project)) <= GLAB_PLACEHOLDERS:
            raise GateError(f"cannot tell which repository {what} targets (custom placeholder)")
        repos = glab_default_repos(ctx)
    elif not project.isdigit():
        hosts = [h for h in map(host_of, hostnames[-1:]) if h]
        hosts = hosts or list(gitlab_hosts(ctx, default=False))
        repos = tuple(dict.fromkeys(r for h in hosts if (r := normalise_repo(h, project))))
    if kinds[0] == "merge":
        mr = re.search(r"merge_requests/(\d+)", m[2])
        return [PullMerge("merge", repos, what, pr=mr[1] if mr else None, gitlab=True)]
    return [Action("push", repos, what)]


@dataclass(frozen=True)
class Heredoc:
    """A here-document taken out of a command line.

    Attributes:
        body: The lines between the operator's line and the delimiter.
        expands: Whether the delimiter is unquoted, so that command
            substitutions in the body run.
        line: The whole line of the operator (all commands on it, with its
            line break): the commands that may read the body.
    """

    body: str
    expands: bool
    line: str


@dataclass
class _Pending:
    """A here-document operator whose body starts on the next line.

    Attributes:
        delimiter: The delimiter word.
        strip_tabs: Whether the operator is ``<<-``.
        expands: Whether the delimiter is unquoted.
    """

    delimiter: str
    strip_tabs: bool
    expands: bool


def split_heredocs(command: str) -> tuple[str, str, list[Heredoc]]:
    """Take here-document bodies out of a command line.

    Bodies are data for the command that reads them (a PR body, a Python
    script), not shell code, so their words must neither make the command
    unparsable nor count as commands. The text of single-quoted strings
    (also ``$'...'``) and of comments is blanked in a second copy of the
    command, so that backquotes or ``$(...)`` inside them aren't taken for
    substitutions. In the first copy, each comment gets a ``COMMENT`` word
    before it, so that ``command_list`` can tell it from a quoted word that
    starts with ``#``.

    A comment starts with a ``#`` at the start of a word, outside quotes,
    ``${...}`` and backquotes, and runs to the end of the line; after a
    ``)``, that depends on its ``(`` (see ``Parens``). A ``$(...)`` or
    backquoted substitution in double quotes has quotes of its own (see
    ``Nesting``).

    One of the scanners that track quotes and comments, with
    ``join_continuations`` and ``decode_quotes``: a change to how one reads
    quotes, comments or parentheses belongs in the others too.

    A ``<<`` in a comment or in arithmetic (``$((1<<2))``, ``((x<<1))``), or
    whose delimiter isn't a plain word, is not a here-document. If a
    delimiter word goes on past what the gate reads (``<<E"OF"``) or a
    delimiter line is missing, nothing is taken out; nor if the gate can't
    tell whether a ``#`` starts a comment (``tokenize`` then fails on it).

    Args:
        command: The command line.

    Returns:
        The command without bodies, the same with single-quoted text and
        comments blanked, and the here-documents.
    """
    out: list[str] = []
    masked: list[str] = []
    docs: list[Heredoc] = []
    pending: list[_Pending] = []
    quote = ""  # "'" in single quotes, "$'" in ANSI-C quotes, '"' in double quotes
    braces = 0  # open ${...} outside quotes
    backquoted = False  # in `...` outside quotes
    parens = Parens()
    nest = Nesting()
    line = 0
    i, n = 0, len(command)

    def keep(text: str, mask: str | None = None) -> None:
        out.append(text)
        masked.append(text if mask is None else mask)

    while i < n:
        c = command[i]
        if quote in ("'", "$'"):
            if quote == "$'" and c == "\\" and i + 1 < n:
                keep(command[i : i + 2], "  ")
                i += 2
                continue
            quote = "" if c == "'" else quote
            keep(c, c if c == "'" else " ")
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            # An escaped backquote or $ starts no substitution: masked
            escaped = command[i : i + 2]
            keep(escaped, "  " if escaped[1] in SUBSTITUTION_CHARS else None)
            i += 2
            continue
        if quote and nest.enters(command, i, parens):
            quote, backquoted = "", c == "`"
            keep(c)
            i += 1
            continue
        if c == '"':
            quote = "" if quote else '"'
            keep(c)
            i += 1
            continue
        if quote:
            keep(c)
            i += 1
            continue
        if command.startswith("$'", i):
            quote = "$'"
            keep("$'")
            i += 2
            continue
        if c == "'":
            quote = "'"
            keep(c)
            i += 1
            continue
        if command.startswith("${", i):
            braces += 1
            keep("${")
            i += 2
            continue
        if c == "}" and braces:
            braces -= 1
        if c == "`":
            backquoted = not backquoted
            if nest.leaves_backquotes(backquoted):
                quote = '"'
                keep(c)
                i += 1
                continue
        # Not a comment: a # in ${...} (${x:- #}) or in backquotes (where a
        # comment would end at the closing backquote)
        try:
            comment = c == "#" and not braces and not backquoted and parens.comment_at(out)
        except ValueError:
            return command, command, []
        if comment:
            stop = command.find("\n", i)
            stop = n if stop < 0 else stop
            # Quotes, backquotes and backslashes in a comment are text: they
            # go, so that they can't open a quote or join the next line
            piece = f" {COMMENT} {command[i:stop].translate(COMMENT_QUOTES)}"
            keep(piece, " " * len(piece))
            i = stop
            continue
        if command.startswith("((", i):
            stop = _arithmetic_end(command, i)
            parens.opening(out)
            parens.closing(out)
            keep(command[i:stop])
            i = stop
            continue
        heredoc = None
        if command.startswith("<<", i) and not command.startswith("<<<", i):
            heredoc = HEREDOC.match(command, i)
        delimiter = next((g for g in heredoc.groups()[1:] if g), "") if heredoc else ""
        if heredoc and HEREDOC_DELIMITER.fullmatch(delimiter):
            if heredoc.end() < n and command[heredoc.end()] not in HEREDOC_DELIMITER_END:
                return command, command, []
            expands = heredoc[4] is not None and "\\" not in heredoc[0]
            pending.append(_Pending(delimiter, heredoc[1] == "-", expands))
            keep(heredoc[0])
            i = heredoc.end()
            continue
        if c == "(" and not braces:
            parens.opening(out)
        elif c == ")" and not braces:
            parens.closing(out)
            quote = nest.leaves(parens)
        keep(c)
        i += 1
        if c == "\n":
            if pending:
                text = "".join(out[line:])
                for doc in pending:
                    body, i = _heredoc_body(command, i, doc)
                    if body is None:
                        # No delimiter line: leave the command as it is
                        return command, command, []
                    docs.append(Heredoc(body, doc.expands, text))
                pending = []
            line = len(out)
    return "".join(out), "".join(masked), docs


def _arithmetic_end(command: str, start: int) -> int:
    """Find the end of an arithmetic ``((...))`` that starts at ``start``.

    Args:
        command: The command line.
        start: The index of the first ``(``.

    Returns:
        The index after the matching ``)``, or the end of the command.
    """
    depth = 0
    for j in range(start, len(command)):
        if command[j] == "(":
            depth += 1
        elif command[j] == ")":
            depth -= 1
            if depth == 0:
                return j + 1
    return len(command)


def _heredoc_body(command: str, start: int, doc: _Pending) -> tuple[str | None, int]:
    """Read a here-document's body up to its delimiter line.

    Args:
        command: The command line.
        start: The index where the body starts.
        doc: The pending here-document.

    Returns:
        The body (None if no delimiter line follows) and the index after the
        delimiter line.
    """
    lines: list[str] = []
    i, n = start, len(command)
    while True:
        end = command.find("\n", i)
        text = command[i : n if end < 0 else end]
        i = n if end < 0 else end + 1
        if (text.lstrip("\t") if doc.strip_tabs else text) == doc.delimiter:
            return "\n".join(lines), i
        lines.append(text)
        if end < 0:
            return None, i


def body_is_code(line: str) -> bool:
    """Tell whether a here-document's line runs its body as shell code.

    Args:
        line: The command text of the operator's line (see ``Heredoc``).

    Only the commands that read the body count: the one with the ``<<``
    and those it pipes into (``heredoc_readers``), so that ``. env.sh;
    python3 - <<'EOF'`` reads a Python script, not shell code.

    Returns:
        True when a shell without ``-c`` (``bash``, ``sh -s``, ``cat | sh``),
        ``source``, ``.``, ``eval`` or ``xargs`` reads the body, when the line
        goes on after the body (it ends in ``|``, ``&&``, ``||`` or a backslash),
        and when the line can't be read; False otherwise.
    """
    if line.rstrip().endswith(CONTINUATIONS):
        return True
    try:
        tokens = tokenize(line)
    except ValueError:
        return True
    commands = heredoc_readers(tokens) or simple_commands(tokens)
    for words in commands:
        # A comment counts too, in case the gate misread it
        words = words[1:] if is_comment(words) else words
        # xargs is also a wrapper: look at the words before and after unwrapping
        if any(command_name(w) == "xargs" for w in words):
            return True
        words = strip_wrappers(words, Context(None))
        if not words:
            continue
        name = command_name(words[0])
        if name in BODY_RUNNERS:
            return True
        if name in SHELLS and shell_script(words[1:]) is None:
            return True
    return False


def is_script(line: str) -> bool:
    """Tell whether a here-document may be a program's script (``python3 - <<EOF``).

    Args:
        line: The command text of the operator's line (see ``Heredoc``).

    Returns:
        Whether another program than those in ``PLAIN`` reads the body, so
        that it may write the files that the body names.
    """
    try:
        readers = heredoc_readers(tokenize(line))
    except ValueError:
        return True
    return any(program(words) not in PLAIN for words in readers)


def expand_tilde(word: str, base: Path | None) -> str:
    """Expand a leading ``~`` (``~``, ``~/path``, ``~user``) as the shell does.

    The shell expands it at the start of a word and of an assignment value,
    not after ``=`` in an option (``--git-dir=~/x``), and not when it is
    quoted or comes from a variable. The gate can't tell those apart, so it
    expands only where the literal reading can't name another directory:
    the directory the word would be relative to is known, and holds no entry
    named like the word's first part (e.g. ``~``). Elsewhere the word stays
    as it is, which git then resolves literally, as before.

    Args:
        word: A word or an assignment value.
        base: The directory a literal relative path would start from, or
            None if unknown.

    Returns:
        The word with a leading ``~`` expanded; other words as they are.
    """
    if not word.startswith("~") or base is None or (base / word.split("/")[0]).exists():
        return word
    return os.path.expanduser(word)


def loop_values(words: Sequence[str]) -> tuple[str, list[str]] | None:
    """Read the header of a ``for NAME in WORD...`` loop over a literal list.

    Args:
        words: The words of a simple command, keywords such as ``do`` included.

    Returns:
        The loop variable and its values, or None if the command is no such
        loop header, a value isn't literal (a variable, a substitution, a
        glob, a brace expansion) or the list is empty.
    """
    words = list(words[leading(words, LEADING_KEYWORDS) :])
    if len(words) < 4 or words[0] != "for" or words[2] != "in":
        return None
    values = words[3:]
    if not IDENTIFIER.fullmatch(words[1]) or any(
        may_expand(v, SUBSTITUTION_CHARS | GLOB_CHARS) for v in values
    ):
        return None
    # A leading ~ in a value expands with the per-value assignment (strip_wrappers)
    return words[1], values


def loop_end(commands: Sequence[Command], start: int) -> int | None:
    """Find the ``done`` that closes the loop whose header is at ``start``.

    Args:
        commands: Output of ``command_list``.
        start: The index of the loop header.

    Returns:
        The index of the closing ``done``, or None if the body doesn't start
        with ``do`` or the loop isn't closed.
    """
    body = commands[start + 1 : start + 2]
    if not body or body[0][0][0] != "do":
        return None
    depth = 0
    for index in range(start, len(commands)):
        head = block_word(commands[index][0])
        if head in BLOCK_OPENERS:
            depth += 1
        elif head in BLOCK_CLOSERS:
            depth -= 1
            if depth == 0:
                return index
    return None


def unroll_loops(commands: Sequence[Command]) -> list[Command]:
    """Unroll ``for`` loops over literal lists into one copy of the body per value.

    Each copy starts with an assignment of the value to the loop variable,
    which surely runs, so that the body's ``$NAME`` resolves; after the loop,
    the variable counts as unknown (``unset``), because a ``break`` may end
    the loop early. If the body changes the directory (``cd``, ``pushd``,
    ``popd``), the directory counts as unknown (``popd``) at the start of
    each copy and after the loop, because ``break``, ``continue``, a
    condition or a pipeline may skip a change or keep it in a subshell.
    Loops whose list isn't literal, and loops that would unroll into more
    than ``MAX_LOOP_COMMANDS`` commands, stay as they are, so that their
    variable stays unknown.

    Args:
        commands: Output of ``command_list``.

    Returns:
        The commands with such loops unrolled.
    """
    out: list[Command] = []
    index = 0
    while index < len(commands):
        header = loop_values(commands[index][0])
        end = loop_end(commands, index) if header else None
        if header is None or end is None:
            out.append(commands[index])
            index += 1
            continue
        name, values = header
        body = unroll_loops(commands[index + 1 : end])
        if len(values) * (len(body) + 1) > MAX_LOOP_COMMANDS:
            out.append(commands[index])
            index += 1
            continue
        # Any word counts, so that a cd behind a wrapper or condition does too
        moves = any(os.path.basename(x) in DIR_CHANGERS for w, _, _ in body for x in w)
        reset: list[Command] = [(["popd"], False, True)] if moves else []
        for value in values:
            out += [*reset, ([f"{name}={value}"], True, True), *body]
        out += [(["unset", name], False, True), *reset]
        index = end + 1
    return out


def expand(word: str, shell: Shell) -> str:
    """Expand the variables of a word as the shell does, and drop its marks.

    Args:
        word: A word of a command, with the marks of ``mark_literals``. In
            text without marks (a script), every known variable is expanded,
            whatever its quotes.
        shell: The shell state.

    Returns:
        The word as the checks read it (see ``substitute``). A ``$`` that
        the shell keeps as it is (``'$x'``) stays in it, so the checks take
        it for an unknown variable, the stricter reading.
    """
    return substitute(word, shell).translate(MARKS)


def expand_script(word: str, shell: Shell) -> str:
    """Expand a word that another shell reads: the string of ``bash -c``, ``eval`` or ``trap``.

    Args:
        word: The word, with the marks of ``mark_literals``.
        shell: The shell state.

    Returns:
        The word as that shell gets it (see ``script_text``).
    """
    return script_text(substitute(word, shell))


def script_text(word: str) -> str:
    r"""Drop the marks of a word that another shell reads.

    Args:
        word: The word, with the marks of ``mark_literals``.

    Returns:
        The word without marks; an escaped ``$`` in double quotes
        (``"\$x"``), whose backslash ``expand`` keeps, is ``$x``, which the
        other shell expands.
    """
    return word.replace("\\$" + ESCAPED, "$").translate(MARKS)


def substitute(word: str, shell: Shell, split: bool = False) -> str:
    """Expand ``$NAME`` and ``${NAME}`` from the shell state or the environment.

    Args:
        word: A word of a command, with the marks of ``mark_literals``: a
            marked ``$`` isn't expanded.
        shell: The shell state.
        split: Whether to put ``SPLIT`` for the spaces in the values of
            unquoted variables.

    Returns:
        The word with known variables replaced and the other marks kept; unknown
        ones stay as they are, and so do all in a function body
        (``Shell.opaque``) and after a mid-line trap
        (``Shell.all_volatile``). After ``source`` (``Shell.sourced``), the
        environment's values don't count.
    """
    if shell.opaque or shell.all_volatile:
        return word
    environ: Mapping[str, str] = {} if shell.sourced else os.environ

    def value(m: re.Match[str]) -> str:
        name = m[1] or m[2]
        found = shell.variables.get(name, environ.get(name, m[0]))
        return re.sub(r"[ \t\n]+", SPLIT, found) if split and QUOTED not in m[0] else found

    return MARKED_VARIABLE.sub(value, word)


def expand_words(words: Sequence[str], shell: Shell) -> list[str]:
    """Expand the variables of a command and split it into words as bash does.

    Args:
        words: The command's words, with the marks of ``mark_literals``.
        shell: The shell state.

    Returns:
        The words as the checks read them (see ``expand``): the value of an
        unquoted variable is split at its spaces, and a word that ends up
        empty goes (see ``split_doubt`` for what the gate can't tell).
    """
    out: list[str] = []
    for word in words:
        text = substitute(word, shell, split=True)
        parts = text.translate(MARKS).split(SPLIT)
        out += [part for part in parts if part] if bare_values(word, shell) else parts
    return out


def holds_spaces(value: str) -> bool:
    """Tell whether an assigned value may hold several words.

    Args:
        value: The value as written.

    Returns:
        Whether it holds a space outside substitutions.
    """
    # Backquotes, as split_backquotes leaves them
    value = value.replace(CUT, "$(").replace(" ) ", ")")
    for start, end, _ in reversed(substitution_spans(value)):
        value = value[:start] + value[end:]
    return bool(re.search(r"\s", value))


def bare_values(word: str, shell: Shell) -> list[str]:
    """List the values of the unquoted variables in a word.

    Args:
        word: The word, with the marks of ``mark_literals``.
        shell: The shell state.

    Returns:
        The known ones.
    """
    found = [m for m in MARKED_VARIABLE.finditer(word) if QUOTED not in m[0]]
    return [v for m in found if (v := substitute(m[0], shell)) != m[0]]


def split_doubt(words: Sequence[str], shell: Shell) -> str:
    """Tell why the gate can't know into which words the shell splits a command's.

    Args:
        words: The command's words, with the marks of ``mark_literals``.
        shell: The shell state.

    Returns:
        The reason, or an empty string. An unquoted variable is in doubt if
        its value

        - is empty or starts or ends with a space: quotes next to it, which
          the words have lost, decide whether a word is left;
        - holds options: bash splits it, zsh and fish don't;
        - isn't known, but holds spaces (``Shell.spaced``);

        and any is if the line sets or uses ``IFS``.
    """
    for word in words:
        values = bare_values(word, shell)
        bare = {m[1] or m[2] for m in MARKED_VARIABLE.finditer(word) if QUOTED not in m[0]}
        if (
            any(value != value.strip() or not value or " -" in value for value in values)
            or (values and any(part.startswith("-") for part in expand_words([word], shell)[1:]))
            or "IFS" in bare
            or (bare and "IFS" in shell.variables)
            or any(expand(f"${name}", shell) == f"${name}" for name in bare & shell.spaced)
        ):
            return f"cannot tell how the shell splits {word.translate(MARKS)!r}: write it out"
    return ""


def remember(assignments: Mapping[str, str], shell: Shell) -> None:
    """Record variable assignments in the shell state.

    A value that still holds a ``$`` the shell expands or a backquote after
    expansion (e.g. one set by a command substitution) can't be told: the
    variable is forgotten, so that a later ``$NAME`` stays unresolved. A
    literal ``$`` (``Q='$x'``) stays in the value with its mark, for a later
    ``eval "$Q"``. So are variables that a
    function body assigns (``Shell.volatile``), all assignments in a
    function body (``Shell.opaque``, where they also become volatile) and
    all after a mid-line trap (``Shell.all_volatile``).

    Args:
        assignments: Names and raw values.
        shell: The shell state, updated in place.
    """
    for name, raw in assignments.items():
        value = substitute(raw, shell)
        # "$NAME" marks the variable as unknown, also over the environment
        if shell.opaque:
            shell.volatile.add(name)
        unclear = EXPANDING.search(value) or "`" in value
        unknown = unclear or shell.all_volatile or name in shell.volatile
        shell.variables[name] = "$" + name if unknown else value


def forget(names: Iterable[str], shell: Shell) -> None:
    """Mark variables as unknown (set by ``for``, ``read``, ``unset``, ``printf -v``, ...).

    In a function body (``Shell.opaque``), they stay unknown for the rest of
    the line (``Shell.volatile``).

    Args:
        names: The variable names, or array elements (``NAME[i]``), whose
            variable counts; options (``-r``) are skipped.
        shell: The shell state, updated in place.
    """
    for name in (SUBSCRIPT.sub("", n) for n in names):
        if IDENTIFIER.fullmatch(name):
            shell.variables[name] = "$" + name
            if shell.opaque:
                shell.volatile.add(name)


class Line(NamedTuple):
    """What checking a command line found (see ``scan_line``).

    Attributes:
        actions: The gated actions.
        cwd: The directory the line ends in, or None if unknown.
    """

    actions: list[Action]
    cwd: Path | None


def actions_in(
    command: str, cwd: Path | None, depth: int = 0, shell: Shell | None = None
) -> list[Action]:
    """Find the gated actions in a shell command.

    Args:
        command: The command line.
        cwd: The working directory the command starts in.
        depth: The nesting depth (shell strings, aliases).
        shell: State from earlier commands of the command line (variables,
            remotes); a new one if None.

    Returns:
        The gated actions.

    Raises:
        GateError: If the command can't be read, or a gated action's target
            can't be determined.
    """
    return scan_line(command, cwd, depth, shell).actions


def scan_line(
    command: str,
    cwd: Path | None,
    depth: int = 0,
    shell: Shell | None = None,
    marks: bool = True,
) -> Line:
    """Find the gated actions in a shell command and the directory it ends in.

    Args:
        command: The command line.
        cwd: The working directory the command starts in.
        depth: The nesting depth (shell strings, aliases).
        shell: State from earlier commands of the command line (variables,
            remotes); a new one if None.
        marks: Whether quotes decide which variables expand (see
            ``mark_literals``); without, every known one does.

    Returns:
        The gated actions and the directory the line ends in.

    Raises:
        GateError: If the command can't be read, or a gated action's target
            can't be determined.
    """
    if depth > MAX_DEPTH:
        raise GateError("the command nests too deeply to check")
    shell = Shell() if shell is None else shell
    text, masked, heredocs = split_heredocs(command)
    try:
        tokens = join_directories(tokenize(text, marks=marks, quoted=True))
    except ValueError:
        if mentions(GATED_NAMES, text) and mentions(GATED_VERBS, text):
            raise GateError("cannot parse the command") from None
        return Line([], None)
    actions: list[Action] = []
    parts = split_operators(tokens)
    shell.printed.update(sent_files(parts))
    shell.fed.update(feeders(parts))
    # What a here-document's expansions print may go into any file
    whole = any(doc.expands and EXPANSION.search(doc.body) for doc in heredocs)
    written = written_files(parts)
    shell.written.update(w._replace(sources=None) if whole else w for w in written)
    for doc in heredocs:
        if doc.expands:
            shell.printed.update(substituted_files(doc.body))
        if is_script(doc.line):
            shell.written.add(Written(doc.body, True))
    tokens = join_substitutions(tokens)
    commands = command_list(tokens)
    whole_line(commands, tokens, masked, heredocs, shell)
    # Command and process substitutions, also inside double quotes, where the
    # tokenizer keeps them in one word; not inside single quotes
    inners = substitutions(masked, text)
    nested = Nested(inner for inner, _ in inners)
    for doc in heredocs:
        inners += substitutions(doc.body, doc.body) if doc.expands else []
    for inner, own_shell in inners:
        if own_shell:
            actions += actions_in(inner, cwd, depth + 1, shell)
        else:
            # ${ cmd; } runs in the line's own shell, like eval
            line = eval_string(inner, cwd, True, False, depth, shell)
            actions, cwd = actions + line.actions, line.cwd
    for doc in heredocs:
        if body_is_code(doc.line):
            inner = unescape(doc.body) if doc.expands else doc.body
            actions += scan_script(inner, cwd, depth + 1, shell, doc.body).actions
    stack: list[Path | None] = []
    unrolled = unroll_loops(commands)
    shell.unrolled += len(unrolled) - len(commands)
    if shell.unrolled > MAX_LOOP_COMMANDS:
        raise GateError("the command's loops unroll into too many commands to check")
    blocks: list[Block] = []
    traps: list[PendingTrap] = []
    functions = FunctionTracker()
    opaque = shell.opaque
    for words, sure, steady in unrolled:
        actions += nested.actions(cwd, depth, shell)
        functions.step(words)
        if words == ["("]:
            stack.append(cwd)
            continue
        if words == [")"]:
            cwd = stack.pop() if stack else cwd
            continue
        commented = is_comment(words)
        # A command in a comment may not run (see below)
        uncertain = True
        if commented:
            # A command in a comment doesn't run; but if the gate misread
            # the comment, it may: its gated commands are still checked, and
            # its cd or unbalanced parentheses make the directory unknown
            words = words[1:]
            if words in (["("], [")"]):
                if words == ["("]:
                    stack.append(None)
                elif stack:
                    stack.pop()
                stack[:] = [None] * len(stack)
                cwd = None
                continue
        if shell.lost_dir:
            cwd = None
        header = function_header(words)
        body = function_body(words) if header else []
        inside = functions.inside(header, blocks)
        if not commented:
            uncertain, cwd = enter_blocks(words, steady, blocks, cwd, functions.opens or bool(body))
        # A comment isn't a command; the commands checked before this one
        # run before it (a shell string's own commands run inside it)
        counts = not commented
        shell.compound = shell.compound or (counts and shell.ran)
        if counts and trap_function(words):
            shell.lost_dir = shell.all_volatile = True
        if header:
            words = body
            functions.define(body)
        if inside:
            # A function's body runs wherever the function is called: after
            # or alongside other commands, never at its definition, with the
            # variables and the directory there
            sure, uncertain = False, True
            shell.compound = shell.compound or counts
            shell.later = shell.later or counts
            shell.anywhere = shell.anywhere or counts
        shell.opaque = opaque or inside
        shell.env_change = shell.env_change or changes_env(words)
        ctx = Context(cwd, shell=shell)
        words = strip_wrappers(words, ctx)
        raw, words = words, expand_words(words, shell)
        if not words:
            # Assignments on their own stay set for later commands, if they
            # surely run in this shell
            shell.spaced.update(n for n, v in ctx.env.items() if holds_spaces(v))
            if sure:
                remember(ctx.env, shell)
            else:
                forget(ctx.env, shell)
            shell.ran = shell.ran or counts
            continue
        ctx.env = {name: value.translate(MARKS) for name, value in ctx.env.items()}
        if hidden_command(words):
            raise GateError(f"cannot tell which command {words[0]!r} runs")
        name = command_name(words[0])
        if name in ("export", "declare", "typeset", "local", "readonly"):
            assigned = {
                n: expand_tilde(v, cwd)
                for n, v in filter(None, (assignment(substitute(w, shell)) for w in raw[1:]))
            }
            shell.spaced.update(n for n, v in assigned.items() if holds_spaces(v))
            flags = "".join(w[1:] for w in words[1:] if w.startswith("-"))
            if name == "export" or "x" in flags:
                names = (variable_name(w) for w in words[1:] if not w.startswith("-"))
                shell.exported.update(names)
            if sure:
                remember(assigned, shell)
            else:
                forget(assigned, shell)
        elif name in ("for", "select"):
            forget(words[1:2], shell)
        elif name in ("read", "unset") or name in ARRAY_READERS:
            forget(words[1:], shell)
        elif name in ("printf", "print"):
            forget(printf_names(words[1:]), shell)
        elif name in ("cd", "pushd"):
            # A change that may not run leaves the directory unknown
            cwd = None if uncertain else change_dir(cwd, words[1:])
        elif name == "popd":
            cwd = None
        elif name in ("source", "."):
            cwd = None
            after_source(shell)
        elif name == "eval":
            joined = " ".join(expand_script(w, shell) for w in raw[1:])
            found, cwd = eval_string(joined, cwd, uncertain, sure, depth, shell)
            actions += found
        elif name in SHELLS:
            script = shell_script([expand_script(w, shell) for w in raw[1:]])
            if script is not None:
                actions += in_both_places(functools.partial(shell_string, script, depth), ctx, cwd)
        elif name == "trap":
            handler = trap_parts(raw[1:])
            if handler is not None:
                # It runs later: on a signal, or where the line ends
                shell.compound = shell.compound or counts
                shell.later = shell.later or counts
                shell.anywhere = shell.anywhere or counts
                unexpanded = script_text(handler[0])
                trap = PendingTrap(unexpanded, expand(unexpanded, shell), cwd)
                traps.append(trap)
                expanded = expand_script(handler[0], shell)
                actions += scan_script(expanded, cwd, depth + 1, copy.deepcopy(shell)).actions
                trap_effects(trap, handler[1], shell)
        if (
            name in ("git", "gh", "glab")
            and not GATED_VERB_WORDS.isdisjoint(words)
            and (doubt := split_doubt(raw, shell))
        ):
            # The commands are read as bash splits them: a denial counts more
            actions.append(Asked("push", (), name, reason=doubt))
        if name == "git":
            actions += in_both_places(functools.partial(git_actions, words, depth=depth), ctx, cwd)
        elif name in ("gh", "glab"):
            check = functools.partial(gh_actions if name == "gh" else glab_actions, words)
            ctx.substituted = has_substitution(raw)
            try:
                actions += in_both_places(check, ctx, cwd)
            except GateError as error:
                # Keep looking: a denial counts more
                actions.append(Asked("push", (), name, reason=str(error)))
        shell.ran = shell.ran or counts
        shell.switched = shell.switched or (counts and may_switch(words))
    shell.opaque = opaque
    actions += nested.actions(cwd, depth, shell)
    cwd = None if shell.lost_dir else cwd
    return Line(actions + recheck_traps(traps, cwd, depth, shell), cwd)


def scan_script(
    script: str, cwd: Path | None, depth: int, shell: Shell, raw: str | None = None
) -> Line:
    """Check a script that another shell reads after the line's own (``bash -c``, ``eval``, ...).

    The script is read as that shell gets it: its quotes decide which
    variables it expands (``bash -c 'git push origin $B'``). If it holds a
    ``$``, it is read again with every known value put in whatever its
    quotes, first those known before it into its text, then its own. That
    covers what the first reading doesn't follow: the other shell splits an
    unquoted value into words (``C='git push origin main'; eval '$C'``), and
    the line's shell expands a here-document's body also in quotes. Both
    readings count, so the stricter verdict does.

    Args:
        script: The script, without marks.
        cwd: The directory it starts in.
        depth: Its nesting depth.
        shell: The shell state, updated in place: a doubt of either reading
            stays, and a variable they leave with different values is unknown.
        raw: The text for the second reading, if it isn't the script: a
            here-document's body before ``unescape``.

    Returns:
        The gated actions of both readings, and the directory the script ends
        in, or None if they differ. Where only one can be read, an action that
        asks stands for the other, which hides no denial.

    Raises:
        GateError: If neither reading can be checked.
    """
    raw = script if raw is None else raw
    if "$" not in raw:
        return scan_line(script, cwd, depth, shell)
    text, other = expand(raw, shell), copy.deepcopy(shell)
    lines: list[Line] = []
    errors: list[GateError] = []
    for reading, state, marks in ((script, shell, True), (text, other, False)):
        try:
            lines.append(scan_line(reading, cwd, depth, state, marks))
        except GateError as exc:
            errors.append(exc)
    if not lines:
        raise errors[0]
    merge_effects(shell, other)
    names = shell.variables.keys() | other.variables.keys()
    forget([n for n in names if shell.variables.get(n) != other.variables.get(n)], shell)
    # The same action in both readings counts once
    actions = lines[0].actions
    actions += [action for line in lines[1:] for action in line.actions if action not in actions]
    actions += [Asked("push", (), "a script", reason=str(exc)) for exc in errors]
    ends = {line.cwd for line in lines}
    return Line(actions, ends.pop() if len(ends) == 1 and not errors else None)


def in_both_places(
    check: Callable[[Context], list[Action]], ctx: Context, cwd: Path | None
) -> list[Action]:
    """Check a command in its directory and, where a wrapper changed it, in the shell's too.

    Args:
        check: Finds the command's gated actions in a context.
        ctx: The command's context, after ``strip_wrappers``.
        cwd: The shell's directory.

    Returns:
        The actions in both, so that the stricter verdict counts and an
        option such as ``env -C`` never lets a command pass. Where one
        can't be told, an action without a repository stands for it, which
        asks without hiding a denial in the other. Both start from the same
        shell state.

    Raises:
        GateError: If the command runs in the shell's directory and an
            action's target can't be determined.
    """
    if ctx.cwd == cwd:
        return check(ctx)
    actions: list[Action] = []
    shells = [copy.deepcopy(ctx.shell) for _ in range(2)]
    for place, shell in zip((cwd, ctx.cwd), shells, strict=True):
        try:
            actions += check(dataclasses.replace(ctx, cwd=place, shell=shell))
        except GateError:
            actions.append(Action("push", (), "the wrapped command"))
    for shell in shells:
        merge_effects(ctx.shell, shell)
    return actions


def merge_effects(shell: Shell, after: Shell) -> None:
    """Add what a command or script did in a copy of the shell state to the state itself.

    Args:
        shell: The shell state, updated in place: a doubt of either stays.
            Its variables stay as they are: a wrapped command sets none, and
            where a script may, the caller compares them (``scan_script``).
        after: The copy, after the command or script.
    """
    for f in dataclasses.fields(Shell):
        old, new = getattr(shell, f.name), getattr(after, f.name)
        if isinstance(old, set):
            old |= new
        elif isinstance(old, int):
            # Flags and the count of unrolled commands
            setattr(shell, f.name, max(old, new))
    for name, urls in after.remotes.items():
        known = shell.remotes.setdefault(name, [])
        known += [url for url in urls if url not in known]


def substitutions(masked: str, text: str) -> list[tuple[str, bool]]:
    """List the substitutions of a command line that aren't in another one.

    They are found in the masked line (see ``split_heredocs``), where
    single-quoted text is blanked; their commands are read from the line,
    where they stand at the same place, so that their quotes count.

    Args:
        masked: The masked line, or a here-document's body.
        text: The command line, as ``split_heredocs`` returns it, or the body.

    Returns:
        Each one's command, as its shell reads it (see ``unescape``), and
        whether that is a shell of its own (not for ``${ cmd; }``).
    """
    found: list[tuple[str, bool]] = []
    for start, end, kind in substitution_spans(masked):
        inner = text[start:end]
        found.append((unescape(inner) if kind == "`" else inner, kind != "{"))
    return found


def substitution_spans(text: str) -> list[tuple[int, int, str]]:
    """Find the outermost substitutions in a text.

    Args:
        text: The text.

    Returns:
        Where the command of each starts and ends, and ``(``, ````` or
        ``{`` for its kind.
    """
    spans: list[tuple[int, int, str]] = []
    position = 0
    while m := SUBSTITUTION.search(text, position):
        if m.lastindex:
            spans.append((*m.span(m.lastindex), "`{"[m.lastindex - 1]))
            position = m.end()
        else:
            end = substitution_end(text, m.end())
            spans.append((m.end(), end, "("))
            position = end + 1
    return spans


def in_case(text: str) -> bool:
    """Tell whether a ``)`` after a text ends a pattern of ``case``, not a group.

    Args:
        text: The group's text before the ``)``.

    Returns:
        Whether a ``case`` in it is open.
    """
    return len(re.findall(r"\bcase\b", text)) > len(re.findall(r"\besac\b", text))


def substitution_end(text: str, start: int) -> int:
    """Find the ``)`` that closes a substitution, past quotes and other parentheses.

    Args:
        text: The text.
        start: Where the substitution's command starts.

    Returns:
        The index of the ``)``, or the text's length if it isn't closed.
    """
    for cases in (True, False):
        # The open quotes and parentheses, and where the text in each starts
        stack = [(")", start)]
        i = start
        while i < len(text):
            c = text[i]
            top, inside = stack[-1]
            if c == "\\":
                i += 1
            elif c == '"':
                stack.append((c, i)) if top != c else stack.pop()
            elif c == "(" and (top == ")" or text[i - 1] == "$"):
                stack.append((")", i + 1))
            elif c == "'" and top == ")":
                i = max(text.find("'", i + 1), i)
            elif c == top and not (cases and in_case(text[inside:i])):
                stack.pop()
                if not stack:
                    return i
            i += 1
    return len(text)


class Rechecks:
    """A count that copies of a shell state share.

    Attributes:
        count: The count.
    """

    count = 0

    def __deepcopy__(self, _: dict[int, object]) -> Rechecks:
        """Keep one count for all copies."""
        return self


class Nested:
    """Check a line's quoted substitutions again with the variables the line sets.

    They are checked before the line's own commands, when the values of
    ``A=...; x="$(gh api $A)"`` aren't known yet, and the words don't tell
    which command they stand in. So each is checked with every set of values
    that its variables have in the line, up to ``MAX_RECHECKS``; beyond, an
    action that asks stands for the rest, which hides no denial.

    Attributes:
        checked: The values that each substitution was checked with.
    """

    def __init__(self, inners: Iterable[str]) -> None:
        """Start with a line's substitutions.

        Args:
            inners: Their commands.
        """
        self.checked: dict[str, set[tuple[str, ...]]] = {i: set() for i in inners if "$" in i}

    def actions(self, cwd: Path | None, depth: int, shell: Shell) -> list[Action]:
        """Check the substitutions whose variables have new values.

        Args:
            cwd: The current directory.
            depth: The nesting depth of the line.
            shell: The shell state, which stays as it is.

        Returns:
            The gated actions; one that asks for what can't be told.
        """
        actions: list[Action] = []
        for inner, checked in self.checked.items():
            names = [m[1] or m[2] for m in VARIABLE.finditer(inner)]
            values = tuple(shell.variables.get(name, "") for name in names)
            if values in checked:
                continue
            checked.add(values)
            shell.rechecks.count += 1
            if shell.rechecks.count > MAX_RECHECKS:
                reason = "the command sets the variables of its substitutions too often to check"
                return [*actions, Asked("push", (), "a substitution", reason=reason)]
            try:
                actions += actions_in(inner, cwd, depth + 1, copy.deepcopy(shell))
            except GateError as error:
                actions.append(Asked("push", (), "a substitution", reason=str(error)))
        return actions


def unescape(text: str) -> str:
    r"""Take out the backslashes that the shell drops before an inner shell reads a text.

    Args:
        text: The body of a here-document with an unquoted delimiter, or the
            text between backquotes.

    Returns:
        The text with ``\$``, ``\```, ``\\`` as the character itself, and
        without line continuations: ``\$x`` is ``$x``, which the inner shell
        expands.
    """
    return INNER_ESCAPE.sub(lambda m: m[1].strip("\n"), text)


def unknown_command(word: str) -> bool:
    """Tell whether the gate can't tell which command a command word runs.

    Args:
        word: The command word, expanded as far as the gate can.

    Returns:
        Whether it holds a glob character (``/usr/bin/gi[t]``), a parameter
        expansion the gate doesn't read (``${:-git}``) or a brace expansion
        (``{git,push}``); the test brackets ``[`` and ``[[`` are commands of
        their own.
    """
    if word in TEST_BRACKETS:
        return False
    return may_expand(word, GLOB_CHARS) or "${" in word


def hidden_command(words: Sequence[str]) -> bool:
    """Tell whether a command may run a gated action the gate can't see.

    A brace expansion in the command word may make any command of its
    words (``{git,push} origin main``). A glob or ``${`` in it hides the
    command when an argument may be a gated verb (``push``, ``merge``,
    ``api``, ``mr``, or ``edit`` after ``pr``; see ``_may_be_verb``): ``gh``
    and ``glab`` gate nothing else. A lone glob word may be a ``case``
    pattern (``*)``).

    Args:
        words: The command's words, expanded as far as the gate can.

    Returns:
        Whether the gate can't tell what it runs.
    """
    if BRACE_EXPANSION.search(words[0]):
        return True
    if len(words) < 2 or not unknown_command(words[0]):
        return False
    return any(_may_be_verb(word, before) for before, word in itertools.pairwise(words))


def _may_be_verb(word: str, before: str) -> bool:
    """Tell whether an argument may be a gated verb (see ``hidden_command``).

    Args:
        word: The argument, expanded as far as the gate can.
        before: The word before it.

    Returns:
        Whether it is a gated verb (``edit`` after ``pr``), a glob that
        matches one (``m?rge``), a brace expansion, or a parameter
        expansion that names one (``${V:-merge}``); not a word that only
        holds one (``scripts/merge.py``).
    """
    if word in GATED_VERB_WORDS or (before == "pr" and word == "edit"):
        return True
    if BRACE_EXPANSION.search(word):
        return True
    if not GLOB_CHARS.isdisjoint(word):
        return any(fnmatch.fnmatchcase(verb, word) for verb in GATED_VERB_WORDS)
    return "$" in word and bool(GATED_VERBS.search(word))


def eval_string(
    script: str,
    cwd: Path | None,
    uncertain: bool,
    sure: bool,
    depth: int,
    shell: Shell,
) -> Line:
    """Check the string of ``eval``, which runs in the line's own shell.

    Unlike ``bash -c``, its ``cd`` and assignments last for the commands
    after it.

    Args:
        script: The arguments of ``eval``, expanded and joined with spaces.
        cwd: The directory before it.
        uncertain: Whether it may not run (see ``enter_blocks``).
        sure: Whether it surely runs in this shell (see ``command_list``).
        depth: The nesting depth of its line.
        shell: The shell state, updated in place.

    Returns:
        The gated actions in the string and the directory after it: where
        the string ends, or None if it may not run and ends elsewhere.
        Variables it assigns count as unknown unless it surely runs.
    """
    before = dict(shell.variables)
    line = scan_script(script, cwd, depth + 1, shell)
    if not sure:
        forget([n for n, v in shell.variables.items() if before.get(n) != v], shell)
    moved = line.cwd != cwd
    return Line(line.actions, None if uncertain and moved else line.cwd)


def shell_string(script: str, depth: int, ctx: Context) -> list[Action]:
    """Check the script of ``bash -c`` and the like, which runs in a process of its own.

    Its assignments don't reach the line's later commands, so the
    variables are as before it; its ``cd`` doesn't either.

    Args:
        script: The script.
        depth: The nesting depth of its line.
        ctx: The shell's context; the variables of its state stay as they are.

    Returns:
        The gated actions in the script.
    """
    variables = dict(ctx.shell.variables)
    actions = scan_script(script, ctx.cwd, depth + 1, ctx.shell).actions
    ctx.shell.variables = variables
    return actions


def after_source(shell: Shell) -> None:
    """Note that ``source`` or ``.`` ran a file in the line's shell.

    The file may set any variable (and change the directory, which the
    caller makes unknown): every variable counts as unknown until it is
    assigned again, also one the environment has (``Shell.sourced``). In a
    function body, which may run anywhere later, they stay unknown for the
    rest of the line, and so does the directory, as after a mid-line trap.
    That it may change git's environment counts in ``changes_env``.

    Args:
        shell: The shell state, updated in place.
    """
    if shell.opaque:
        shell.all_volatile = shell.lost_dir = True
        return
    forget(list(shell.variables), shell)
    shell.sourced = True


def printf_names(args: Sequence[str]) -> list[str]:
    """Get the variables that ``printf -v NAME`` (zsh: ``print -v NAME``) assigns.

    Args:
        args: The arguments of ``printf`` or ``print``.

    Returns:
        The names after each option that holds ``v`` (``-v B``, ``-vB``,
        zsh's ``-rv B``); a word too many only makes the gate stricter.
    """
    names: list[str] = []
    for i, arg in enumerate(args):
        if arg.startswith("-") and "v" in arg:
            rest = arg[arg.index("v") + 1 :]
            names += [rest] if rest else args[i + 1 : i + 2]
    return names


def recheck_traps(
    traps: Sequence[PendingTrap], cwd: Path | None, depth: int, shell: Shell
) -> list[Action]:
    """Check trap strings again where the line ends, where an ``EXIT`` trap runs.

    A string is checked again if the directory or the string with the
    line's final variables differs from where it was set.

    Args:
        traps: The line's trap strings.
        cwd: The directory the line ends in.
        depth: The nesting depth of the line.
        shell: The shell state where the line ends.

    Returns:
        The gated actions of the strings checked again.
    """
    actions: list[Action] = []
    for trap in traps:
        if (expand(trap.raw, shell), cwd) != (trap.checked, trap.cwd):
            actions += scan_script(trap.raw, cwd, depth + 1, copy.deepcopy(shell)).actions
    return actions


def trap_effects(trap: PendingTrap, signals: Sequence[str], shell: Shell) -> None:
    """Note what a mid-line trap may change for the rest of the line.

    ``DEBUG``, ``ERR`` (zsh: ``ZERR``) and ``RETURN`` traps run between the
    line's commands, in its shell. Unless the trap's string, as checked,
    only runs harmless commands (see ``harmless_trap``), the directory
    (``Shell.lost_dir``) and every variable (``Shell.all_volatile``) count
    as unknown for the rest of the line. Traps on ``EXIT`` and on signals
    change nothing here: ``recheck_traps`` checks them again where the line
    ends. Signal names count in any case, with or without ``SIG``.

    Args:
        trap: The trap.
        signals: The signals it is set for.
        shell: The shell state, updated in place.
    """
    names = {signal.upper().removeprefix("SIG") for signal in signals}
    if not MID_LINE_SIGNALS.isdisjoint(names) and not harmless_trap(trap.checked):
        shell.lost_dir = shell.all_volatile = True


def harmless_trap(script: str) -> bool:
    """Tell whether a trap string surely changes neither the directory nor variables.

    Args:
        script: The trap string, with the variables the gate knows expanded.

    Returns:
        Whether it can be read, holds no ``$`` or backquote, and each of
        its commands starts with one of ``HARMLESS_TRAP_COMMANDS``
        (``printf`` without ``-v``). An assignment (``NAME=``, ``NAME+=``,
        ``NAME[i]=``) or a prefix before the command isn't one. Its
        redirections must write no file (see ``writes_nowhere``): ``echo
        ... >> ~/.gitconfig`` changes git's settings.
    """
    if not SUBSTITUTION_CHARS.isdisjoint(script):
        return False
    try:
        # Comments are read as in a command line (see ``split_heredocs``);
        # a command in one isn't harmless
        tokens = tokenize(split_heredocs(script)[0])
    except ValueError:
        return False
    if not writes_nowhere(split_operators(tokens)):
        return False
    for words in simple_commands(tokens):
        if words[0] not in HARMLESS_TRAP_COMMANDS:
            return False
        if words[0] == "printf" and any(w.startswith("-v") for w in words[1:]):
            return False
    return True


def writes_nowhere(tokens: Sequence[str]) -> bool:
    """Tell whether the redirections among a command's tokens write no file.

    Args:
        tokens: Output of ``split_operators``.

    Returns:
        Whether each redirection goes to ``/dev/null`` or duplicates or
        closes a file descriptor (``>&2``, ``2>&1``, ``2>&-``). Any other
        target counts, input redirections and process substitutions too.
    """
    for i, token in enumerate(tokens):
        if not (token and set(token) <= OPERATOR_CHARS and not set(token).isdisjoint("<>")):
            continue
        target = tokens[i + 1] if i + 1 < len(tokens) else ""
        duplicate = token.endswith("&") and HARMLESS_DUPLICATE.fullmatch(target)
        if target != "/dev/null" and not duplicate:
            return False
    return True


def whole_line(
    commands: Sequence[Command],
    tokens: Sequence[str],
    masked: str,
    heredocs: Sequence[Heredoc],
    shell: Shell,
) -> None:
    """Mark the commands that every other command of the line may run before.

    A gated command reads local state (files, the current branch, git's
    settings and environment) when the hook runs, so the gate asks where
    another command runs before it or alongside it (``Shell.compound``).
    ``actions_in`` marks the commands after another one as it goes; this
    marks the cases where any command of the line counts, if it has more
    than one: a pipeline, ``&`` or ``coproc`` (their commands run alongside
    each other), a loop (its commands run before its next round) and a
    here-document body read as commands (checked before the line's
    commands). A command substitution counts on its own (it runs before
    the command that holds it). Comments aren't commands.

    For here-document bodies, the line's changes of git's environment
    (``changes_env``) count too, since the commands that make them are
    checked only after the bodies.

    Args:
        commands: Output of ``command_list``.
        tokens: Output of ``tokenize``.
        masked: The command line with quoted text masked (``split_heredocs``).
        heredocs: The line's here-documents.
        shell: The shell state, updated in place.
    """
    simple = [c for c, _, _ in commands if c not in (["("], [")"]) and not is_comment(c)]
    together = any(isinstance(i, str) and i in PIPES for i in command_items(tokens)) or any(
        is_coproc(c) for c in simple
    )
    loops = any(block_word(c) in LOOP_OPENERS for c, _, _ in commands)
    docs = any(body_is_code(d.line) or (d.expands and substitution_spans(d.body)) for d in heredocs)
    if (len(simple) > 1 and (together or loops or docs)) or substitution_spans(masked):
        shell.compound = True
    if len(simple) > 1 and (together or loops or docs):
        shell.later = True
    concurrent = None if loops or docs else concurrent_commands(tokens)
    any_switch = switchers(simple)
    shell.any_switches = shell.any_switches or any_switch
    shell.line_switches = shell.line_switches or (
        any_switch if concurrent is None else switchers(concurrent)
    )
    # A redirection into .git (which may write HEAD, a ref or the config)
    # counts from the start of the line: its place isn't tracked
    shell.switched = shell.switched or bool(GIT_DIR_REDIRECTION.search(masked))
    if docs and shell.compound:
        shell.env_change = shell.env_change or any(changes_env(c) for c in simple)


def switchers(commands: Sequence[Sequence[str]]) -> bool:
    """Tell whether one of a line's commands may switch the branch (``may_switch``).

    Args:
        commands: The commands' words, wrappers included.

    Returns:
        Whether one of them, unwrapped, may do so.
    """
    return any(may_switch(strip_wrappers(list(c), Context(None))) for c in commands)


def concurrent_commands(tokens: Sequence[str]) -> list[list[str]] | None:
    """Find the commands that may run alongside the others of a line.

    Those of a pipeline (``|``, ``|&``), a background job (``&``),
    coprocesses, and every command after a ``&`` or a coprocess. A command later in a list
    (``&&``, ``||``, ``;``) runs only after the ones before it, so it can't
    change what they read.

    Args:
        tokens: Output of ``tokenize``.

    Returns:
        Those commands, or None where a pipeline or ``&`` joins a group, a
        subshell or a block (``(...) | x``, ``{ ...; } &``, ``done | x``),
        whose commands then all count.
    """
    items = [i for i in command_items(tokens) if i != []]
    out: list[list[str]] = []
    after_job = False
    for k, item in enumerate(items):
        if isinstance(item, str):
            after_job = after_job or item == "&"
            continue
        if is_comment(item):
            continue
        before = items[k - 1] if k else ""
        after = items[k + 1] if k + 1 < len(items) else ""
        joined = any(isinstance(x, str) and x in PIPES for x in (before, after))
        if joined and (item[0] in GROUP_WORDS or item in (["("], [")"])):
            return None
        if joined or after_job or is_coproc(item):
            out.append(item)
        # A coprocess runs alongside the commands after it, like a job
        after_job = after_job or is_coproc(item)
    return out


def changes_env(words: Sequence[str]) -> bool:
    """Tell whether a command changes git's environment for later commands.

    Counted: an assignment on its own, ``export``, ``declare``, ``typeset``,
    ``local``, ``readonly`` or ``unset`` of a name in ``GIT_ENV_NAMES`` (or
    starting with ``GIT_ENV_PREFIXES``), in any form (``export -n``,
    ``declare +x``, ``NAME+=``, ``NAME[i]=``); ``source`` and ``.``, whose
    file may export anything; ``env -u``, ``env -i`` and ``env -`` among the
    command's wrappers, also on the gated command itself; ``set -a`` and
    ``set -o allexport``, after which plain assignments are exported.
    ``VAR=value`` prefixes of a command don't count: they last only for
    that command, and the gate reads them for the command they belong to.
    The names are a deliberate, best-effort subset (see ``GIT_ENV_NAMES``).

    Args:
        words: The words of a simple command, assignments and wrappers
            included.

    Returns:
        Whether the command makes such a change.
    """
    ctx = Context(None)
    rest = strip_wrappers(list(words), ctx)
    if ctx.env_unset:
        return True
    if not rest:
        return any(git_env_name(n) for n in ctx.env)
    name = command_name(rest[0])
    if name in ("source", "."):
        return True
    if name in ("export", "declare", "typeset", "local", "readonly", "unset"):
        return any(git_env_name(variable_name(w)) for w in rest[1:] if not w.startswith(("-", "+")))
    if name == "set":
        return any(re.fullmatch(r"-[a-zA-Z]*a[a-zA-Z]*", w) for w in rest[1:]) or (
            "allexport" in rest
        )
    return False


def git_env_name(name: str) -> bool:
    """Tell whether a variable decides which repository or settings git reads.

    Args:
        name: The variable's name.

    Returns:
        Whether it is in ``GIT_ENV_NAMES`` or starts with ``GIT_ENV_PREFIXES``.
    """
    return name in GIT_ENV_NAMES or name.startswith(GIT_ENV_PREFIXES)


def enter_blocks(
    words: Sequence[str],
    steady: bool,
    blocks: list[Block],
    cwd: Path | None,
    function: bool = False,
) -> tuple[bool, Path | None]:
    """Tell whether a command may not run, and track the blocks it opens or closes.

    A block (``if``, loops, ``case``, a function body, a coprocess's
    group) may skip its commands, so they count as conditional. A ``{ }``
    group (fish: ``begin``) runs its commands whenever it runs, so it is
    conditional only if its opening command isn't steady. The command's
    own words count inside the blocks it opens (``if cd x``) and inside
    those it closes (``done | cat``); unrolled ``for`` loops leave no
    block. A block or group that ends in a pipeline or in the background
    (``} | cat``, ``fi &``) ran in a subshell, so the directory goes back
    to the one before it. Fish's ``end`` closes nothing, so fish blocks
    stay conditional.

    Args:
        words: The words of a simple command.
        steady: Whether the command is steady (see ``command_list``).
        blocks: The open blocks and groups; updated in place.
        cwd: The directory before the command.
        function: Whether the command opens a function's body: the blocks
            it opens count as conditional and as the body.

    Returns:
        Whether the command may not run whenever the commands before it at
        the top level ran (or may run in a subshell), and the directory
        after the blocks it closes.
    """
    opened = len(blocks)
    groups = words[: leading(words, LEADING_KEYWORDS)].count("{")
    blocks += [Block(not steady, cwd)] * groups
    # Fish's begin and a { after and/or/not are commands in bash, so a later
    # } may close them instead of a real group: they count as conditional
    # and forget the directory, so that such a } can't restore a wrong one
    lead = words[: leading(words, GROUP_PREFIXES)]
    blocks += [Block(True, None)] * (lead.count("{") + lead.count("begin") - groups)
    if function_header(words) and function_body(words):
        # The groups of the definition and of nested ones
        blocks += [Block(True, cwd)] * words.count("{")
    start = coproc_command(words)
    if start is not None and words[start : start + 1] == ["{"]:
        # A coprocess's group runs in a subshell
        blocks.append(Block(True, None))
    head = block_word(words)
    if head in BLOCK_OPENERS:
        blocks.append(Block(True, cwd))
    if function:
        blocks[opened:] = [Block(True, b.cwd, True) for b in blocks[opened:]]
    uncertain = not steady or any(b.conditional for b in blocks)
    closers = len(list(itertools.takewhile(lambda w: w == "}", words)))
    closers = min(closers + (head in BLOCK_CLOSERS), len(blocks))
    if closers:
        closed = blocks[len(blocks) - closers :]
        del blocks[len(blocks) - closers :]
        if not steady:
            # In a subshell: back to the directory before the outermost
            # block it closes
            cwd = closed[0].cwd
    return uncertain, cwd


def trap_parts(args: Sequence[str]) -> tuple[str, list[str]] | None:
    """Get the command string and the signals of ``trap <string> <signal>...``.

    Args:
        args: The arguments of ``trap``.

    Returns:
        The command string and the signals, or None if the trap runs
        nothing: it prints (``-p``, ``-l``), resets (``-``, a signal alone)
        or ignores signals (an empty string).
    """
    if args[:1] == ["--"]:
        args = args[1:]
    elif args[:1] and args[0].startswith("-") and args[0] != "-":
        return None
    if len(args) < 2 or args[0] in ("-", ""):
        return None
    return args[0], list(args[1:])


def change_dir(cwd: Path | None, args: Sequence[str]) -> Path | None:
    """Follow a ``cd`` within a command.

    Args:
        cwd: The current directory, or None if unknown.
        args: The arguments of ``cd``.

    Returns:
        The new directory, or None if it can't be told.
    """
    args = [a for a in args if a not in ("-L", "-P", "--")]
    if not args:
        return Path.home()
    target = args[0]
    if target == "-" or "$" in target or cwd is None:
        return None
    return (cwd / Path(target).expanduser()).resolve()


def shell_script(args: Sequence[str]) -> str | None:
    """Get the script of ``bash -c <script>`` and the like.

    Args:
        args: The arguments of the shell.

    Returns:
        The script, or None if the shell doesn't run one given by ``-c``.
    """
    for i, arg in enumerate(args):
        if arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]:
            return args[i + 1] if i + 1 < len(args) else None
        if not arg.startswith("-"):
            return None
    return None


def load_profiles(path: Path) -> Profiles:
    """Read and check ``profiles.yaml``.

    Args:
        path: The file.

    Returns:
        The parsed profiles.

    Raises:
        GateError: If the file can't be read or is invalid.
    """
    try:
        import yaml
    except ImportError:
        raise GateError("PyYAML is missing; install it (`pip install pyyaml`) or uv") from None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise GateError(f"cannot read {path}: {exc}") from None
    if not isinstance(data, dict):
        raise GateError(f"{path} is not a mapping")
    definitions = data.get("profiles")
    definitions = {} if definitions is None else definitions
    if not isinstance(definitions, dict):
        raise GateError(f"{path}: `profiles` is not a mapping")
    allowed: dict[str, frozenset[str]] = {}
    for name in set(PROFILES) | set(definitions):
        definition = definitions.get(name) or {}
        if not isinstance(definition, dict):
            raise GateError(f"{path}: profile {name!r} is not a mapping")
        allowed[name] = allowed_actions(definition, f"profile {name!r}", path)
    listed = data.get("repositories")
    listed = [] if listed is None else listed
    mapped = data.get("repos")
    mapped = {} if mapped is None else mapped
    if not isinstance(listed, list) or not isinstance(mapped, dict):
        raise GateError(f"{path}: `repositories` must be a list and `repos` a mapping")
    entries_listed = tuple(
        repo_entry(item.get("match") if isinstance(item, dict) else None, item, allowed, path)
        for item in listed
    )
    entries_mapped = tuple(repo_entry(key, value, allowed, path) for key, value in mapped.items())
    unknown = data.get("unknown", "ask")
    if unknown not in ("ask", "deny"):
        raise GateError(f"{path}: `unknown` must be ask or deny")
    return Profiles(path, entries_listed, entries_mapped, allowed, unknown)


def allowed_actions(data: Mapping[str, Any], where: str, path: Path) -> frozenset[str]:
    """Read and check an ``allowed_actions`` field.

    Args:
        data: The profile definition or repository entry.
        where: What the data is, for messages.
        path: The file, for messages.

    Returns:
        The allowed actions.

    Raises:
        GateError: If the field is not a list of known actions.
    """
    value = data.get("allowed_actions") or []
    if not isinstance(value, list) or not set(value) <= set(ACTIONS):
        raise GateError(
            f"{path}: {where}: `allowed_actions` must be a list of {', '.join(ACTIONS)}"
        )
    return frozenset(value)


def repo_entry(
    pattern: object, data: object, allowed: Mapping[str, frozenset[str]], path: Path
) -> RepoEntry:
    """Check one repository entry.

    Args:
        pattern: The ``match`` value or the ``repos`` key.
        data: The entry.
        allowed: The known profiles and what they allow.
        path: The file, for messages.

    Returns:
        The entry.

    Raises:
        GateError: If the entry is invalid.
    """
    if not isinstance(pattern, str) or not isinstance(data, dict):
        raise GateError(f"{path}: invalid repository entry {pattern!r}")
    profile = data.get("profile")
    if profile not in allowed:
        raise GateError(f"{path}: {pattern}: unknown profile {profile!r}")
    return RepoEntry(
        pattern.lower(),
        str(profile),
        data,
        allowed_actions(data, pattern, path),
        read_merge_asks(data, pattern, path),
    )


def read_merge_asks(data: Mapping[str, Any], where: str, path: Path) -> MergeAsks | None:
    """Read and check a ``merge_asks`` field.

    Args:
        data: The repository entry.
        where: The entry's pattern, for messages.
        path: The file, for messages.

    Returns:
        The guarded paths, or None if the entry has none.

    Raises:
        GateError: If the field is invalid.
    """
    value = data.get("merge_asks")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise GateError(f"{path}: {where}: `merge_asks` must be a mapping (who, paths)")
    unknown = set(value) - {"who", "paths"}
    if unknown:
        raise GateError(f"{path}: {where}: unknown `merge_asks` field {sorted(unknown)[0]!r}")
    paths = value.get("paths")
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p for p in paths):
        raise GateError(f"{path}: {where}: `merge_asks.paths` must be a non-empty list of paths")
    if any(p.startswith("/") for p in paths):
        raise GateError(
            f"{path}: {where}: `merge_asks.paths` are relative to the repository root; "
            "drop the leading /"
        )
    who = value.get("who")
    if who is not None and not isinstance(who, str):
        raise GateError(f"{path}: {where}: `merge_asks.who` must be a GitHub login")
    return MergeAsks(who or None, tuple(paths))


def names(value: object, fallback: str) -> str:
    """Format the people of a profile field for a message.

    Args:
        value: A login, a list of logins, or nothing.
        fallback: What to say when the field is empty.

    Returns:
        The logins, joined with commas, or the fallback.
    """
    if isinstance(value, list):
        value = ", ".join(str(v) for v in value)
    return str(value) if value else fallback


@dataclass(frozen=True)
class MergeAsks:
    """Guarded paths of a repository (``merge_asks``).

    Attributes:
        who: Who merges PRs that touch them (a GitHub login), or None for the
            entry's ``owner`` or ``maintainer``.
        paths: Path patterns: ``dir/`` for a folder, ``*`` and ``?`` within
            one folder, ``**`` across folders.
    """

    who: str | None
    paths: tuple[str, ...]


def path_match(pattern: str, path: str) -> bool:
    """Match a file path against a guarded path pattern.

    Args:
        pattern: The pattern: it matches the path itself and, if it names a
            folder, everything below it (``dir`` and ``dir/`` like
            ``dir/**``); ``*`` and ``?`` don't match ``/``; ``**`` matches
            across folders, and ``**/`` also matches no folder.
        path: The file path, relative to the repository root.

    Returns:
        Whether the path matches.
    """
    parts = re.findall(r"\*\*/|\*\*|\*|\?|[^*?]+", pattern.rstrip("/"))
    regex = "".join(PATH_WILDCARDS.get(part) or re.escape(part) for part in parts)
    return re.fullmatch(regex + "(?:/.*)?", path) is not None


def pr_files(repo: str, pr: str) -> list[str] | None:
    """List the files a pull request changes, through the GitHub API.

    Args:
        repo: The repository (``owner/repo``; a leading host is dropped).
        pr: The PR number.

    Returns:
        The file names, renamed files under their old and new names, or None
        if gh failed, is missing, ran out of time or GitHub may have cut the
        list short.
    """
    parts = repo.split("/")
    owner_repo = "/".join(parts[-2:])
    # A host with a dot is another GitHub instance; one without is an SSH alias
    host = ["--hostname", parts[0]] if len(parts) == 3 and "." in parts[0] else []
    found = run_gh_api(
        [
            *host,
            f"repos/{owner_repo}/pulls/{pr}/files?per_page=100",
            "--paginate",
            "--jq",
            ".[] | .filename, (.previous_filename // empty)",
        ]
    )
    if found is None or not found[0]:
        return None
    names = [line for line in found[1].splitlines() if line]
    return None if len(names) >= MAX_PR_FILES else names


def run_gh_api(args: Sequence[str]) -> tuple[bool, str] | None:
    """Run ``gh api`` within the time budget of the hook run.

    Args:
        args: The arguments after ``gh api``.

    Returns:
        Whether the call succeeded and its stripped output (stderr if it
        failed), or None if gh is missing, ran out of time or the time
        budget (``GH_BUDGET``) is spent.
    """
    timeout = min(GH_TIMEOUT, STARTED + GH_BUDGET - time.monotonic())
    if timeout <= 0:
        return None
    try:
        result = subprocess.run(
            ["gh", "api", *args],
            env={**os.environ, "GH_PROMPT_DISABLED": "1"},
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return False, result.stderr
    return True, result.stdout.strip()


def gh_read(endpoint: str, jq: str) -> tuple[bool, str] | None:
    """Read from the GitHub API on github.com, for branch protection lookups.

    Args:
        endpoint: The REST endpoint, e.g. ``repos/<owner>/<repo>``.
        jq: A jq filter for the output.

    Returns:
        As ``run_gh_api``.
    """
    return run_gh_api([endpoint, "--jq", jq])


def github_name(repo: str) -> str | None:
    """Get the ``owner/repo`` of a repository on github.com.

    Args:
        repo: The repository, as normalised by ``normalise_repo``.

    Returns:
        ``owner/repo`` for github.com (also through an SSH alias of it), or
        None for other hosts, which the gate doesn't look up.
    """
    if repo.count("/") == 1:
        return repo
    host, _, rest = repo.partition("/")
    if rest.count("/") == 1 and ssh_hostname(host) in GITHUB_SSH_HOSTS:
        return rest
    return None


def branch_cache_file() -> Path:
    """Find the file that caches branch protection lookups per session.

    Returns:
        The path, next to the state file of unknown repositories.
    """
    return state_file().with_name("profile-gate-branches.json")


def read_branch_cache(session: str) -> dict[str, Any]:
    """Read a session's cached branch protection lookups.

    Args:
        session: The session ID; without one, nothing is cached.

    Returns:
        Repository to ``{"default": name, "branches": {name: protected}}``.
    """
    if not session:
        return {}
    try:
        cached = json.loads(branch_cache_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entry = cached.get(session) if isinstance(cached, dict) else None
    return entry if isinstance(entry, dict) else {}


def write_branch_cache(session: str, repos: Mapping[str, Any]) -> None:
    """Store a session's branch protection lookups, keeping the latest sessions.

    Args:
        session: The session ID; without one, nothing is stored.
        repos: Repository to lookups, as ``read_branch_cache`` returns them.
    """
    if not session:
        return
    path = branch_cache_file()
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(cached, dict):
            cached = {}
    except (OSError, ValueError):
        cached = {}
    cached.pop(session, None)
    cached[session] = repos
    while len(cached) > MAX_SESSIONS:
        cached.pop(next(iter(cached)))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", dir=path.parent, delete=False, encoding="utf-8", suffix=".tmp"
        ) as tmp:
            json.dump(cached, tmp)
        os.replace(tmp.name, path)
    except OSError:
        pass


def github_protection(name: str, branch: str, cached: dict[str, Any]) -> bool | None:
    """Tell whether a GitHub branch is the default branch or protected.

    A branch is protected if a ruleset applies one of ``PROTECTING_RULES``
    to it or classic branch protection covers it. Results are added to
    ``cached``; failures aren't cached.

    Args:
        name: The repository (``owner/repo``).
        branch: The branch name.
        cached: The repository's cached lookups, updated in place.

    Returns:
        Whether the branch is protected, or None if a lookup failed.
    """
    default = cached.get("default")
    if not isinstance(default, str):
        found = gh_read(f"repos/{name}", ".default_branch")
        if found is None or not found[0] or not found[1]:
            return None
        default = cached["default"] = found[1]
    if branch == default:
        return True
    branches = cached.setdefault("branches", {})
    if not isinstance(branches, dict):
        branches = cached["branches"] = {}
    known = branches.get(branch)
    if isinstance(known, bool):
        return known
    quoted = urllib.parse.quote(branch, safe="/")
    rules = gh_read(f"repos/{name}/rules/branches/{quoted}", '[.[].type] | join(",")')
    if rules is None or not rules[0]:
        return None
    if PROTECTING_RULES & set(rules[1].split(",")):
        branches[branch] = True
        return True
    # Classic branch protection; 404: the branch doesn't exist yet
    classic = gh_read(f"repos/{name}/branches/{quoted}", ".protected")
    if classic is None or (not classic[0] and "HTTP 404" not in classic[1]):
        return None
    branches[branch] = classic[0] and classic[1] == "true"
    return bool(branches[branch])


def protected_branches(action: BranchUpdate, repo: str, session: str) -> list[str]:
    """Find the protected branches among those a push or API write updates.

    Args:
        action: The push or API write, with known branches.
        repo: The repository.
        session: The session ID, for the cache.

    Returns:
        The protected branches: the remote's default branch (also as the
        local clone records it), branches under rulesets or classic branch
        protection on github.com, and ``PROTECTED_FALLBACK`` where the
        lookup fails or the repository isn't on github.com.
    """
    name = github_name(repo)
    repos: dict[str, Any] = {}
    cached: dict[str, Any] = {}
    if name:
        repos = read_branch_cache(session)
        cached = repos.setdefault(name, {})
        if not isinstance(cached, dict):
            cached = repos[name] = {}
    hits = []
    for branch in action.branches or ():
        if branch == action.remote_head:
            hits.append(branch)
            continue
        protected = github_protection(name, branch, cached) if name else None
        if protected is None:
            protected = any(glob_match(p, branch) for p in PROTECTED_FALLBACK)
        if protected:
            hits.append(branch)
    if name:
        write_branch_cache(session, repos)
    return hits


def branch_decision(action: Action, repo: str, session: str) -> Decision | None:
    """Deny a push to a repository's default branch or a protected branch.

    Args:
        action: The action; ``git push`` and ``gh api`` ref updates and
            contents writes are checked.
        repo: The repository.
        session: The session ID, for the cache of lookups.

    Returns:
        A ``deny`` for a protected target, an ``ask`` if the gate can't tell
        which branches the action updates or an earlier command may change
        them, else None.
    """
    if not isinstance(action, BranchUpdate):
        return None
    if action.branches is None and isinstance(action, ApiBranchWrite):
        return Decision(
            "ask",
            f"cannot tell which branch {action.what} in {repo} writes ({action.unclear}); "
            f"name it literally ({action.hint}) or in a JSON --input file",
        )
    if action.branches is None:
        return Decision(
            "ask",
            f"cannot tell which branches {action.what} to {repo} updates (detached HEAD, "
            "a refspec pattern or HEAD as destination); name the branch, e.g. "
            "`git push -u origin HEAD` on a feature branch",
        )
    hits = protected_branches(action, repo, session)
    if isinstance(action, ApiBranchWrite) and action.default:
        hits.insert(0, "the default branch (no branch given)")
    if not hits and action.doubt:
        return Decision(
            "ask",
            f"cannot be sure which branches {action.what} to {repo} updates "
            f"({action.doubt}); {action.remedy}",
        )
    if not hits:
        return None
    return Decision(
        "deny",
        f"{action.what} to {repo} updates {', '.join(hits)}, the default branch or a "
        "protected branch: never push to these; push a feature branch and open a PR",
    )


def guarded_merge(
    action: Action, repo: str, entry: RepoEntry, others: Sequence[Action] = ()
) -> Decision | None:
    """Check a merge against the repository's guarded paths (``merge_asks``).

    Args:
        action: The action.
        repo: The repository.
        entry: The repository's entry.
        others: All gated actions of the command: a push in the same command
            may change the PR after its files were listed.

    Returns:
        An ``ask`` if the merge touches guarded paths or the gate can't tell,
        else None.
    """
    guard = entry.merge_asks
    if guard is None or action.kind != "merge":
        return None
    where = f"{action.what} in {repo} ({entry.profile})"
    data = entry.data
    who = guard.who or names(data.get("owner") or data.get("maintainer"), "the owner")
    tail = f"PRs that touch guarded paths wait for {who}"
    if not isinstance(action, PullMerge) or action.pr is None:
        return Decision("ask", f"{where}: cannot tell which PR it merges; {tail}")
    if action.gitlab:
        return Decision(
            "ask", f"{where}: cannot list the files of GitLab merge request !{action.pr}; {tail}"
        )
    if any(other.kind == "push" for other in others):
        return Decision(
            "ask",
            f"{where}: the same command also pushes or changes a PR's base, which may change "
            f"PR #{action.pr} after the gate lists its files; merge in a command of its own; "
            f"{tail}",
        )
    if action.auto:
        return Decision(
            "ask",
            f"{where}: auto-merge of PR #{action.pr}: later pushes may touch guarded paths; {tail}",
        )
    changed = pr_files(repo, action.pr)
    if changed is None:
        return Decision("ask", f"{where}: cannot list the files of PR #{action.pr}; {tail}")
    hits = list(dict.fromkeys(f for f in changed if any(path_match(p, f) for p in guard.paths)))
    if not hits:
        return None
    listed = ", ".join(hits[:MAX_LISTED])
    if len(hits) > MAX_LISTED:
        listed += f" and {len(hits) - MAX_LISTED} more"
    return Decision(
        "ask",
        f"{where}: PR #{action.pr} touches guarded paths ({listed}); {who} merges these",
    )


def decide(
    action: Action,
    repo: str,
    entry: RepoEntry,
    profiles: Profiles,
    others: Sequence[Action] = (),
) -> Decision | None:
    """Apply a repository's profile and guarded paths to an action.

    Args:
        action: The action.
        repo: The repository.
        entry: The repository's entry.
        profiles: All profiles, for what each allows.
        others: All gated actions of the command, for the guarded paths.

    Returns:
        The verdict, or None if the profile allows the action. Guarded paths
        (``merge_asks``) turn an allowed merge into ``ask``, also where
        ``allowed_actions`` lists merges, and never weaken a ``deny``.
    """
    if isinstance(action, PullEdit):
        return None
    decision = profile_decision(action, repo, entry, profiles)
    if decision is not None and decision.verdict == "deny":
        return decision
    guarded = guarded_merge(action, repo, entry, others)
    if guarded is None:
        return decision
    if decision is None:
        return guarded
    return Decision("ask", f"{decision.reason}; {guarded.reason}")


def profile_decision(
    action: Action, repo: str, entry: RepoEntry, profiles: Profiles
) -> Decision | None:
    """Apply a repository's profile to an action.

    Args:
        action: The action.
        repo: The repository.
        entry: The repository's entry.
        profiles: All profiles, for what each allows.

    Returns:
        The verdict, or None if the profile allows the action.
    """
    data = entry.data
    allowed = profiles.allowed[entry.profile] | entry.allowed
    if action.kind in allowed:
        return None
    where = f"{action.what} in {repo} ({entry.profile})"
    if entry.profile == "contributor":
        if action.kind == "push":
            return Decision(
                "deny",
                f"{where}: contributors push to their fork only; push the branch to "
                "your fork and open a PR from there",
            )
        return Decision("deny", f"{where}: contributors don't merge; the maintainers do")
    if action.kind == "push":
        return None
    if entry.profile == "owner-blessed-maintainer":
        who = names(data.get("maintainer"), "the blessed maintainer")
        return Decision(
            "ask",
            f"{where}: involve {who} before merging; overrule only when they are "
            "unavailable, under time pressure or without consensus",
        )
    if entry.profile == "owner-shared":
        who = names(data.get("co_owners"), "the co-owners")
        return Decision("ask", f"{where}: merging needs consensus with {who}")
    if entry.profile == "maintainer":
        who = names(data.get("owner"), "the owner")
        return Decision(
            "ask",
            f"{where}: merges are not among your responsibilities; ask {who}",
        )
    if entry.profile == "developer":
        who = names(data.get("owner"), "the maintainers")
        return Decision("ask", f"{where}: the maintainers decide; ask {who}")
    return None


def state_file() -> Path:
    """Find the file that records unknown repositories already asked about.

    Returns:
        The path; its directory may not exist yet.
    """
    base = os.environ.get(STATE_ENV) or os.environ.get("CLAUDE_PLUGIN_DATA")
    if not base:
        xdg = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
        base = str(Path(xdg) / "lloping-llama")
    return Path(base) / "profile-gate-asked.json"


def first_ask(session: str, repo: str) -> bool:
    """Record that the gate asks about an unknown repository in a session.

    Args:
        session: The session ID; without one, every call counts as first.
        repo: The repository.

    Returns:
        Whether this is the first ask for the repository in the session.
    """
    if not session:
        return True
    path = state_file()
    try:
        asked = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(asked, dict):
            asked = {}
    except (OSError, ValueError):
        asked = {}
    repos = asked.pop(session, [])
    if not isinstance(repos, list):
        repos = []
    if repo in repos:
        asked[session] = repos
        return False
    asked[session] = [*repos, repo]
    while len(asked) > MAX_SESSIONS:
        asked.pop(next(iter(asked)))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", dir=path.parent, delete=False, encoding="utf-8", suffix=".tmp"
        ) as tmp:
            json.dump(asked, tmp)
        os.replace(tmp.name, path)
    except OSError:
        pass
    return True


def literal_git_denials(command: str) -> list[str]:
    """Find the denied git options of a line that the gate can't read as a whole.

    Where a command of the line makes the gate ask (its target can't be
    told), a denied option elsewhere in the line still denies: each git
    command written out literally, at the start of a simple command or after
    a keyword, a wrapper or assignments, is checked on its own.

    Args:
        command: The command line.

    Returns:
        The reasons of the denials, if any.
    """
    try:
        commands = simple_commands(tokenize(split_heredocs(command)[0]))
    except ValueError:
        return []
    denials: list[str] = []
    for words in commands:
        for j, word in enumerate(words):
            before = words[j - 1] if j else ""
            starts = not j or before in LITERAL_PREFIXES or assignment(before) is not None
            if starts and command_name(word) == "git":
                findings = git_findings(words[j:], None)
                denials += [f.reason for f in findings if f.verdict == "deny"]
    return denials


# Words that may start a command the guards check (#170): the hook's quick filter
GUARDED_NAMES = re.compile(r"\b(rm|find|xargs|kubectl|helm|oc|k3d|gh)\b")
# gh issue and pr commands that send a body file, and their options that take a value
GH_BODY_COMMANDS = frozenset({"create", "edit", "comment"})
GH_BODY_VALUE_OPTIONS = GH_PR_EDIT_VALUE_OPTIONS | {
    "-a",
    "--assignee",
    "-l",
    "--label",
    "-p",
    "--project",
    "-T",
    "--template",
    "-H",
    "--head",
    "-r",
    "--reviewer",
    "--recover",
    "--type",
}


def gh_body_files(words: Sequence[str]) -> tuple[str, list[str]]:
    """Find the body files of a gh write.

    Args:
        words: The words from ``gh`` on.

    Returns:
        The call (e.g. ``gh issue edit``) and the files that ``gh issue|pr
        create|edit|comment`` reads with ``--body-file`` (``-F``), or that
        ``gh api`` sends as ``-F body=@<file>`` (``--field``); no files for
        other commands.
    """
    try:
        head, rest = command_head(words)
    except GateError:
        return "gh", []
    what = " ".join(["gh", *head])
    if head[:1] in (["issue"], ["pr"]) and head[1:2] and head[1] in GH_BODY_COMMANDS:
        options, _ = split_cobra(rest, GH_BODY_VALUE_OPTIONS)
        return what, option_values(options, "-F", "--body-file")
    if head[:1] == ["api"]:
        options, _ = split_cobra(head[1:] + rest, GH_API_VALUE_OPTIONS)
        fields = [v.partition("=") for v in option_values(options, "-F", "--field")]
        return "gh api", [v[1:] for k, _, v in fields if k == "body" and v.startswith("@")]
    return what, []


def looks_up(words: Sequence[str]) -> bool:
    """Tell whether a simple command only looks names up (``command -v``).

    Args:
        words: The words of the command.

    Returns:
        Whether, after keywords and assignments, it is ``command -v`` or
        ``command -V``, which run nothing.
    """
    for i, word in enumerate(words):
        if word in KEYWORDS or assignment(word):
            continue
        return command_name(word) == "command" and words[i + 1 : i + 2] in (["-v"], ["-V"])
    return False


def guard_denials(command: str, cwd: Path | None, agent: bool) -> list[str]:
    """Check a command line against the guards of #170 (``profile_gate_guards``).

    The walk over the line stays here, because it needs the gate's shell
    reader (``tokenize``, ``command_items``, ``strip_wrappers``); the checks
    of single commands are in ``profile_gate_guards``, which imports nothing
    from the gate.

    Every simple command is checked with its wrappers and assignments taken
    off; a ``cd`` sets the directory of the commands after it, an ``export
    KUBECONFIG=...`` (or a ``source``, which may hold one) the kubeconfig.
    Commands in substitutions, ``bash -c`` strings and here-document bodies
    aren't read.

    Args:
        command: The command line.
        cwd: The working directory.
        agent: Whether a subagent runs the command (the hook input has an
            ``agent_id``); only then are cluster tools checked.

    Returns:
        The reasons of the denials, if any.
    """
    if not GUARDED_NAMES.search(command):
        return []
    try:
        tokens = tokenize(split_heredocs(command)[0])
    except ValueError:
        return []
    items = command_items(tokens)
    reasons: list[str] = []
    in_root = is_temp_root(cwd)
    exported = piped = False
    before = "\n"
    # What a subshell's cd and export change ends with it
    saved: list[tuple[Path | None, bool, bool]] = []
    for item in items:
        if isinstance(item, str):
            if item.startswith(COMMENT):
                continue
            if item not in PIPES - {"&"} and not (item == "\n" and before in ("|", "|&")):
                piped = False
            before = item
            continue
        if item == ["("]:
            saved.append((cwd, in_root, exported))
        elif item == [")"] and saved:
            cwd, in_root, exported = saved.pop()
        if not item or item[0] in ("(", ")", COMMENT):
            continue
        ctx = Context(cwd)
        if looks_up(item):
            continue
        words = strip_wrappers(list(item), ctx)
        if not words:
            continue
        name, args = command_name(words[0]), words[1:]
        if name in ("cd", "pushd"):
            target = [a for a in args if a not in ("-L", "-P", "--")][:1]
            cwd = change_dir(cwd, args)
            # cd $TMPDIR leaves cwd unknown (a variable); the word still tells
            in_root = (bool(target) and is_temp_root_word(target[0])) or is_temp_root(cwd)
        elif name == "popd":
            cwd, in_root = None, False
        elif name in ("export", "unset"):
            for arg in args:
                key, eq, value = arg.partition("=")
                if key == "KUBECONFIG":
                    exported = name == "export" and bool(eq and value)
        elif name in ("source", "."):
            # The file may export KUBECONFIG (an env file of the clone)
            exported = True
        reasons += filter(None, [temp_denial(name, args, in_root, piped, XARGS_INPUT, cwd)])
        piped = piped or any(shared_target(a, in_root, cwd) for a in args)
        if agent:
            inherited = exported and not ctx.env_unset and "KUBECONFIG" not in ctx.env
            prefixed = bool(ctx.env.get("KUBECONFIG")) or inherited
            reasons += filter(None, [kube_denial(name, args, prefixed)])
        if name == "gh":
            what, files = gh_body_files(words)
            # A process substitution (--body-file <(printf ...)) reads no file:
            # the reader drops "<(", so its first word looks like the path
            fed = {after for before, after in itertools.pairwise(tokens) if before == "<("}
            files = [f for f in files if f not in fed]
            reasons += filter(None, (body_file_denial(what, f, cwd, tokens) for f in files))
    return reasons


def evaluate(command: str, cwd: Path | None, session: str, config: Path) -> Decision | None:
    """Decide on a Bash command.

    Args:
        command: The command line.
        cwd: The working directory.
        session: The session ID.
        config: The path of ``profiles.yaml``.

    Returns:
        The strictest verdict over all gated actions, or None if the command
        has none or the profiles allow them all.
    """
    try:
        actions = actions_in(command, cwd)
        if not actions:
            return None
        profiles = load_profiles(config)
    except GateError as exc:
        denials = literal_git_denials(command)
        if denials:
            return Decision("deny", PREFIX + "; ".join(dict.fromkeys(denials)))
        return Decision("ask", PREFIX + str(exc))
    decisions: list[Decision] = []
    for action in actions:
        if isinstance(action, Denied):
            decisions.append(Decision("deny", PREFIX + action.reason))
            continue
        if isinstance(action, Asked):
            decisions.append(Decision("ask", PREFIX + action.reason))
            continue
        if action.force:
            # Never, whatever the profile: force pushes rewrite shared history
            decisions.append(
                Decision(
                    "deny",
                    f"{PREFIX}{action.what} to {', '.join(action.repos)} may overwrite "
                    "remote history (--force, -f, --force-with-lease, --mirror or "
                    "+refspec): never force-push; push a new branch, or merge the base "
                    "branch instead of rebasing a pushed one",
                )
            )
            continue
        if not action.repos:
            decisions.append(
                Decision("ask", f"{PREFIX}cannot tell which repository {action.what} targets")
            )
        for repo in action.repos:
            entry = profiles.lookup(repo)
            if entry is None and profiles.unknown == "deny":
                decisions.append(
                    Decision(
                        "deny",
                        f"{PREFIX}{repo} has no profile; record one in {profiles.path}",
                    )
                )
                continue
            if entry is None:
                if first_ask(session, repo):
                    decisions.append(
                        Decision(
                            "ask",
                            f"{PREFIX}{repo} has no profile; record one in "
                            f"{profiles.path}, then go on",
                        )
                    )
                branch = branch_decision(action, repo, session)
                if branch:
                    decisions.append(Decision(branch.verdict, PREFIX + branch.reason))
                continue
            decision = decide(action, repo, entry, profiles, actions)
            if decision is None or decision.verdict != "deny":
                # Every profile: never push to the default or a protected branch
                branch = branch_decision(action, repo, session)
                if branch and (decision is None or branch.verdict == "deny"):
                    decision = branch
                elif branch and decision:
                    decision = Decision("ask", f"{decision.reason}; {branch.reason}")
            if decision and entry.unknown_host:
                hint = (
                    " (for glab, name the host: a full URL in --repo, or GITLAB_HOST)"
                    if action.what.startswith("glab")
                    else ""
                )
                decision = Decision(
                    decision.verdict,
                    f"{decision.reason}; {entry.pattern} is an unknown host: record the "
                    f"repository in {profiles.path}{hint}",
                )
            if decision:
                decisions.append(Decision(decision.verdict, PREFIX + decision.reason))
    if not decisions:
        return None
    verdict: Verdict = "deny" if any(d.verdict == "deny" for d in decisions) else "ask"
    reasons = dict.fromkeys(d.reason for d in decisions if d.verdict == verdict)
    return Decision(verdict, "; ".join(reasons))


def main(stdin: str, environ: Mapping[str, str]) -> str:
    """Run the hook.

    Args:
        stdin: The hook input (JSON).
        environ: The environment.

    Returns:
        The hook output (JSON), or an empty string for no objection.
    """
    config = environ.get(CONFIG_ENV)
    if not config:
        return ""
    try:
        payload = json.loads(stdin)
        if payload.get("tool_name") != "Bash":
            return ""
        command = payload.get("tool_input", {}).get("command", "")
        if not isinstance(command, str):
            return ""
        cwd = Path(payload.get("cwd") or os.getcwd())
        try:
            denials = guard_denials(command, cwd, bool(payload.get("agent_id")))
        except Exception:  # noqa: BLE001 - a guard's failure must never ask: no guard decision
            denials = []
        if denials:
            decision: Decision | None = Decision("deny", PREFIX + "; ".join(dict.fromkeys(denials)))
        elif not may_gate(command):
            return ""
        else:
            session = str(payload.get("session_id") or "")
            decision = evaluate(command, cwd, session, Path(config).expanduser())
    except Exception as exc:  # noqa: BLE001 - any failure must end in "ask", never in a crash
        decision = Decision("ask", f"{PREFIX}internal error: {exc!r}")
    if decision is None:
        return ""
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": decision.verdict,
                "permissionDecisionReason": decision.reason,
            }
        }
    )


if __name__ == "__main__":  # pragma: no cover - run by test_profile_gate_wrapper.py
    # Exit with an error, which makes the wrapper ask, rather than run into the
    # hook's timeout. faulthandler's timer also stops a slow regular expression
    if seconds := float(os.environ.get("PROFILE_GATE_SECONDS") or 0):
        faulthandler.dump_traceback_later(seconds, exit=True)
    sys.stdout.write(main(sys.stdin.read(), os.environ))
