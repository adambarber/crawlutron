"""The battery admits at most four holders machine-wide: the slots, the budget, the hold.

Every worktree resolves the same slot inodes through the git common dir, and the hold
is inherited by the battery child, living exactly its lifetime.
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
    """The suite itself runs under the battery admission, so no test may contend with it."""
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


def _hold_all(path: Path) -> list[int]:
    """Every battery slot held by this process, asserting each was free."""
    held = [battery_lock.acquire_battery_lock(path, 0) for _ in range(battery_lock.BATTERY_SLOTS)]
    free = all(fd is not None for fd in held)
    assert free, f"fewer than {battery_lock.BATTERY_SLOTS} slots were free: {held}"
    return [fd for fd in held if fd is not None]


def _forbid_spawn(monkeypatch) -> None:
    """A run past its lock decision must neither dispatch nor spawn."""
    monkeypatch.setattr(gate_fanout, "_dispatch", pytest.fail)
    monkeypatch.setattr(gate_fanout, "_spawn", pytest.fail)


def _dispatch_spy(monkeypatch) -> dict[str, object]:
    """Install a dispatch double and return the record it fills."""
    seen: dict[str, object] = {}

    def dispatch(status_dir, only=None, lock_fd=None) -> None:
        seen.update(only=only, fd=lock_fd)

    monkeypatch.setattr(gate_fanout, "_dispatch", dispatch)
    return seen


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


def test_the_battery_admits_the_cap_and_refuses_the_next(tmp_path) -> None:
    """Kills the no-flock, unlink-on-release and os.replace mutants: inode identity is the lock."""
    path = tmp_path / battery_lock.LOCK_NAME
    held = _hold_all(path)
    inodes = [os.fstat(fd).st_ino for fd in held]
    try:
        assert len(set(inodes)) == battery_lock.BATTERY_SLOTS, "two holds shared one slot"
        for slot in battery_lock.slot_paths(path, battery_lock.BATTERY_SLOTS):
            assert read_file_text(slot) == str(os.getpid())
            assert stat.S_IMODE(slot.stat().st_mode) == 0o600
        assert battery_lock.acquire_battery_lock(path, 0) is None, "a fifth fd got a held slot"
    finally:
        for fd in held:
            os.close(fd)
    slots = battery_lock.slot_paths(path, battery_lock.BATTERY_SLOTS)
    assert [slot.stat().st_ino for slot in slots] == inodes, "a slot inode was replaced under its holders"
    again = battery_lock.acquire_battery_lock(path, 0)
    assert again is not None
    os.close(again)


def test_the_exclusive_admission_admits_exactly_one(tmp_path) -> None:
    """The egress stack is a one-user resource: its pin must not inherit the battery's cap."""
    path = tmp_path / "egress-stack.lock"
    holder = battery_lock.acquire_exclusive_lock(path, 0)
    assert holder is not None
    try:
        assert battery_lock.acquire_exclusive_lock(path, 0) is None
        assert read_file_text(path) == str(os.getpid()), "the exclusive record is not the path itself"
    finally:
        os.close(holder)


def test_a_stale_holder_record_without_a_hold_is_reaped(tmp_path) -> None:
    """DISTINGUISH: a dead pid alone never refuses; the acquire overwrites it."""
    path = tmp_path / battery_lock.LOCK_NAME
    slots = battery_lock.slot_paths(path, battery_lock.BATTERY_SLOTS)
    for slot in slots:
        slot.write_text("999999", encoding="utf-8")
    fd = battery_lock.acquire_battery_lock(path, 0)
    assert fd is not None
    try:
        assert read_file_text(slots[0]) == str(os.getpid()), "the stale record survived the acquire"
    finally:
        os.close(fd)


def test_a_dead_pid_is_not_a_holder_and_a_live_one_is(tmp_path) -> None:
    """Kills the trust-the-pidfile mutant: a record left by a killed process names nobody."""
    path = tmp_path / battery_lock.LOCK_NAME
    slots = battery_lock.slot_paths(path, battery_lock.BATTERY_SLOTS)
    #: Above every platform's pid ceiling (Linux 2^22, macOS 99998): certainly no process.
    dead = 4_194_305
    slots[0].write_text(str(dead), encoding="utf-8")
    slots[1].write_text(str(os.getpid()), encoding="utf-8")
    assert battery_lock.read_holders(path) == [os.getpid()]
    assert battery_lock.holder_pid(path) == os.getpid()


def test_holder_pid_reads_an_exclusive_admission_too(tmp_path) -> None:
    """Kills the battery-slots-only mutant: a one-holder admission's record is the path itself."""
    path = tmp_path / "egress-stack.lock"
    holder = battery_lock.acquire_exclusive_lock(path, 0)
    assert holder is not None
    try:
        assert battery_lock.holder_pid(path, 1) == os.getpid()
    finally:
        os.close(holder)


def test_an_unrepresentable_holder_record_stays_quiet(tmp_path) -> None:
    """read_holder admits ten digits; a pid beyond pid_t must not crash the refusal path."""
    path = tmp_path / battery_lock.LOCK_NAME
    slots = battery_lock.slot_paths(path, battery_lock.BATTERY_SLOTS)
    slots[0].write_text("9999999999", encoding="utf-8")
    assert battery_lock.read_holder(slots[0]) == 9_999_999_999
    assert battery_lock.holder_pid(path) is None


def test_a_zero_budget_tries_once_and_refuses(tmp_path, monkeypatch) -> None:
    """Kills the sleep-then-refuse mutant: budget 0 means one attempt, no poll."""
    path = tmp_path / battery_lock.LOCK_NAME
    held = _hold_all(path)
    monkeypatch.setattr(battery_lock.time, "sleep", pytest.fail)
    try:
        assert battery_lock.acquire_battery_lock(path, 0) is None
    finally:
        for fd in held:
            os.close(fd)


def test_a_second_run_waits_then_dispatches_after_the_hold_ends(monkeypatch, tmp_path) -> None:
    """Kills the no-lock and lock-after-dispatch mutants: dispatch runs only once held."""
    _drive_main(monkeypatch, tmp_path, "battery")
    path = tmp_path / battery_lock.LOCK_NAME
    held = _hold_all(path)
    events: list[str] = []
    handed: list[int | None] = []

    def release_on_sleep(_seconds: float) -> None:
        events.append("released")
        os.close(held.pop())

    def dispatch(status_dir, only=None, lock_fd=None) -> None:
        assert battery_lock.acquire_battery_lock(path, 0) is None, "the cap was not exhausted at dispatch"
        events.append("dispatch")
        handed.append(lock_fd)

    monkeypatch.setattr(battery_lock.time, "sleep", release_on_sleep)
    monkeypatch.setattr(gate_fanout, "_dispatch", dispatch)

    assert gate_fanout.main() == 0
    assert events == ["released", "dispatch"], "dispatch did not wait for the hold"
    slots = battery_lock.slot_paths(path, battery_lock.BATTERY_SLOTS)
    assert all(slot.exists() for slot in slots), "a slot file is deleted on release"
    assert handed and handed[0] is not None
    with pytest.raises(OSError):
        os.fstat(handed[0])
    for fd in held:
        os.close(fd)


def test_a_held_battery_refuses_at_wait_zero_and_spawns_nothing(monkeypatch, tmp_path, capsys) -> None:
    """Kills the skip-the-lock mutant: a full cap at budget 0 is exit 75, nothing spawns."""
    _drive_main(monkeypatch, tmp_path, "battery")
    monkeypatch.setenv(battery_lock.BATTERY_WAIT_ENV, "0")
    path = tmp_path / battery_lock.LOCK_NAME
    held = _hold_all(path)
    try:
        _forbid_spawn(monkeypatch)
        assert gate_fanout.main() == battery_lock.EXIT_HELD
    finally:
        for fd in held:
            os.close(fd)
    err = capsys.readouterr().err
    assert battery_lock.FAIL_HELD in err
    assert "budget=0s" in err
    assert f"holder_pid={os.getpid()}" in err
    assert f"cap={battery_lock.BATTERY_SLOTS}" in err
    assert battery_lock.BATTERY_WAIT_ENV in err


@pytest.mark.parametrize("declared", ["abc", "-1", "inf", "nan"])
def test_a_garbage_wait_budget_refuses_with_two_before_any_spawn(
    monkeypatch, tmp_path, capsys, declared
) -> None:
    """DISTINGUISH: a config refusal is exit 2 naming the variable, never the held 75."""
    _drive_main(monkeypatch, tmp_path, "battery")
    monkeypatch.setenv(battery_lock.BATTERY_WAIT_ENV, declared)
    monkeypatch.setattr(gate_fanout, "_status_dir", pytest.fail)
    _forbid_spawn(monkeypatch)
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
    seen = _dispatch_spy(monkeypatch)
    assert gate_fanout.main() == 0
    assert seen == {"only": "ruff", "fd": None}


def test_an_own_scope_battery_takes_the_lock_uncontended(monkeypatch, tmp_path) -> None:
    """QUIET: the first battery acquires without waiting and hands its fd to the spawn."""
    _drive_main(monkeypatch, tmp_path, "battery", dispatch="own")
    seen = _dispatch_spy(monkeypatch)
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
    held = _hold_all(path)
    gate_fanout._spawn(
        "battery", [sys.executable, "-c", "import time; time.sleep(20)"], status, pass_fds=(held[0],)
    )
    os.close(held[0])
    try:
        assert battery_lock.acquire_battery_lock(path, 0) is None, "the spawner's close dropped the hold"
    finally:
        gate_fanout._kill_group(spawned[0].pid)
        spawned[0].wait(timeout=60)
        for fd in held[1:]:
            os.close(fd)
    released = battery_lock.acquire_battery_lock(path, 0)
    assert released is not None, "the killed child kept the lock"
    os.close(released)


def test_the_held_line_names_the_wait_the_budget_the_holder_the_cap_and_the_knob() -> None:
    """Kills the drop-the-knob, drop-the-cap and mislabel mutants: the refusal is self-explanatory."""
    text = battery_lock.held_line(12.34, 420.0, 4321)
    assert battery_lock.FAIL_HELD in text
    assert "waited=12.3s" in text
    assert "budget=420s" in text
    assert "holder_pid=4321" in text
    assert f"cap={battery_lock.BATTERY_SLOTS}" in text
    assert battery_lock.BATTERY_WAIT_ENV in text
    assert "holder_pid=none" in battery_lock.held_line(0.0, 0.0, None)
