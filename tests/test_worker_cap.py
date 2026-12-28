"""The local lane's xdist cap: three workers, armed by the workspace env, never a switch.

CI reads pytest.ini and keeps its own fan-out; a local lane reads hardstand.toml and
is capped by PYTEST_WORKER_CAP, which only ever lowers the resolved plan.
"""

from __future__ import annotations

import configparser
import re
import tomllib
from types import SimpleNamespace
from typing import cast

import pytest

from scripts import battery_door
from tests._walk_primitives import discovered_files, read_file_text
from tests._worker_cap import WORKERS_ENV, apply_worker_cap, safe_worker_cap
from utils.paths import REPO_ROOT


def _ini_workers() -> int:
    """The worker count pytest.ini declares, which an unset cap must leave untouched."""
    config = configparser.ConfigParser()
    config.read(REPO_ROOT / "pytest.ini")
    match = re.search(r"-n (\d+)", config["pytest"]["addopts"])
    assert match is not None, "pytest.ini declares no -n worker count"
    return int(match.group(1))


def _config(numprocesses: int, *, worker: bool = False) -> pytest.Config:
    """A config carrying only what the cap reads: xdist's resolved plan."""
    config = SimpleNamespace(
        option=SimpleNamespace(numprocesses=numprocesses, tx=["popen"] * numprocesses, dist="worksteal")
    )
    if worker:
        config.workerinput = {}
    return cast(pytest.Config, config)


@pytest.mark.parametrize(
    ("declared", "resolved", "expected"),
    [("2", 8, 2), ("2", 2, 2), ("2", 1, 1), ("3", 8, 3), ("3", 2, 2), ("5", 8, 3), ("0", 8, 0)],
)
def test_the_cap_lowers_the_resolved_plan_and_never_raises_it(
    monkeypatch, declared, resolved, expected
) -> None:
    """Kills the raise-the-cap, ignore-the-cap and bypass-serial mutants: the cap is min()."""
    monkeypatch.setenv(WORKERS_ENV, declared)
    config = _config(resolved)
    apply_worker_cap(config)
    assert config.option.numprocesses == min(expected, safe_worker_cap())
    assert config.option.tx == ["popen"] * config.option.numprocesses
    assert config.option.dist == ("no" if config.option.numprocesses == 0 else "worksteal")


def test_unset_uses_the_safe_host_cap_not_the_ini_fanout(monkeypatch) -> None:
    """Kills the unbounded-default mutant: no env still never exceeds the safe host cap."""
    monkeypatch.delenv(WORKERS_ENV, raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    ini = _ini_workers()
    config = _config(ini)
    apply_worker_cap(config)
    assert config.option.numprocesses == min(ini, safe_worker_cap())


def test_ci_unset_keeps_the_ini_fanout(monkeypatch) -> None:
    """CI's runner is governed separately: no local cap env leaves its fan-out alone."""
    monkeypatch.delenv(WORKERS_ENV, raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    ini = _ini_workers()
    config = _config(ini)
    apply_worker_cap(config)
    assert config.option.numprocesses == ini


def test_the_safe_cap_leaves_half_the_machine_free(monkeypatch) -> None:
    """Kills the whole-machine mutant: the default never takes more than half the cores."""
    monkeypatch.setattr("os.cpu_count", lambda: 14)
    assert safe_worker_cap() == 3
    monkeypatch.setattr("os.cpu_count", lambda: 4)
    assert safe_worker_cap() == 2
    monkeypatch.setattr("os.cpu_count", lambda: 2)
    assert safe_worker_cap() == 1


@pytest.mark.parametrize("declared", ["2", "3"])
def test_a_worker_process_is_never_capped(monkeypatch, declared) -> None:
    """Kills the cap-in-every-process mutant: xdist workers inherit the controller's plan."""
    monkeypatch.setenv(WORKERS_ENV, declared)
    config = _config(8, worker=True)
    apply_worker_cap(config)
    assert config.option.numprocesses == 8


@pytest.mark.parametrize("declared", ["abc", "-1", "one"])
def test_an_unusable_cap_refuses_by_name(monkeypatch, declared) -> None:
    """Kills the silent-ignore mutant: a typo'd cap refuses naming the variable."""
    monkeypatch.setenv(WORKERS_ENV, declared)
    with pytest.raises(pytest.UsageError, match=WORKERS_ENV):
        apply_worker_cap(_config(8))


def test_xdist_disabled_with_the_cap_set_does_not_crash(monkeypatch) -> None:
    """The documented debug path (-p no:xdist) has no numprocesses option: the cap must no-op."""
    monkeypatch.setenv(WORKERS_ENV, "2")
    config = cast(pytest.Config, SimpleNamespace(option=SimpleNamespace(tx=[], dist="no")))
    apply_worker_cap(config)


def _spawns_battery(run: str) -> bool:
    """Whether an action's command can reach the battery: pytest, pre-commit, or a commit's hooks."""
    return any(word in run for word in ("pytest", "pre-commit", "git commit"))


def _battery_actions(actions: dict[str, dict[str, object]]) -> list[str]:
    """Actions whose command can reach the battery, by name."""
    return sorted(name for name, action in actions.items() if _spawns_battery(str(action.get("run", ""))))


def test_local_lanes_arm_the_three_worker_cap() -> None:
    """The dead module is the defect: every local action that can run the battery carries the cap."""
    document = tomllib.loads(read_file_text(REPO_ROOT / "hardstand.toml"))
    assert document["env"][WORKERS_ENV] == "3", "the local lane env does not cap the battery at three workers"
    actions = {action["name"]: action for action in document["actions"]}
    spawning = _battery_actions(actions)
    assert spawning, "no hardstand action can run the battery: the census would be vacuous"
    missing = [name for name in spawning if WORKERS_ENV not in actions[name].get("env", [])]
    assert missing == [], f"actions that run the battery without the cap: {missing}"


def test_declared_local_cap_lowers_the_ini_fanout_exactly(monkeypatch) -> None:
    """Kills the ignored-cap and hardcoded-worker mutants: hardstand's 3 reaches xdist."""
    document = tomllib.loads(read_file_text(REPO_ROOT / "hardstand.toml"))
    declared = document["env"][WORKERS_ENV]
    assert declared == "3"
    monkeypatch.setenv(WORKERS_ENV, declared)
    config = _config(_ini_workers())
    apply_worker_cap(config)
    expected = min(3, safe_worker_cap())
    assert config.option.numprocesses == expected
    assert config.option.tx == ["popen"] * expected
    assert config.option.dist == "worksteal"


def test_ci_keeps_its_own_worker_count() -> None:
    """No workflow bypasses the default cap by naming the knob; the safe cap still applies."""
    declaring = [
        path.name
        for path in discovered_files(REPO_ROOT / ".github", "*.yml")
        if WORKERS_ENV in read_file_text(path)
    ]
    assert declaring == [], f"workflows that inherit the local cap: {declaring}"


#: The full suite with coverage at two xdist workers, measured 2026-12-15: 14123
#: passed in 576.32s. The wall must clear a measured battery, not a remembered one.
_TWO_WORKER_BATTERY_SECONDS = 576.32


def test_local_gate_actions_raise_the_wall_above_a_two_worker_battery() -> None:
    """A two-worker battery outlives the 420s default wall: every local gate child clears it."""
    document = tomllib.loads(read_file_text(REPO_ROOT / "hardstand.toml"))
    wall = float(document["env"]["GATE_FANOUT_WALL_SECONDS"])
    assert wall > _TWO_WORKER_BATTERY_SECONDS, "the local wall does not clear one two-worker battery"
    actions = {action["name"]: action for action in document["actions"]}
    fanout = sorted(
        name
        for name, action in actions.items()
        if any(word in str(action["run"]) for word in ("pre-commit", "git commit"))
    )
    assert fanout, "no hardstand action runs gate_fanout: the census would be vacuous"
    missing = [name for name in fanout if "GATE_FANOUT_WALL_SECONDS" not in actions[name].get("env", [])]
    assert missing == [], f"actions that run gate_fanout with the default wall: {missing}"


def test_action_timeouts_clear_a_contended_battery() -> None:
    """A battery can wait its whole budget and then run: the action budget must cover both."""
    document = tomllib.loads(read_file_text(REPO_ROOT / "hardstand.toml"))
    wait = max(float(document["env"]["GATE_FANOUT_WALL_SECONDS"]), float(battery_door.DEFAULT_WAIT_SECONDS))
    actions = {action["name"]: action for action in document["actions"]}
    short = [
        name
        for name, action in actions.items()
        if _spawns_battery(str(action["run"]))
        and float(str(action["timeout"]).rstrip("s")) <= wait + _TWO_WORKER_BATTERY_SECONDS
    ]
    assert short == [], f"actions that can kill a battery after it waited: {short}"
