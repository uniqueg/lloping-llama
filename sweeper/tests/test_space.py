"""Tests of issue #175: free space from finished clones.

Pins expire, more regenerable dirs go, kept dirs are reported with size,
age and reason, directories without git and another user's files become
a review to-do, and a nearly full disk becomes a to-do.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_sweeper import config, execute, facts, ledger, report, rules, sweep
from agent_sweeper.config import Config, is_build_output
from agent_sweeper.execute import Executor, Outcome
from agent_sweeper.ledger import Entry, Ledger
from agent_sweeper.rules import Action, BuildOutput, CloneFacts, GitFacts, World
from agent_sweeper.util import ForeignFilesError, Result

from .conftest import FakeRunner, age

NOW = 1_000_000_000.0
H = config.HOUR
D = config.DAY
OK = Result(0, "", "")
GB = 1024**3


def facts_of(name: str = "c", idle: float = 3 * H, **kw: Any) -> CloneFacts:
    """Return clone facts of a clean, pushed clone.

    Args:
        name: Clone name.
        idle: Seconds since the last change.
        **kw: Overrides.

    Returns:
        Clone facts.
    """
    base: dict[str, Any] = {
        "name": name,
        "path": f"/r/{name}",
        "kind": "git",
        "last_change": NOW - idle,
        "size": 100,
        "git": GitFacts(dirty=False, stash=False, unpushed=0),
    }
    base.update(kw)
    return CloneFacts(**base)


def pinned(name: str = "c", pinned_at: float | None = None, **kw: Any) -> Entry:
    """Return a pinned ledger entry.

    Args:
        name: Clone name.
        pinned_at: Time of the pin.
        **kw: Overrides.

    Returns:
        The entry.
    """
    base: dict[str, Any] = {
        "id": name,
        "clone": name,
        "clone_path": f"/r/{name}",
        "created": NOW - 30 * D,
        "updated": NOW - 30 * D,
        "pinned": True,
        "pinned_at": pinned_at,
    }
    base.update(kw)
    return Entry(**base)


class TestPinExpiry:
    """Item 1: a pin older than 7 days on an unchanged clone is released."""

    def test_expired_pin_releases_and_deletes(self) -> None:
        """A finished clone with an old pin goes, after the pin's release."""
        entry = pinned(pinned_at=NOW - 8 * D, state="merged")
        clone = facts_of(idle=8 * D, ledger=entry)
        actions = rules.plan_clone(clone, World(now=NOW, clones=[clone]))
        assert [a.kind for a in actions if a.kind != "skip"] == [
            "release-pin",
            "delete-clone",
            "set-state",
        ]
        assert actions[0].extra == {"pinned_at": NOW - 8 * D, "updated": NOW - 30 * D}
        assert actions[1].extra["after_pin_release"] is True

    @pytest.mark.parametrize(
        ("pinned_at", "idle"),
        [(NOW - 2 * D, 8 * D), (NOW - 8 * D, 1 * D)],
        ids=["young-pin", "recent-change"],
    )
    def test_pin_holds(self, pinned_at: float, idle: float) -> None:
        """A young pin, or a clone changed within 7 days, stays pinned.

        Args:
            pinned_at: Time of the pin.
            idle: Seconds since the clone's last change.
        """
        clone = facts_of(idle=idle, ledger=pinned(pinned_at=pinned_at, state="merged"))
        assert not rules.pin_expired(clone, NOW)
        assert rules.clone_verdict(clone, NOW) == ("keep", "pinned in ledger")
        kinds = [a.kind for a in rules.plan_clone(clone, World(now=NOW, clones=[clone]))]
        assert "release-pin" not in kinds

    def test_legacy_pin_uses_updated(self) -> None:
        """Pins made before ``pinned_at`` existed age from ``updated``."""
        old = facts_of(idle=10 * D, ledger=pinned(updated=NOW - 10 * D))
        young = facts_of(idle=10 * D, ledger=pinned(updated=NOW - 1 * D))
        assert rules.pin_expired(old, NOW)
        assert not rules.pin_expired(young, NOW)
        assert not rules.pin_expired(facts_of(), NOW)

    def test_build_output_activity_keeps_pin(self) -> None:
        """Writes inside build outputs (tests, installs) keep the pin."""
        out = BuildOutput("/r/c/.venv", 1, NOW - 10 * D, newest=NOW - 1 * D)
        clone = facts_of(idle=10 * D, ledger=pinned(pinned_at=NOW - 10 * D), build_outputs=[out])
        assert not rules.pin_expired(clone, NOW)

    def test_release_in_ledger(self, root: Path) -> None:
        """The executor releases the pin and records it, without activity.

        Args:
            root: Clone root.
        """
        (root / "c").mkdir()
        led = Ledger(root)
        led.save(pinned(pinned_at=5.0, updated=6.0, clone_path=str(root / "c")))
        executor = Executor(Config(root=root, notify=None, todo=None), lambda p: False)
        act = Action("release-pin", "c", str(root / "c"), "pin expired",
                     extra={"pinned_at": 5.0, "updated": 6.0})  # fmt: skip
        assert executor.execute([act])[0].status == "done"
        entry = led.load("c")
        assert entry is not None and not entry.pinned and entry.pinned_at is None
        assert entry.updated == 6.0
        assert entry.history[-1]["pin"] == "released"
        assert executor.released == {"c"}
        # A second release finds it unpinned.
        assert executor.execute([act])[0].detail == "already unpinned"

    def test_release_skipped_when_renewed(self, root: Path) -> None:
        """A pin renewed after planning stays, and the deletion waits.

        Args:
            root: Clone root.
        """
        (root / "c").mkdir()
        Ledger(root).save(pinned(pinned_at=50.0, updated=50.0))
        executor = Executor(Config(root=root, notify=None, todo=None), lambda p: False)
        release = Action("release-pin", "c", str(root / "c"), "x",
                         extra={"pinned_at": 5.0, "updated": 6.0})  # fmt: skip
        delete = Action("delete-clone", "c", str(root / "c"), "x",
                        extra={"after_pin_release": True})  # fmt: skip
        gone = Action("release-pin", "gone", str(root / "gone"), "x", extra={})
        outs = executor.execute([release, delete, gone])
        assert [(o.status, o.detail) for o in outs] == [
            ("skipped", "entry changed since planning"),
            ("skipped", "pin not released"),
            ("skipped", "no ledger entry"),
        ]
        assert (root / "c").is_dir()

    def test_ledger_pin_records_time(self, root: Path) -> None:
        """``agent-ledger pin`` records the pin time; ``--off`` clears it.

        Args:
            root: Clone root.
        """
        (root / "c").mkdir()
        assert ledger.main(["--root", str(root), "pin", "c"]) == 0
        entry = Ledger(root).load("c")
        assert entry is not None and entry.pinned_at is not None
        assert ledger.main(["--root", str(root), "pin", "c", "--off"]) == 0
        entry = Ledger(root).load("c")
        assert entry is not None and entry.pinned_at is None

    @pytest.mark.parametrize("bad", ["yesterday", True])
    def test_pinned_at_validated(self, bad: object) -> None:
        """A ``pinned_at`` that is not a number makes the entry unreadable.

        Args:
            bad: Invalid value.
        """
        with pytest.raises(TypeError, match="pinned_at"):
            Entry.from_dict({"id": "c", "clone": "c", "pinned_at": bad})


class TestRegenerable:
    """Item 2: regenerable dirs go in every idle clone, pinned or not."""

    def test_names(self) -> None:
        """``venv`` (ambiguous) and ``__pycache__`` count as build outputs."""
        assert is_build_output("venv") and not is_build_output("venv", git=False)
        assert is_build_output("__pycache__") and is_build_output("__pycache__", git=False)

    def test_pinned_clone_loses_build_outputs(self) -> None:
        """A pinned clone keeps its dir, but idle build outputs go."""
        idle = config.BUILD_IDLE + H
        out = BuildOutput("/r/c/.cache", 7, NOW - idle)
        clone = facts_of(idle=idle, ledger=pinned(pinned_at=NOW - H, updated=NOW - idle),
                         build_outputs=[out])  # fmt: skip
        actions = rules.plan_clone(clone, World(now=NOW, clones=[clone]))
        assert [a.kind for a in actions if a.kind != "skip"] == ["delete-build-output"]

    def test_nogit_venv_named_venv(self, tmp_path: Path) -> None:
        """Without git, a venv named ``venv`` is a build output; others are not.

        Args:
            tmp_path: Temporary directory.
        """
        for name in ("venv", "env"):
            (tmp_path / name).mkdir()
            (tmp_path / name / "pyvenv.cfg").write_text("home = /usr\n")
        (tmp_path / "pkg" / "__pycache__").mkdir(parents=True)
        tree = facts.scan_tree(tmp_path, False)
        assert sorted(p for p, _ in tree.outputs) == [
            str(tmp_path / "pkg" / "__pycache__"),
            str(tmp_path / "venv"),
        ]

    def test_pre_commit_cache_is_no_nested_repo(self, make_clone: Callable[[str], Path]) -> None:
        """pre-commit's hook repositories in ``.cache`` don't keep the cache.

        Regression test (#175): they marked the cache as holding a git
        repository, which kept the cache and the whole clone.

        Args:
            make_clone: Clone factory.
        """
        clone = make_clone("c")
        (clone / ".cache" / "pre-commit" / "repoabc" / ".git").mkdir(parents=True)
        tree = facts.scan_tree(clone, True)
        assert tree.nested_outputs == [] and not tree.nested
        (clone / ".cache" / "checkout" / ".git").mkdir(parents=True)
        assert facts.scan_tree(clone, True).nested_outputs == [str(clone / ".cache")]

    def test_symlinks_never_followed(self, make_clone: Callable[[str], Path], root: Path) -> None:
        """Deleting a cache never touches what its symlinks point to.

        Args:
            make_clone: Clone factory.
            root: Clone root.
        """
        outside = root.parent / "outside"
        (outside / "data").mkdir(parents=True)
        (outside / "data" / "keep.txt").write_text("keep")
        clone = make_clone("c")
        (clone / ".cache").mkdir()
        (clone / ".cache" / "link").symlink_to(outside / "data")
        (clone / ".venv").symlink_to(outside)  # a symlinked cache name is no output
        assert [p for p, _ in facts.scan_tree(clone, True).outputs] == [str(clone / ".cache")]
        executor = Executor(Config(root=root, notify=None, todo=None), lambda p: False)
        act = Action("delete-build-output", "c", str(clone / ".cache"), "idle")
        assert executor.execute([act])[0].status == "done"
        assert (outside / "data" / "keep.txt").read_text() == "keep"
        escape = Action("delete-build-output", "c", str(clone / ".venv" / "data"), "idle")
        assert executor.execute([escape])[0].detail == "target outside clone root"
        assert (outside / "data").is_dir()


def kept_world(**kw: Any) -> tuple[World, list[Action]]:
    """Return a world with kept and deleted dirs and its plan.

    Args:
        **kw: World overrides.

    Returns:
        The world and its actions.
    """
    data = facts_of("data", idle=20 * D, kind="nogit", git=None, size=5 * GB, secret_like=True)
    scratch = facts_of("scratch", idle=2 * D, kind="nogit", git=None, size=1 * GB)
    gone = facts_of("gone", idle=20 * D, ledger=pinned("gone", state="merged"))
    out = BuildOutput("/r/work/.venv", 2 * GB, NOW - 5 * D)
    work = facts_of("work", idle=5 * D, size=3 * GB, build_outputs=[out],
                    git=GitFacts(dirty=True, stash=False, unpushed=0))  # fmt: skip
    world = World(now=NOW, clones=[data, scratch, gone, work], **kw)
    return world, rules.plan(world)


class TestReport:
    """Items 3 and 4: what is kept, and the to-dos."""

    def test_kept_dirs(self) -> None:
        """Kept dirs carry size after deletions, age and reason."""
        world, actions = kept_world()
        kept = report.kept_dirs(world, actions)
        assert [(k.name, k.size // GB) for k in kept] == [("data", 5), ("scratch", 1), ("work", 1)]
        assert kept[0].reason == report.NOGIT_WHY + "; holds secret-like files"
        assert kept[1].reason == report.NOGIT_WHY
        assert kept[2].reason.startswith("clone kept: unsafe (dirty)")
        assert [k.name for k in report.stale_nogit(kept)] == ["data"]
        text = report.kept_report(world, kept)
        assert "3 dirs, 7.0 GB" in text and "/r/data" in text and "20.0d" in text

    def test_no_todos_without_command(self) -> None:
        """Without a to-do command nothing is planned."""
        world, actions = kept_world(disk_pct=99.0)
        kept = report.kept_dirs(world, actions)
        assert report.todo_actions(world, kept, ["/r/x"], {}, None, "") == []

    def test_review_todo_once(self) -> None:
        """The review to-do comes once, and again only for new paths, weekly."""
        world, actions = kept_world()
        kept = report.kept_dirs(world, actions)
        todos = report.todo_actions(world, kept, ["/r/w/.cache/trivy"], {}, "todo-store", "p")
        assert len(todos) == 1
        todo = todos[0]
        assert todo.extra["paths"] == ["/r/data", "/r/w/.cache/trivy"]
        assert todo.extra["id"].startswith("agent-sweep-review-")
        assert len(todo.extra["why"]) <= 200
        assert "/r/data" in todo.extra["text"] and "sudo" in todo.extra["text"]
        seen = {"todos": {"review": {"at": NOW - 8 * D, "paths": todo.extra["paths"]}}}
        assert report.todo_actions(world, kept, ["/r/w/.cache/trivy"], seen, "t", "p") == []
        recent = {"todos": {"review": {"at": NOW - 1 * D, "paths": ["/r/data"]}}}
        assert report.todo_actions(world, kept, ["/r/new"], recent, "t", "p") == []
        due = {"todos": {"review": {"at": NOW - 8 * D, "paths": ["/r/data"]}}}
        [again] = report.todo_actions(world, kept, ["/r/new"], due, "t", "p")
        assert again.extra["paths"] == ["/r/data", "/r/new"]
        only_foreign = report.review_todo(world, [], ["/r/x"], {"todos": []}, "t", "")
        assert (
            only_foreign is not None and "Directories without git" not in only_foreign.extra["text"]
        )
        only_dirs = report.review_todo(world, report.stale_nogit(kept), [], {}, "t", "")
        assert only_dirs is not None and "another user" not in only_dirs.extra["text"]

    @pytest.mark.parametrize(
        ("pct", "last", "expected"),
        [(95.0, None, True), (95.0, NOW - 2 * H, False), (95.0, NOW - 25 * H, True),
         (90.0, None, False)],
    )  # fmt: skip
    def test_disk_todo(self, pct: float, last: float | None, expected: bool) -> None:
        """Over 90 % the largest kept dirs go to the board, at most daily.

        Args:
            pct: Disk usage.
            last: Time of the last disk to-do.
            expected: Whether a to-do is planned.
        """
        world, actions = kept_world(disk_pct=pct)
        kept = report.kept_dirs(world, actions)
        state = {} if last is None else {"todos": {"disk": {"at": last, "paths": []}}}
        todo = report.disk_todo(world, kept, state, "todo-store", "p")
        assert (todo is not None) is expected
        if todo is not None:
            assert "/r/data" in todo.extra["text"] and "why kept" in todo.extra["text"]
            assert len(todo.extra["why"]) <= 200


def todo_action(**extra: Any) -> Action:
    """Return a to-do action.

    Args:
        **extra: Overrides of its fields.

    Returns:
        The action.
    """
    fields = {"key": "review", "id": "agent-sweep-review-1", "project": "p", "title": "T",
              "why": "W", "time": "15 min", "unblocks": "u", "details": "D", "text": "L",
              "read": "R", "do": "X", "paths": ["/r/a"]}  # fmt: skip
    fields.update(extra)
    return Action("todo", "", "todo-store --flag", "1 dirs", 0, fields)


class TestTodoExecution:
    """The to-do command and the state that keeps it from repeating."""

    def test_adds_todo(self, root: Path) -> None:
        """The command gets ``todo add`` with the fields, files and steps.

        Args:
            root: Clone root.
        """
        seen: list[str] = []

        def store(cmd: list[str], timeout: float, **kw: object) -> Result:
            seen.extend(cmd)
            seen.append(Path(cmd[cmd.index("--details") + 1][1:]).read_text())
            seen.append(Path(cmd[cmd.index("--text-file") + 1]).read_text())
            return OK

        executor = Executor(Config(root=root, notify=None, todo=None), lambda p: False, store)
        out = executor.execute([todo_action()])[0]
        assert (out.status, out.detail) == ("done", "agent-sweep-review-1")
        assert seen[:5] == ["todo-store", "--flag", "todo", "add", "agent-sweep-review-1"]
        for flag, value in [("--project", "p"), ("--why", "W"), ("--read", "R"), ("--do", "X")]:
            assert seen[seen.index(flag) + 1] == value
        assert seen[-2:] == ["D", "L"]
        state = json.loads((root / ".ledger" / "state.json").read_text())
        assert state["todos"]["review"]["paths"] == ["/r/a"]
        assert list((root / ".ledger").glob("todo-*")) == []

    @pytest.mark.parametrize(
        ("result", "status"),
        [(Result(1, "", "todo-store: refused: todos/x exists. Change it"), "done"),
         (Result(1, "", "todo-store: refused: nothing to do"), "failed"),
         (Result(1, "boom", ""), "failed")],
    )  # fmt: skip
    def test_failures_still_recorded(self, root: Path, result: Result, status: str) -> None:
        """A refusal is recorded too, so the to-do does not repeat hourly.

        Args:
            root: Clone root.
            result: Answer of the command.
            status: Expected outcome status.
        """
        (root / ".ledger").mkdir()
        (root / ".ledger" / "state.json").write_text('{"last_notify": 1, "todos": []}')
        runner = FakeRunner({"todo-store": result})
        executor = Executor(Config(root=root, notify=None, todo=None), lambda p: False, runner)
        assert executor.execute([todo_action()])[0].status == status
        state = json.loads((root / ".ledger" / "state.json").read_text())
        assert state["last_notify"] == 1 and "review" in state["todos"]

    def test_invalid_command(self, root: Path) -> None:
        """An unparsable command fails without running anything.

        Args:
            root: Clone root.
        """
        act = todo_action()
        act.target = "todo-store 'unclosed"
        runner = FakeRunner()
        executor = Executor(Config(root=root, notify=None, todo=None), lambda p: False, runner)
        assert executor.execute([act])[0].detail == "invalid to-do command"
        assert runner.calls == []


@pytest.fixture()
def space_root(make_clone: Callable[[str], Path], root: Path) -> Path:
    """Build a root with an old data dir and an idle clone with caches.

    Args:
        make_clone: Clone factory.
        root: Clone root.

    Returns:
        The root.
    """
    data = root / "polyasite-data"
    (data / "raw").mkdir(parents=True)
    (data / "raw" / "reads.fq").write_bytes(b"A" * 8192)
    age(data, 20 * D)
    clone = make_clone("tool-1")
    (clone / ".cache" / "pre-commit" / "repo1" / ".git").mkdir(parents=True)
    (clone / ".cache" / "uv").mkdir()
    (clone / ".cache" / "uv" / "wheel").write_bytes(b"w" * 8192)
    age(clone, 3 * D)
    Ledger(root).save(pinned("tool-1", pinned_at=time.time(), updated=0.0, clone_path=str(clone)))
    return root


def test_sweep_end_to_end(space_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real sweep frees caches, keeps data, reports and adds one to-do.

    Args:
        space_root: Fixture root.
        monkeypatch: Pytest fixture.
    """
    root = space_root
    calls: list[list[str]] = []
    base = FakeRunner({"docker": OK})

    def runner(cmd: list[str], timeout: float, **kw: object) -> Result:
        if cmd[0] == "fake-todo":
            calls.append(cmd)
            return OK
        return base(cmd, timeout, **kw)

    cfg = Config(root=root, fetch=False, notify=None, todo="fake-todo", todo_project="")
    text = sweep.sweep(cfg, online=False, proc_scan=lambda: [], disk_pct=95.0, runner=runner)
    assert not (root / "tool-1" / ".cache").exists()
    assert (root / "polyasite-data" / "raw" / "reads.fq").exists()
    assert sorted(c[3].rsplit("-", 1)[0] for c in calls) == [
        "agent-sweep-disk",
        "agent-sweep-review",
    ]
    assert calls[0][calls[0].index("--project") + 1] == ""
    kept = (root / ".ledger" / "kept.txt").read_text()
    assert f"{root / 'polyasite-data'}" in kept and report.NOGIT_WHY in kept
    assert "Kept 2 dirs" in text and "(1 without git untouched for 14+ days)" in text
    # The next sweep adds no to-do again.
    sweep.sweep(cfg, online=False, proc_scan=lambda: [], disk_pct=95.0, runner=runner)
    assert len(calls) == 2


def foreign_run(root: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict[str, Any], Config]:
    """Prepare a root whose cache holds another user's files.

    Args:
        root: Fixture root (``space_root``).
        monkeypatch: Pytest fixture.

    Returns:
        The blocked path, the sweep arguments and a real-run config.
    """
    blocked = root / "tool-1" / ".cache" / "trivy"
    blocked.mkdir()
    age(root / "tool-1", 3 * D)

    def foreign(path: object) -> None:
        raise ForeignFilesError(13, "Permission denied (owner uid 0, not this user)", str(blocked))

    monkeypatch.setattr(execute, "rmtree", foreign)
    run = {"online": False, "proc_scan": lambda: [], "disk_pct": 50.0,
           "runner": FakeRunner({"docker": OK})}  # fmt: skip
    return blocked, run, Config(root=root, fetch=False, notify=None, todo=None)


def test_sweep_foreign_files_reported_once(
    space_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another user's files are listed once, then only counted.

    Args:
        space_root: Fixture root.
        monkeypatch: Pytest fixture.
    """
    blocked, run, cfg = foreign_run(space_root, monkeypatch)
    first = sweep.sweep(cfg, **run)
    assert "another user's files, remove by hand (listed once" in first
    assert str(blocked) in first and "FAILED" not in first
    state = json.loads((space_root / ".ledger" / "state.json").read_text())
    assert state["foreign"] == [str(blocked)]
    second = sweep.sweep(cfg, **run)
    assert "listed once" not in second
    assert "delete-build-output [skipped: another user's" in second


def test_foreign_files_in_review_todo(space_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Known paths with another user's files go into the review to-do.

    Args:
        space_root: Fixture root.
        monkeypatch: Pytest fixture.
    """
    blocked, run, cfg = foreign_run(space_root, monkeypatch)
    sweep.sweep(cfg, **run)
    texts: list[str] = []

    def store(cmd: list[str], timeout: float, **kw: object) -> Result:
        if cmd[0] == "fake-todo":
            texts.append(Path(cmd[cmd.index("--text-file") + 1]).read_text())
            return OK
        return FakeRunner({"docker": OK})(cmd, timeout, **kw)

    real = Config(root=space_root, fetch=False, notify=None, todo="fake-todo")
    sweep.sweep(real, **{**run, "runner": store})
    assert len(texts) == 1 and str(blocked) in texts[0] and "polyasite-data" in texts[0]


def test_foreign_files_dry_run_and_cleanup(
    space_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dry run plans the review to-do; removed paths leave the state.

    Args:
        space_root: Fixture root.
        monkeypatch: Pytest fixture.
    """
    blocked, run, cfg = foreign_run(space_root, monkeypatch)
    sweep.sweep(cfg, **run)
    dry = Config(root=space_root, dry_run=True, notify=None, todo="fake-todo")
    plan_file = space_root.parent / "plan.txt"
    sweep.sweep(dry, plan_out=plan_file, **run)
    lines = plan_file.read_text().splitlines()
    planned = [line for line in lines if line.startswith("todo ") and "by hand" in line]
    assert len(planned) == 1 and "dirs to review by hand" in planned[0]
    blocked.rmdir()
    monkeypatch.undo()
    sweep.sweep(cfg, **run)
    assert json.loads((space_root / ".ledger" / "state.json").read_text())["foreign"] == []


def test_kept_includes_clone_whose_deletion_was_skipped() -> None:
    """A clone whose planned deletion did not happen is still reported."""
    world, actions = kept_world()
    kept = report.kept_dirs(world, actions, deleted=set())
    gone = [k for k in kept if k.name == "gone"]
    assert gone and gone[0].reason.startswith("deletion skipped: safe;")


def test_released_clone_repinned_before_delete(root: Path) -> None:
    """A clone pinned again after the release is not deleted.

    Args:
        root: Clone root.
    """
    (root / "c").mkdir()
    led = Ledger(root)
    executor = Executor(Config(root=root, notify=None, todo=None), lambda p: False)
    act = Action("delete-clone", "c", str(root / "c"), "x",
                 extra={"after_pin_release": True, "ledger_updated": 6.0})  # fmt: skip
    assert executor._repinned(act) == "ledger entry gone since the pin release"
    led.save(pinned(pinned_at=7.0, updated=7.0))
    assert executor._repinned(act) == "pinned again since the release"
    led.save(pinned(pinned=False, updated=8.0))
    assert executor._repinned(act) == "ledger entry changed since the release"
    led.save(pinned(pinned=False, updated=6.0))
    assert executor._repinned(act) is None
    # do_delete_clone stops there (a plain dir: git checks are faked away).
    runner = FakeRunner({"git": Result(0, "", "")})
    led.save(pinned(pinned=True, updated=9.0))
    full = Executor(Config(root=root, notify=None, todo=None), lambda p: False, runner)
    full.released.add("c")
    act.extra.update({"fingerprint": None, "last_change": None})  # skip those checks
    out = full.execute([act])[0]
    assert (out.status, out.detail) == ("skipped", "pinned again since the release")
    assert (root / "c").is_dir()


def test_already_unpinned_entry_changed(root: Path) -> None:
    """An entry unpinned and changed since planning is not released.

    Args:
        root: Clone root.
    """
    Ledger(root).save(pinned(pinned=False, updated=9.0))
    executor = Executor(Config(root=root, notify=None, todo=None), lambda p: False)
    act = Action("release-pin", "c", str(root / "c"), "x", extra={"pinned_at": 5.0, "updated": 6.0})
    assert executor.execute([act])[0].detail == "entry changed since planning"
    assert executor.released == set()


def test_failed_todo_keeps_old_paths(root: Path) -> None:
    """After a failed call the paths are not marked as seen.

    Args:
        root: Clone root.
    """
    (root / ".ledger").mkdir()
    (root / ".ledger" / "state.json").write_text(
        '{"todos": {"review": {"at": 1, "paths": ["/r/old"]}}}'
    )
    runner = FakeRunner({"todo-store": Result(1, "", "boom")})
    executor = Executor(Config(root=root, notify=None, todo=None), lambda p: False, runner)
    assert executor.execute([todo_action(paths=["/r/new"])])[0].status == "failed"
    record = json.loads((root / ".ledger" / "state.json").read_text())["todos"]["review"]
    assert record["paths"] == ["/r/old"] and record["at"] > 1


def test_disk_todo_same_list_weekly() -> None:
    """With the same largest dirs, the disk to-do comes weekly, else daily."""
    world, actions = kept_world(disk_pct=95.0)
    kept = report.kept_dirs(world, actions)
    top = [k.path for k in kept[: report.TOP_KEPT]]
    same = {"todos": {"disk": {"at": NOW - 2 * D, "paths": top}}}
    changed = {"todos": {"disk": {"at": NOW - 2 * D, "paths": ["/r/other"]}}}
    old = {"todos": {"disk": {"at": NOW - 8 * D, "paths": top}}}
    assert report.disk_todo(world, kept, same, "t", "") is None
    assert report.disk_todo(world, kept, changed, "t", "") is not None
    assert report.disk_todo(world, kept, old, "t", "") is not None


def test_state_helpers(root: Path) -> None:
    """State values of the wrong type are ignored.

    Args:
        root: Clone root.
    """
    assert sweep.known_foreign({"foreign": "x"}) == []
    assert sweep.known_foreign({"foreign": ["a", 1]}) == ["a"]
    (root / ".ledger").mkdir()
    (root / ".ledger" / "state.json").write_text("[1]")
    assert facts.read_state(Config(root=root)) == {}
    outcome = Outcome(Action("todo", "", "t", "r"), "planned")
    assert sweep.details([outcome]).splitlines()[1].startswith("todo")
    assert os.path.exists(root)


def test_disk_todo_same_dirs_in_other_order() -> None:
    """A reordered top list counts as the same list (weekly, not daily)."""
    world, actions = kept_world(disk_pct=95.0)
    kept = report.kept_dirs(world, actions)
    top = [k.path for k in kept[: report.TOP_KEPT]]
    reordered = {"todos": {"disk": {"at": NOW - 2 * D, "paths": top[::-1]}}}
    assert report.disk_todo(world, kept, reordered, "t", "") is None


def test_kept_counts_only_freed_outputs_and_existing_dirs() -> None:
    """Skipped build output deletions stay in the size; gone clones drop out."""
    world, actions = kept_world()
    planned = {k.name: k.size for k in report.kept_dirs(world, actions)}
    real = {k.name: k.size for k in report.kept_dirs(world, actions, {"gone"}, set())}
    assert real["work"] == planned["work"] + 2 * GB
    assert "data" in real
    without = report.kept_dirs(world, actions, {"gone", "data"}, set())
    assert "data" not in {k.name for k in without}


def test_sweep_drops_clone_stopped_in_trash(
    make_clone: Callable[[str], Path], root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone moved to the trash and stopped by foreign files is not kept.

    Args:
        make_clone: Clone factory.
        root: Clone root.
        monkeypatch: Pytest fixture.
    """
    clone = make_clone("done-1")
    age(clone, 30 * D)
    Ledger(root).save(Entry(id="done-1", clone="done-1", clone_path=str(clone), state="merged"))

    def foreign(path: object) -> None:
        raise ForeignFilesError(13, "Permission denied (owner uid 0, not this user)", str(path))

    monkeypatch.setattr(execute, "rmtree", foreign)
    cfg = Config(root=root, fetch=False, notify=None, todo=None)
    sweep.sweep(cfg, online=False, proc_scan=lambda: [], disk_pct=50.0,
                runner=FakeRunner({"docker": OK}))  # fmt: skip
    assert not clone.exists()
    assert str(clone) + " " not in (root / ".ledger" / "kept.txt").read_text()
