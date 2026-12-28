"""One battery per machine: every door takes the same lock before it spawns workers.

The pre-commit battery went through ``gate_fanout``'s lock; a lane's ``pytest``
action did not, so five ran at once. These rows pin the door, refusal and release.
"""

from __future__ import annotations

import os
import sys
import tomllib

import pytest

from scripts import battery_door, battery_lock
from utils.paths import REPO_ROOT


@pytest.fixture(autouse=True)
def _each_test_gets_its_own_machine_lock(tmp_path, monkeypatch):
    """The suite itself runs under the battery lock, so no test may contend with it."""
    monkeypatch.setattr(battery_lock, "battery_lock_path", lambda capture: tmp_path / battery_lock.LOCK_NAME)


def _actions() -> dict[str, dict[str, str]]:
    document = tomllib.loads((REPO_ROOT / "hardstand.toml").read_text(encoding="utf-8"))
    return {action["name"]: action for action in document["actions"]}


def test_the_battery_action_runs_through_the_lock_door() -> None:
    """Kills the bare-pytest mutant: an action that spawns the suite without the door is the hole."""
    command = _actions()["pytest"]["run"]
    assert "scripts.battery_door" in command
    assert "pytest" in command


def test_no_action_spawns_a_bare_battery() -> None:
    """A second battery action is a second door; ``pytest-fast`` was exactly that."""
    bare = [
        name
        for name, action in _actions().items()
        if "pytest" in action["run"] and "battery_door" not in action["run"]
    ]
    assert bare == []


def test_a_full_cap_refuses_the_next_door_and_names_the_cap_and_holder(tmp_path, monkeypatch, capsys) -> None:
    """Kills the wait-forever and silent-over-cap mutants: the refusal is the proof."""
    monkeypatch.setenv(battery_door.WAIT_ENV, "0")
    path = tmp_path / battery_lock.LOCK_NAME
    held = [
        fd
        for fd in (battery_lock.acquire_battery_lock(path, 0) for _ in range(battery_lock.BATTERY_SLOTS))
        if fd is not None
    ]
    assert len(held) == battery_lock.BATTERY_SLOTS, f"the cap did not admit every slot: {held}"
    try:
        code = battery_door.run_locked(["true"], path)
    finally:
        for fd in held:
            os.close(fd)
    assert code == battery_lock.EXIT_HELD
    refusal = capsys.readouterr().err
    assert "battery door: battery LOCK_HELD" in refusal
    assert f"holder_pid={os.getpid()}" in refusal
    assert f"cap={battery_lock.BATTERY_SLOTS}" in refusal
    assert f"set {battery_door.WAIT_ENV}=" in refusal


def test_a_second_battery_is_refused_under_the_single_slot_cap(tmp_path, monkeypatch) -> None:
    """Kills the multi-slot mutant: one held battery refuses the second door."""
    monkeypatch.setenv(battery_door.WAIT_ENV, "0")
    path = tmp_path / battery_lock.LOCK_NAME
    first = battery_lock.acquire_battery_lock(path, 0)
    assert first is not None
    try:
        assert battery_door.run_locked([sys.executable, "-c", "raise SystemExit(0)"], path) == 75
    finally:
        os.close(first)


def test_the_door_runs_the_command_and_releases_the_lock_after_failure(tmp_path) -> None:
    """Kills the leaked-hold mutant: a failed command must not leave the machine locked out."""
    path = tmp_path / battery_lock.LOCK_NAME
    assert battery_door.run_locked([sys.executable, "-c", "raise SystemExit(3)"], path) == 3
    fd = battery_lock.acquire_battery_lock(path, 0)
    assert fd is not None, "the door kept the lock after its command failed"
    os.close(fd)


def test_no_command_refuses_instead_of_holding_an_idle_lock(capsys) -> None:
    """Kills the hold-forever mutant: a door with nothing to run would block every lane."""
    assert battery_door.main([]) == battery_door.EXIT_REFUSED
    assert "no command" in capsys.readouterr().err


@pytest.mark.parametrize("declared", ["abc", "-1", "nan"])
def test_a_wait_that_is_not_a_budget_refuses_by_name(monkeypatch, capsys, declared) -> None:
    """Kills the silent-default mutant: a typo'd budget must name the variable, not wait forever."""
    monkeypatch.setenv(battery_door.WAIT_ENV, declared)
    assert battery_door.main(["true"]) == battery_door.EXIT_REFUSED
    assert battery_door.WAIT_ENV in capsys.readouterr().err
