"""Checks of GitHub Actions workflow files and their gate job."""

from __future__ import annotations

import re
from typing import Any

from repo_policy.checks.base import (
    Context,
    _fmt,
    _join,
    _load_yaml,
)
from repo_policy.spec import Item


def check_workflow(ctx: Context, item: Item) -> list[str]:
    """Check a workflow file: name, ``paths`` filters, job IDs and the gate job.

    Args:
        ctx: The repository context.
        item: The item; ``check.path`` with optional ``name``,
            ``forbid_paths_filters``, ``job_id_pattern`` (full match) and
            ``gate`` (``job_id``, ``name``, ``if``, ``action`` without
            ``@ref``; the gate must need every other job).

    Returns:
        The gaps.
    """
    params = item.check
    path = params["path"]
    text = ctx.files.read(path)
    if text is None:
        return [f"`{path}` missing"]
    data = _load_yaml(text)
    if not isinstance(data, dict):
        return [f"`{path}`: invalid YAML"]
    gaps = []
    if "name" in params and data.get("name") != params["name"]:
        gaps.append(f"workflow name {_fmt(data.get('name'))} (want {_fmt(params['name'])})")
    # YAML 1.1 reads the key `on` as the boolean true
    triggers = data.get("on", data.get(True))
    if params.get("forbid_paths_filters") and isinstance(triggers, dict):
        filtered = sorted(
            event
            for event, options in triggers.items()
            if isinstance(options, dict) and {"paths", "paths-ignore"} & set(options)
        )
        if filtered:
            gaps.append(f"`paths` filters on {_join(filtered)} (want none)")
    jobs = data.get("jobs")
    jobs = jobs if isinstance(jobs, dict) else {}
    if "job_id_pattern" in params:
        pattern = re.compile(params["job_id_pattern"])
        bad = [str(job) for job in jobs if not pattern.fullmatch(str(job))]
        if bad:
            gaps.append(f"job IDs not matching `{pattern.pattern}`: {_join(bad)}")
    if "gate" in params:
        gate_params = params["gate"]
        gate = jobs.get(gate_params["job_id"])
        if not isinstance(gate, dict):
            gaps.append(f"gate job `{gate_params['job_id']}` missing")
        else:
            gaps += _gate_gaps(gate, gate_params, [str(job) for job in jobs])
    return gaps


def _gate_gaps(gate: dict[str, Any], want: dict[str, str], job_ids: list[str]) -> list[str]:
    """Check the gate job of a workflow.

    Args:
        gate: The gate job.
        want: ``job_id`` and optional ``name``, ``if`` and ``action``.
        job_ids: The IDs of all jobs of the workflow.

    Returns:
        The gaps.
    """
    gaps = []
    if "name" in want and gate.get("name") != want["name"]:
        gaps.append(f"gate name {_fmt(gate.get('name'))} (want {_fmt(want['name'])})")
    if "if" in want:
        condition = str(gate.get("if", "")).strip()
        if condition.startswith("${{") and condition.endswith("}}"):
            condition = condition[3:-2].strip()
        if condition != want["if"]:
            gaps.append(f"gate `if` {_fmt(gate.get('if'))} (want {_fmt(want['if'])})")
    needs = gate.get("needs") or []
    needs = [needs] if isinstance(needs, str) else list(needs)
    not_needed = [job for job in job_ids if job != want["job_id"] and job not in needs]
    if not_needed:
        gaps.append(f"gate doesn't need {_join(not_needed)}")
    if "action" in want:
        uses = [
            str(step.get("uses", "")).split("@")[0]
            for step in gate.get("steps") or []
            if isinstance(step, dict)
        ]
        if want["action"] not in uses:
            gaps.append(
                f"gate uses {_join(u for u in uses if u) or 'no action'} (want `{want['action']}`)"
            )
    return gaps
