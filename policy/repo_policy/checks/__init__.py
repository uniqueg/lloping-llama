"""The check types: one function per type, registered in :data:`CHECKS`.

A check gets the context of one repository and the item, and returns its gaps
as one line each; an empty list means the item is met. A check raises
:class:`NotChecked` when it can't decide (missing data, a spec reference that
can't be read); a :class:`~repo_policy.gh.GhError` from a request also counts
as not checked. Every check only reads.
"""

from __future__ import annotations

from repo_policy.checks.base import Check, Context, NotChecked, subset_mismatches
from repo_policy.checks.branches import check_branches, check_rulesets
from repo_policy.checks.confirmed import check_confirmed
from repo_policy.checks.contents import check_dependabot, check_dockerignore, check_file
from repo_policy.checks.environments import check_environments, check_names_present
from repo_policy.checks.external import check_external
from repo_policy.checks.labels import check_issue_labels, check_labels
from repo_policy.checks.release import check_first_release, check_release_readiness
from repo_policy.checks.repository import (
    check_community_profile,
    check_endpoint,
    check_repo_settings,
)
from repo_policy.checks.workflows import check_workflow

__all__ = [
    "CHECKS",
    "FILE_CHECKS",
    "Check",
    "Context",
    "NotChecked",
    "check_branches",
    "check_community_profile",
    "check_confirmed",
    "check_dependabot",
    "check_dockerignore",
    "check_endpoint",
    "check_environments",
    "check_external",
    "check_file",
    "check_first_release",
    "check_issue_labels",
    "check_labels",
    "check_names_present",
    "check_release_readiness",
    "check_repo_settings",
    "check_rulesets",
    "check_workflow",
    "subset_mismatches",
]

#: The check types, by name. Checks that read only files run at tier ``files``
#: from a clone; the others need the API.
CHECKS: dict[str, Check] = {
    "repo_settings": check_repo_settings,
    "endpoint": check_endpoint,
    "branches": check_branches,
    "rulesets": check_rulesets,
    "environments": check_environments,
    "names_present": check_names_present,
    "labels": check_labels,
    "issue_labels": check_issue_labels,
    "file": check_file,
    "workflow": check_workflow,
    "dependabot": check_dependabot,
    "dockerignore": check_dockerignore,
    "community_profile": check_community_profile,
    "external": check_external,
    "confirmed": check_confirmed,
    # Only for built-in items; the schema doesn't offer them to specs
    "release_readiness": check_release_readiness,
    "first_release": check_first_release,
}

#: Check types that read only the repository's files (and the spec).
FILE_CHECKS = frozenset({"file", "workflow", "dependabot", "dockerignore", "confirmed"})
