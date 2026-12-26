"""Command line: ``repo-policy validate|check|plan|status-diff``.

Exit status: 0 nothing in scope failed; 1 gaps (including expired
exceptions); 2 invalid spec, results file or arguments; 3 something in scope
not checked (and no gaps).
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from repo_policy.decisions import load_decisions
from repo_policy.engine import GATES, Engine
from repo_policy.files import changed_paths
from repo_policy.gh import Fetcher, Gh, GhError, http_get_json
from repo_policy.plan import ResultsError, check_format, render_plan
from repo_policy.report import render_github, render_markdown
from repo_policy.spec import TIERS, SpecError, load
from repo_policy.status_diff import count_gaps, diff, render, spec_at


def _parser() -> argparse.ArgumentParser:
    """Build the argument parser.

    Returns:
        The parser.
    """
    parser = argparse.ArgumentParser(
        prog="repo-policy",
        description="Check GitHub repositories against an org's repository policy (read-only).",
    )
    parser.add_argument(
        "--date",
        type=datetime.date.fromisoformat,
        default=None,
        help="the date of the run, YYYY-MM-DD (default: today)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", help="validate a spec")
    validate.add_argument("--spec", required=True, help="spec file or gh:OWNER/REPO/PATH@REF")

    check = sub.add_parser("check", help="check repositories against a spec")
    check.add_argument("--spec", required=True, help="spec file or gh:OWNER/REPO/PATH@REF")
    check.add_argument(
        "--repo", action="append", default=[], help="check only this repository (repeatable)"
    )
    check.add_argument("--gate", choices=GATES, default="align", help="which items (default align)")
    check.add_argument(
        "--tier", choices=TIERS, default="public", help="highest tier to read (default public)"
    )
    check.add_argument("--clone", type=Path, help="local clone of the one --repo, for file checks")
    check.add_argument(
        "--paths-from",
        metavar="BASE",
        help="only items whose paths the clone changed against BASE (needs --clone)",
    )
    check.add_argument(
        "--decisions",
        metavar="gh:OWNER/REPO/PATH",
        help="the owner's decision records, read from the default branch; without them no "
        "exception counts",
    )
    check.add_argument("--format", choices=("md", "json", "github"), default="md")
    check.add_argument(
        "--public-only",
        action="store_true",
        help="leave out private items and non-public repositories (count them only); "
        "implied by --format github",
    )
    check.add_argument("--out", type=Path, help="output file (default: standard output)")

    plan = sub.add_parser("plan", help="instruction-set skeleton of one repository")
    plan.add_argument("--repo", required=True, help="the repository")
    plan.add_argument("--results", type=Path, required=True, help="output of check --format json")
    plan.add_argument("--out", type=Path, help="output file (default: standard output)")

    status = sub.add_parser("status-diff", help="what a spec change requires, against a git ref")
    status.add_argument("--spec", type=Path, required=True, help="spec file in a git working tree")
    status.add_argument("--base", required=True, help="the base ref, e.g. origin/main")
    status.add_argument(
        "--gaps",
        action="store_true",
        help="also count the newly required items that are gaps now (public items only; "
        "reads the repositories)",
    )
    status.add_argument(
        "--tier",
        choices=TIERS[TIERS.index("public") :],  # not files: there is no clone
        default=None,
        help="highest tier to read for --gaps (default public)",
    )
    status.add_argument("--format", choices=("md", "json"), default="md")
    status.add_argument("--out", type=Path, help="output file (default: standard output)")
    return parser


def _write(text: str, out: Path | None) -> None:
    """Write output to a file or to standard output.

    Args:
        text: The output.
        out: The file, or ``None`` for standard output.
    """
    if out is None:
        sys.stdout.write(text)
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")


def _validate(args: argparse.Namespace, gh: Gh, today: datetime.date) -> int:
    """Run ``validate``.

    Args:
        args: The parsed arguments.
        gh: The API client.
        today: The date of the run.

    Returns:
        The exit status.
    """
    spec = load(args.spec, gh, today)
    for warning in spec.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print(f"{args.spec}: valid ({len(spec.items)} items, {len(spec.repos)} repositories)")
    return 0


def _check(args: argparse.Namespace, gh: Gh, today: datetime.date, fetch: Fetcher) -> int:
    """Run ``check``.

    Args:
        args: The parsed arguments.
        gh: The API client.
        today: The date of the run.
        fetch: The reader of public HTTPS APIs.

    Returns:
        The exit status.
    """
    if args.clone is not None and len(args.repo) != 1:
        print("error: --clone needs exactly one --repo", file=sys.stderr)
        return 2
    if args.paths_from and args.clone is None:
        print("error: --paths-from needs --clone", file=sys.stderr)
        return 2
    if args.tier == "files" and args.clone is None:
        print("error: --tier files reads a clone: pass --clone and --repo", file=sys.stderr)
        return 2
    spec = load(args.spec, gh, today)
    changed = changed_paths(args.clone, args.paths_from) if args.paths_from else None
    if args.decisions and spec.decisions and args.decisions != spec.decisions:
        print(f"error: the spec reads decisions from {spec.decisions} only", file=sys.stderr)
        return 2
    decisions = load_decisions(args.decisions, gh, today) if args.decisions else None
    engine = Engine(
        spec, gh, today, tier=args.tier, gate=args.gate, fetch=fetch, decisions=decisions
    )
    run = engine.run(args.repo, clone=args.clone, changed=changed)
    # Annotations land in Actions logs, which may be public
    data = run.to_json(public_only=args.public_only or args.format == "github")
    if args.format == "json":
        text = json.dumps(data, indent=2) + "\n"
    elif args.format == "github":
        text = render_github(data)
    else:
        text = render_markdown(data)
    _write(text, args.out)
    return run.exit_code()


def _plan(args: argparse.Namespace) -> int:
    """Run ``plan``.

    Args:
        args: The parsed arguments.

    Returns:
        The exit status.
    """
    try:
        data = check_format(json.loads(args.results.read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        raise ResultsError(f"{args.results}: {error}") from error
    _write(render_plan(data, args.repo), args.out)
    return 0


def _status_diff(args: argparse.Namespace, gh: Gh, today: datetime.date, fetch: Fetcher) -> int:
    """Run ``status-diff``.

    Args:
        args: The parsed arguments.
        gh: The API client.
        today: The date of the run.
        fetch: The reader of public HTTPS APIs.

    Returns:
        The exit status.
    """
    if args.tier is not None and not args.gaps:
        print("error: --tier needs --gaps", file=sys.stderr)
        return 2
    new = load(str(args.spec), gh, today)
    old = spec_at(args.spec, args.base, today)
    changes = diff(old, new)
    if args.gaps:
        changes = count_gaps(changes, new, gh, today, tier=args.tier or "public", fetch=fetch)
    if args.format == "json":
        text = json.dumps(changes, indent=2) + "\n"
    else:
        text = render(changes, args.base, counted=args.gaps)
    _write(text, args.out)
    return 0


def main(
    argv: Sequence[str] | None = None,
    gh: Gh | None = None,
    fetch: Fetcher = http_get_json,
) -> int:
    """Run the command line.

    Args:
        argv: The arguments (default: ``sys.argv[1:]``).
        gh: The API client (default: one that runs ``gh``).
        fetch: The reader of public HTTPS APIs.

    Returns:
        The exit status.
    """
    args = _parser().parse_args(argv)
    client = gh or Gh()
    today = args.date or datetime.date.today()
    try:
        if args.command == "validate":
            return _validate(args, client, today)
        if args.command == "check":
            return _check(args, client, today, fetch)
        if args.command == "plan":
            return _plan(args)
        return _status_diff(args, client, today, fetch)
    except SpecError as error:
        for problem in error.problems:
            print(f"error: {problem}", file=sys.stderr)
        return 2
    except (ResultsError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except GhError as error:
        # Listing the org's repositories failed: nothing was checked
        print(f"error: {error}", file=sys.stderr)
        return 3
