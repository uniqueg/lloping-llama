"""What the sweeper keeps, and the to-dos it hands to the user.

The sweeper never asks and never deletes a directory without git. What it
keeps goes into ``<root>/.ledger/kept.txt`` with size, age and reason, so
that the user can see where the disk went. Two cases become to-dos (via a
``todo-store`` compatible command, see :attr:`Config.todo`):

- **review**: directories without git untouched for
  :data:`config.NOGIT_REVIEW_AFTER`, and paths that another user's files
  keep from being deleted; at most every :data:`config.TODO_INTERVAL`, and
  only when the list names a path the previous review to-do did not name;
- **disk**: disk usage after the deletions above :data:`config.DISK_TODO`,
  with the largest kept dirs and why they are kept; at most every
  :data:`config.TODO_DISK_INTERVAL` if that list changed, else every
  :data:`config.TODO_INTERVAL`.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from agent_sweeper import config
from agent_sweeper.rules import NOGIT_REASON, Action, World, fmt_age

GB = 1024**3
#: Kept dirs listed in the summary and in the disk to-do.
TOP_KEPT = 15
#: Why directories without git are kept, as the report says it.
NOGIT_WHY = "no git repository: never deleted automatically"


@dataclass(frozen=True)
class Kept:
    """A clone directory that the sweep keeps.

    Attributes:
        name: Directory name.
        path: Absolute path.
        size: Bytes left after this sweep's build output deletions.
        idle: Seconds since the last change outside build outputs.
        reason: Why it is kept.
        nogit: Whether it is a directory without git.
    """

    name: str
    path: str
    size: int
    idle: float
    reason: str
    nogit: bool


def kept_dirs(
    world: World,
    actions: list[Action],
    deleted: set[str] | None = None,
    freed_targets: set[str] | None = None,
) -> list[Kept]:
    """List the clone directories that a sweep keeps.

    Args:
        world: Facts of the sweep.
        actions: Planned actions.
        deleted: Clones that are gone after a real run (deleted, or moved
            to the trash and stopped there); None takes the planned
            deletions (dry run).
        freed_targets: Build outputs that were deleted (after a real run);
            None takes the planned deletions (dry run).

    Returns:
        Kept directories, largest first.
    """
    if deleted is None:
        deleted = {a.clone for a in actions if a.kind == "delete-clone"}
    freed: dict[str, int] = {}
    reasons: dict[str, str] = {}
    for a in actions:
        if a.kind == "delete-build-output" and (freed_targets is None or a.target in freed_targets):
            freed[a.clone] = freed.get(a.clone, 0) + a.bytes
        elif a.kind in ("skip", "delete-clone") and a.clone not in reasons:
            reasons[a.clone] = a.reason if a.kind == "skip" else f"deletion skipped: {a.reason}"
    kept = []
    for clone in world.clones:
        if clone.name in deleted:
            continue
        nogit = clone.kind == "nogit"
        reason = reasons.get(clone.name, "")
        if nogit and reason == NOGIT_REASON:
            reason = NOGIT_WHY + ("; holds secret-like files" if clone.secret_like else "")
        kept.append(
            Kept(
                clone.name,
                clone.path,
                max(clone.size - freed.get(clone.name, 0), 0),
                world.now - clone.last_change,
                reason,
                nogit,
            )
        )
    return sorted(kept, key=lambda k: (-k.size, k.name))


def stale_nogit(kept: list[Kept]) -> list[Kept]:
    """Select the directories without git that wait for the user's review.

    Args:
        kept: Kept directories.

    Returns:
        Those without git untouched for :data:`config.NOGIT_REVIEW_AFTER`.
    """
    return [k for k in kept if k.nogit and k.idle >= config.NOGIT_REVIEW_AFTER]


def table(kept: list[Kept]) -> str:
    """Render kept directories as a fixed-width table.

    Args:
        kept: Kept directories.

    Returns:
        One line per directory under a header.
    """
    lines = [f"{'GB':>7}  {'idle':>7}  {'path':<60} why kept"]
    for k in kept:
        lines.append(f"{k.size / GB:>7.2f}  {fmt_age(k.idle):>7}  {k.path:<60} {k.reason}")
    return "\n".join(lines) + "\n"


def kept_report(world: World, kept: list[Kept]) -> str:
    """Render the full report of kept directories (``kept.txt``).

    Args:
        world: Facts of the sweep.
        kept: Kept directories.

    Returns:
        The report text.
    """
    when = dt.datetime.fromtimestamp(world.now).strftime("%Y-%m-%d %H:%M")
    total = sum(k.size for k in kept)
    stale = stale_nogit(kept)
    head = [
        f"Kept by the agent sweeper at {when}: {len(kept)} dirs, {total / GB:.1f} GB; "
        f"disk {world.disk_pct:.0f}%",
        f"Directories without git are never deleted automatically; {len(stale)} of them are "
        f"untouched for {fmt_age(config.NOGIT_REVIEW_AFTER)} or more and wait for review by hand.",
        "",
    ]
    return "\n".join(head) + table(kept)


def _last(state: dict[str, Any], key: str) -> dict[str, Any]:
    """Return the record of the last to-do of one kind.

    Args:
        state: The sweeper's state.
        key: ``review`` or ``disk``.

    Returns:
        ``{"at": time, "paths": [...]}`` or an empty record.
    """
    todos = state.get("todos")
    record = todos.get(key) if isinstance(todos, dict) else None
    return record if isinstance(record, dict) else {}


def _due(record: dict[str, Any], now: float, interval: float) -> bool:
    """Tell whether the interval since the last to-do of a kind has passed.

    Args:
        record: Record of the last to-do (see :func:`_last`).
        now: Time of the sweep.
        interval: Minimum time between two such to-dos.

    Returns:
        True if there was none, or it is older than ``interval``.
    """
    at = record.get("at")
    return not isinstance(at, (int, float)) or now - at >= interval


def review_todo(
    world: World,
    stale: list[Kept],
    foreign: list[str],
    state: dict[str, Any],
    command: str,
    project: str,
) -> Action | None:
    """Plan the review to-do for directories the sweeper never deletes.

    Args:
        world: Facts of the sweep.
        stale: Directories without git that wait for review.
        foreign: Paths that another user's files keep from being deleted.
        state: The sweeper's state (last to-dos).
        command: The to-do command.
        project: Project key of the to-do.

    Returns:
        A ``todo`` action, or None if nothing new is due.
    """
    paths = [k.path for k in stale] + foreign
    record = _last(state, "review")
    seen = set(record.get("paths") or [])
    if not paths or set(paths) <= seen or not _due(record, world.now, config.TODO_INTERVAL):
        return None
    day = dt.datetime.fromtimestamp(world.now).strftime("%Y%m%d")
    size = sum(k.size for k in stale)
    parts = []
    if stale:
        parts.append(
            f"## Directories without git, untouched for {fmt_age(config.NOGIT_REVIEW_AFTER)} "
            f"or more ({size / GB:.1f} GB)\n\n```text\n{table(stale)}```\n"
        )
    if foreign:
        lines = "\n".join(foreign)
        parts.append(
            "## Paths with another user's files (e.g. written as root by a container)\n\n"
            f"The sweeper cannot delete them; remove them with sudo.\n\n```text\n{lines}\n```\n"
        )
    details = (
        "The agent sweeper never deletes directories without git (they may hold data), nor "
        "files that another user owns. These are kept in the agent clone root; delete what "
        "you no longer need by hand. The full list of kept dirs is in "
        "`.ledger/kept.txt` of the clone root.\n"
    )
    return Action(
        "todo",
        "",
        command,
        f"{len(paths)} dirs to review by hand",
        0,
        {
            "key": "review",
            "id": f"agent-sweep-review-{day}",
            "project": project,
            "title": f"Review {len(paths)} dirs the agent sweeper keeps",
            "why": "The sweeper never deletes directories without git or another user's "
            f"files; together they take {size / GB:.1f} GB or more.",
            "time": "15 min",
            "unblocks": "free disk space",
            "details": details,
            "text": "\n".join(parts),
            "read": "Read the list.",
            "do": "Delete what you no longer need; keep the rest.",
            "paths": paths,
        },
    )


def disk_todo(
    world: World, kept: list[Kept], state: dict[str, Any], command: str, project: str
) -> Action | None:
    """Plan the to-do for a nearly full disk.

    Args:
        world: Facts of the sweep.
        kept: Kept directories, largest first.
        state: The sweeper's state (last to-dos).
        command: The to-do command.
        project: Project key of the to-do.

    Returns:
        A ``todo`` action, or None if the disk is not that full or one was
        added within the last day, or within the last week with the same
        largest dirs.
    """
    if world.disk_pct <= config.DISK_TODO:
        return None
    top = kept[:TOP_KEPT]
    record = _last(state, "disk")
    same = set(record.get("paths") or []) == {k.path for k in top}
    if not _due(record, world.now, config.TODO_INTERVAL if same else config.TODO_DISK_INTERVAL):
        return None
    day = dt.datetime.fromtimestamp(world.now).strftime("%Y%m%d")
    total = sum(k.size for k in kept)
    return Action(
        "todo",
        "",
        command,
        f"disk at {world.disk_pct:.0f}%",
        0,
        {
            "key": "disk",
            "id": f"agent-sweep-disk-{day}",
            "project": project,
            "title": f"Free disk space: disk at {world.disk_pct:.0f}%",
            "why": f"The disk is {world.disk_pct:.0f}% full; the agent sweeper keeps "
            f"{total / GB:.1f} GB of clones it may not delete on its own.",
            "time": "15 min",
            "unblocks": "free disk space",
            "details": (
                f"The disk is over {config.DISK_TODO:.0f}% full after a sweep. The read step "
                "lists the largest dirs the sweeper keeps and why; the full list is in "
                "`.ledger/kept.txt` of the agent clone root. Unpin, finish or delete what is no "
                "longer needed.\n"
            ),
            "text": f"```text\n{table(top)}```\n",
            "read": "Read the largest kept dirs.",
            "do": "Free space: delete or finish what is no longer needed.",
            "paths": [k.path for k in top],
        },
    )


def todo_actions(
    world: World,
    kept: list[Kept],
    foreign: list[str],
    state: dict[str, Any],
    command: str | None,
    project: str,
) -> list[Action]:
    """Plan the sweeper's to-dos for the user.

    Args:
        world: Facts of the sweep.
        kept: Kept directories, largest first.
        foreign: Paths that another user's files keep from being deleted.
        state: The sweeper's state (last to-dos).
        command: The to-do command; None plans none.
        project: Project key of the to-dos.

    Returns:
        Zero to two ``todo`` actions.
    """
    if not command:
        return []
    planned = [
        review_todo(world, stale_nogit(kept), foreign, state, command, project),
        disk_todo(world, kept, state, command, project),
    ]
    return [a for a in planned if a is not None]
