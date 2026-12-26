---
id: K-BULK
title: Scripts that report, then apply
applies_to:
  paths: ["**/scripts/*.sh", "**/scripts/*.fish", "**/scripts/*.py"]
  artefacts: [bulk-change]
---

For scripts that change several things and can show the changes first (bulk edits, syncs, sweeps):

- A dry run is the default; only `--apply` changes anything. An unknown argument is an error.
- The dry run prints `would change` per item. `--apply` prints `changed`, with the result (e.g. the
  new value or URL), only after the change succeeded. What was already right is reported as such.
- A failed change is printed with its error, and the script exits non-zero, whether it stops there
  or goes on with the rest. A last line counts changed, already done and failed items.
- Tests cover the dry run (changes nothing), a change, a re-run, and a failed change with its exit
  status.

The `align-repo` skill's `scripts/bulk-template.sh` is a skeleton that does this.

Check: the messages, exit statuses and tests above; no path prints `changed` for a dry run or a
failed change. Other scripts are out of scope.

Source: a reviewed learning (2026-11) about an `--apply` run whose output didn't say what it changed.
