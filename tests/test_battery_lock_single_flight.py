"""The battery child is single-flight machine-wide: the lock, its budget, its hold.

One battery per machine: every worktree resolves the same lock inode through the git
common dir, and the hold is inherited by the battery child, living exactly its lifetime.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import battery_lock, gate_fanout
from tests._walk_primitives import read_file_text

#: The real derivation, captured before the isolation fixture replaces it in-session.
_REAL_LOCK_PATH = battery_lock.battery_lock_path


@pytest.fixture(autouse=True)
def _each_test_gets_its_own_machine_lock(tmp_path, monkeypatch):
    """The suite itself runs under the battery lock, so no test may contend with it."""
    monkeypatch.setattr(battery_lock, "battery_lock_path", lambda capture: tmp_path / battery_lock.LOCK_NAME)


def _drive_main(monkeypatch, tmp_path, hook, dispatch=None):
    """Arrange main(): one empty run dir, every side effect spied, no CI vars."""
    status = tmp_path / "status"
    status.mkdir()
    monkeypatch.delenv(gate_fanout.CI_ENV, raising=False)
    monkeypatch.delenv(gate_fanout.DISPATCH_ENV, raising=False)
    if dispatch is not None:
        monkeypatch.setenv(gate_fanout.DISPATCH_ENV, dispatch)
    monkeypatch.setattr(sys, "argv", ["scripts/gate_fanout.py", hook])
    monkeypatch.setattr(gate_fanout, "_status_dir", lambda: status)
    monkeypatch.setattr(gate_fanout, "_purge", lambda *args: None)
    monkeypatch.setattr(gate_fanout, "_wait_own", lambda hook_id, status_dir: 0)
    monkeypatch.setattr(gate_fanout, "_cleanup", lambda status_dir: None)
    return status


@pytest.mark.parametrize(
    ("declared", "expected"),
    [(None, 420.0), ("", 420.0), ("30", 30.0), ("0", 0.0)],
)
def test_the_wait_budget_defaults_to_the_wall(monkeypatch, declared, expected) -> None:
    """Kills the no-default and refuse-zero mutants: unset means the wall, 0 is legal."""
    if declared is None:
        monkeypatch.delenv(battery_lock.BATTERY_WAIT_ENV, raising=False)
    else:
        monkeypatch.setenv(battery_lock.BATTERY_WAIT_ENV, declared)
    assert battery_lock.battery_wait_seconds(420.0) == expected


@pytest.mark.parametrize("declared", ["abc", "-1", "inf", "nan", "1e999"])
def test_a_garbage_wait_budget_names_the_variable(monkeypatch, declared) -> None:
    """Kills the bare-float mutant: every unusable value refuses naming the knob."""
    monkeypatch.setenv(battery_lock.BATTERY_WAIT_ENV, declared)
    with pytest.raises(ValueError, match=battery_lock.BATTERY_WAIT_ENV):
        battery_lock.battery_wait_seconds(420.0)


def test_the_lock_path_asks_git_for_the_absolute_common_dir() -> None:
    """Kills the relative and the REPO_ROOT/.git mutants: only rev-parse answers a worktree."""
    asked: list[list[str]] = []

    def capture(args: list[str]) -> str:
        asked.append(args)
        return "/shared/.git\n"

    assert _REAL_LOCK_PATH(capture) == Path("/shared/.git") / battery_lock.LOCK_NAME
    assert asked == [["rev-parse", "--path-format=absolute", "--git-common-dir"]]


def test_the_lock_path_is_the_shared_git_common_dir() -> None:
    """The real repository is the oracle: the test spells the git args, production must agree."""
    common = gate_fanout._git_capture(["rev-parse", "--path-format=absolute", "--git-common-dir"])
    probe = _REAL_LOCK_PATH(gate_fanout._git_capture)
    assert probe == Path(common.strip()) / battery_lock.LOCK_NAME
    assert probe == _REAL_LOCK_PATH(gate_fanout._git_capture), "the lock path is not stable"


@pytest.mark.parametrize(
    ("only", "cached", "live", "planned"),
    [
        (None, False, False, True),
        ("battery", False, False, True),
        ("ruff", False, False, False),
        (None, True, False, False),
        (None, False, True, False),
    ],
)
def test_only_a_run_that_would_spawn_the_battery_is_planned(tmp_path, only, cached, live, planned) -> None:
    """Kills the inverted-scope, ignore-cache and ignore-live-child mutants."""
    status = tmp_path / "status"
    status.mkdir()
    if cached:
        (status / "battery.rc").write_text("0", encoding="utf-8")
    if live:
        (status / "battery.pid").write_text("4242", encoding="utf-8")
    asked: list[Path] = []

    def child_running(path: Path) -> bool:
        asked.append(path)
        return live

    assert battery_lock.battery_spawn_planned(status, only, child_running) is planned
    if planned:
        assert asked == [status / "battery.pid"], "the planned check did not read the battery child"
    if cached or only == "ruff":
        assert asked == [], "the lock decision ran past a cheaper refusal"


def test_the_acquired_lock_is_real_and_never_replaced(tmp_path) -> None:
    """Kills the no-flock, unlink-on-release and os.replace mutants: inode identity is the lock."""
    path = tmp_path / battery_lock.LOCK_NAME
    fd = battery_lock.acquire_battery_lock(path, 0)
    assert fd is not None
    inode = os.fstat(fd).st_ino
    try:
        assert read_file_text(path) == str(os.getpid())
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert battery_lock.acquire_battery_lock(path, 0) is None, "a second fd got the held lock"
    finally:
        os.close(fd)
    assert path.exists(), "the lock was deleted on release"
    assert path.stat().st_ino == inode, "the lock inode was replaced under its holders"
    again = battery_lock.acquire_battery_lock(path, 0)
    assert again is not None
    os.close(again)


def test_a_zero_budget_tries_once_and_refuses(tmp_path, monkeypatch) -> None:
    """Kills the sleep-then-refuse mutant: budget 0 means one attempt, no poll."""
    path = tmp_path / battery_lock.LOCK_NAME
    holder = battery_lock.acquire_battery_lock(path, 0)
    assert holder is not None
    monkeypatch.setattr(battery_lock.time, "sleep", pytest.fail)
    try:
        assert battery_lock.acquire_battery_lock(path, 0) is None
    finally:
        os.close(holder)


def test_a_second_run_waits_then_dispatches_after_the_hold_ends(monkeypatch, tmp_path) -> None:
    """Kills the no-lock and lock-after-dispatch mutants: dispatch runs only once held."""
    _drive_main(monkeypatch, tmp_path, "battery")
    path = tmp_path / battery_lock.LOCK_NAME
    holder = battery_lock.acquire_battery_lock(path, 0)
    assert holder is not None
    events: list[str] = []
    handed: list[int | None] = []

    def release_on_sleep(_seconds: float) -> None:
        events.append("released")
        os.close(holder)

    def dispatch(status_dir, only=None, lock_fd=None) -> None:
        assert battery_lock.acquire_battery_lock(path, 0) is None, "the lock was not held at dispatch"
        events.append("dispatch")
        handed.append(lock_fd)

    monkeypatch.setattr(battery_lock.time, "sleep", release_on_sleep)
    monkeypatch.setattr(gate_fanout, "_dispatch", dispatch)

    assert gate_fanout.main() == 0
    assert events == ["released", "dispatch"], "dispatch did not wait for the hold"
    assert path.exists(), "the lock file is never deleted"
    assert handed and handed[0] is not None
    with pytest.raises(OSError):
        os.fstat(handed[0])


def test_a_held_battery_refuses_at_wait_zero_and_spawns_nothing(monkeypatch, tmp_path, capsys) -> None:
    """Kills the skip-the-lock mutant: a held lock at budget 0 is exit 75, nothing spawns."""
    _drive_main(monkeypatch, tmp_path, "battery")
    monkeypatch.setenv(battery_lock.BATTERY_WAIT_ENV, "0")
    path = tmp_path / battery_lock.LOCK_NAME
    holder = battery_lock.acquire_battery_lock(path, 0)
    assert holder is not None
    try:
        monkeypatch.setattr(gate_fanout, "_dispatch", pytest.fail)
        monkeypatch.setattr(gate_fanout, "_spawn", pytest.fail)
        assert gate_fanout.main() == battery_lock.EXIT_HELD
    finally:
        os.close(holder)
    err = capsys.readouterr().err
    assert battery_lock.FAIL_HELD in err
    assert "budget=0s" in err
    assert f"holder_pid={os.getpid()}" in err
    assert battery_lock.BATTERY_WAIT_ENV in err


@pytest.mark.parametrize("declared", ["abc", "-1", "inf", "nan"])
def test_a_garbage_wait_budget_refuses_with_two_before_any_spawn(
    monkeypatch, tmp_path, capsys, declared
) -> None:
    """DISTINGUISH: a config refusal is exit 2 naming the variable, never the held 75."""
    _drive_main(monkeypatch, tmp_path, "battery")
    monkeypatch.setenv(battery_lock.BATTERY_WAIT_ENV, declared)
    monkeypatch.setattr(gate_fanout, "_status_dir", pytest.fail)
    monkeypatch.setattr(gate_fanout, "_dispatch", pytest.fail)
    monkeypatch.setattr(gate_fanout, "_spawn", pytest.fail)
    assert gate_fanout.main() == 2
    err = capsys.readouterr().err
    assert battery_lock.BATTERY_WAIT_ENV in err
    assert declared in err


def test_a_cached_battery_verdict_never_takes_the_lock(monkeypatch, tmp_path) -> None:
    """Kills the check-after-acquire mutant: a cached verdict locks nothing and spawns nothing."""
    status = _drive_main(monkeypatch, tmp_path, "battery")
    (status / "battery.rc").write_text("0", encoding="utf-8")
    monkeypatch.setattr(battery_lock, "acquire_battery_lock", pytest.fail)
    seen: list[int | None] = []
    monkeypatch.setattr(gate_fanout, "_dispatch", lambda *args, **kwargs: seen.append(kwargs.get("lock_fd")))
    assert gate_fanout.main() == 0
    assert seen == [None]


def test_a_static_hook_run_never_touches_the_battery_lock(monkeypatch, tmp_path) -> None:
    """QUIET: a non-battery own-scope run takes no lock at all."""
    _drive_main(monkeypatch, tmp_path, "ruff", dispatch="own")
    monkeypatch.setattr(battery_lock, "acquire_battery_lock", pytest.fail)
    seen: dict[str, object] = {}

    def dispatch(status_dir, only=None, lock_fd=None) -> None:
        seen.update(only=only, fd=lock_fd)

    monkeypatch.setattr(gate_fanout, "_dispatch", dispatch)
    assert gate_fanout.main() == 0
    assert seen == {"only": "ruff", "fd": None}


def test_an_own_scope_battery_takes_the_lock_uncontended(monkeypatch, tmp_path) -> None:
    """QUIET: the first battery acquires without waiting and hands its fd to the spawn."""
    _drive_main(monkeypatch, tmp_path, "battery", dispatch="own")
    seen: dict[str, object] = {}

    def dispatch(status_dir, only=None, lock_fd=None) -> None:
        seen.update(only=only, fd=lock_fd)

    monkeypatch.setattr(gate_fanout, "_dispatch", dispatch)
    sleeps: list[float] = []
    monkeypatch.setattr(battery_lock.time, "sleep", sleeps.append)
    assert gate_fanout.main() == 0
    assert seen["only"] == "battery"
    assert seen["fd"] is not None
    assert sleeps == [], "an uncontended acquire slept"


@pytest.mark.parametrize("pass_fds", [(7,), ()])
def test_spawn_hands_the_lock_fd_to_the_child(tmp_path, monkeypatch, pass_fds) -> None:
    """Kills the drop-pass_fds mutant: whatever main holds is inherited by the child."""
    captured: dict[str, object] = {}

    def fake_popen(*args, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(pid=4321)

    monkeypatch.setattr(gate_fanout.subprocess, "Popen", fake_popen)
    gate_fanout._spawn("battery", ["true"], tmp_path, pass_fds=pass_fds)
    assert captured["pass_fds"] == pass_fds


def test_dispatch_hands_the_lock_to_the_battery_child_only(tmp_path, monkeypatch) -> None:
    """Kills the every-child-gets-it and the battery-gets-nothing mutants."""
    handed: dict[str, tuple[int, ...]] = {}

    def record(hook_id, argv, status_dir, pass_fds=()) -> None:
        handed[hook_id] = pass_fds

    monkeypatch.setattr(gate_fanout, "_gate_argv", lambda: {"battery": ["true"], "ruff": ["true"]})
    monkeypatch.setattr(gate_fanout, "_spawn", record)
    gate_fanout._dispatch(tmp_path, lock_fd=9)
    assert handed == {"battery": (9,), "ruff": ()}


def test_the_hold_lives_in_the_spawned_child(tmp_path, monkeypatch) -> None:
    """Kills the no-pass_fds mutant at _spawn: the child's inherited fd outlives ours."""
    path = tmp_path / battery_lock.LOCK_NAME
    status = tmp_path / "status"
    status.mkdir()
    spawned: list[subprocess.Popen[bytes]] = []
    real_popen = subprocess.Popen

    def recording_popen(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        spawned.append(child)
        return child

    monkeypatch.setattr(gate_fanout.subprocess, "Popen", recording_popen)
    fd = battery_lock.acquire_battery_lock(path, 0)
    assert fd is not None
    gate_fanout._spawn(
        "battery", [sys.executable, "-c", "import time; time.sleep(20)"], status, pass_fds=(fd,)
    )
    os.close(fd)
    try:
        assert battery_lock.acquire_battery_lock(path, 0) is None, "the spawner's close dropped the hold"
    finally:
        gate_fanout._kill_group(spawned[0].pid)
        spawned[0].wait(timeout=60)
    released = battery_lock.acquire_battery_lock(path, 0)
    assert released is not None, "the killed child kept the lock"
    os.close(released)


def test_the_held_line_names_the_wait_the_budget_the_holder_and_the_knob() -> None:
    """Kills the drop-the-knob and mislabel mutants: the refusal is self-explanatory."""
    text = battery_lock.held_line(12.34, 420.0, 4321)
    assert battery_lock.FAIL_HELD in text
    assert "waited=12.3s" in text
    assert "budget=420s" in text
    assert "holder_pid=4321" in text
    assert battery_lock.BATTERY_WAIT_ENV in text
    assert "holder_pid=none" in battery_lock.held_line(0.0, 0.0, None)
