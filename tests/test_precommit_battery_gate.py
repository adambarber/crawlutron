"""The pre-commit chain admits a commit only through the full randomized battery.

The old chain ran tree-shape gates plus a pytest subset, so a behavioral regression
could land hooks-green. Runtime wait/kill/publish tests: test_gate_fanout_runtime.py.
"""

from __future__ import annotations

import re
import shlex

import pytest

from scripts import gate_fanout
from scripts.gate_fanout import ENGINE_MODULE, _gate_argv
from tests._ci_contract import (
    CONFIG_PATH,
    COVERAGE_FLOOR_DOORS,
    ENFORCEMENT_TRIGGER_PATTERN,
    _entry,
    _field,
    _hook_blocks,
)
from tests.config._ci_model import PRECOMMIT

BATTERY_HOOK_ID = "battery"


def _config() -> str:
    return CONFIG_PATH.read_text(encoding="utf-8")


def _battery(hooks: list[tuple[str, dict[str, object]]]) -> dict[str, object]:
    found = [block for hook_id, block in hooks if hook_id == BATTERY_HOOK_ID]
    assert len(found) == 1, f"exactly one {BATTERY_HOOK_ID} hook required, found {len(found)}"
    return found[0]


def test_the_battery_hook_is_declared_at_pre_commit() -> None:
    """Kills the delete-the-battery-hook mutant: without it the chain is tree-shape-only."""
    battery = _battery(_hook_blocks(_config()))
    assert battery["stages"] == ["pre-commit"]
    assert _field(battery, "files") == ENFORCEMENT_TRIGGER_PATTERN
    assert ENGINE_MODULE in _entry(battery)


def test_one_pytest_child_runs_at_pre_commit_and_it_is_the_battery() -> None:
    """Kills the resurrect-a-subset-pytest-hook mutant: a second pre-commit pytest child
    (the retired invariants-subset shape) reds the census, so does a battery the chain misses."""
    at_commit = [
        hook.id for hook in PRECOMMIT.hooks if hook.runs_at("pre-commit") and "-m pytest" in hook.entry
    ]
    assert at_commit == [BATTERY_HOOK_ID], f"pre-commit pytest children: {at_commit}"
    everywhere = {hook.id for hook in PRECOMMIT.hooks if "-m pytest" in hook.entry}
    assert everywhere == {BATTERY_HOOK_ID}, f"unexpected pytest surfaces: {sorted(everywhere)}"


def test_the_battery_child_runs_the_whole_suite_with_default_addopts() -> None:
    """Kills the narrowed-battery mutants: an `-o addopts=` override, an
    ignore/deselect/-k/-m filter, a path argument or a `-p` switch each red.
    The child is the default whole suite, with no coverage switches of its own."""
    battery = _battery(_hook_blocks(_config()))
    argv = shlex.split(_entry(battery).split(" -- ", 1)[1])
    assert argv[:3] == [".venv/bin/python", "-m", "pytest"]
    rest = argv[3:]
    assert rest == ["-q"], f"battery child carries unexpected switches: {rest}"
    for token in rest:
        assert not re.match(r"^(tests|crawlutron|scripts)(/|$)", token), (
            f"path argument {token!r} narrows the battery"
        )
        assert not token.endswith(".py"), f"file argument {token!r} narrows the battery"


def test_the_push_stage_checks_no_coverage() -> None:
    """Kills the resurrect-a-push-floor mutant: coverage is enforced by the CI
    coverage job only (owner ruling 2026-12-07), never by a pre-push hook."""
    hooks = _hook_blocks(_config())
    assert hooks
    for hook in PRECOMMIT.hooks:
        if not hook.runs_at("pre-push"):
            continue
        for door in COVERAGE_FLOOR_DOORS:
            assert door not in hook.entry, f"{hook.id} restores the push coverage gate ({door})"


def test_the_fanout_discovers_every_precommit_pytest_child() -> None:
    """Kill the un-wired-battery mutant: a battery hook the fanout's parser misses
    would run pytest at commit OUTSIDE the fanout; every pre-commit pytest child must
    be a _gate_argv() key carrying its own declared argv."""
    gates = _gate_argv()
    assert BATTERY_HOOK_ID in gates, f"fanout misses the battery child: {sorted(gates)}"
    for hook in PRECOMMIT.hooks:
        if hook.runs_at("pre-commit") and "-m pytest" in hook.entry:
            declared = shlex.split(hook.entry.split(" -- ", 1)[1])
            assert gates.get(hook.id) == declared, f"un-wired pytest child: {hook.id}"


def test_the_fanout_refuses_a_config_with_zero_gates(monkeypatch, tmp_path) -> None:
    """Pins the existing empty-config refusal: a config whose pre-commit hooks
    all lack the engine module must raise, never silently gate nothing."""
    empty = tmp_path / "pre-commit-config.yaml"
    empty.write_text(
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: ruff\n"
        "        entry: .venv/bin/python -m ruff check\n"
        "        stages: [pre-commit]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(gate_fanout, "CONFIG_PATH", empty)
    with pytest.raises(ValueError, match="declares no"):
        gate_fanout._gate_argv()


def test_fanout_wall_report_names_the_gate_reason_and_timing(monkeypatch) -> None:
    """Kill the ambiguous-message mutant: the wall report must name the gate,
    the distinct reason token, elapsed, wall limit and child pid."""
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "420")
    text = gate_fanout._diagnose("battery", gate_fanout.Path("/none"), gate_fanout.FAIL_WALL, "4242", 61.3)
    assert "battery" in text
    assert gate_fanout.FAIL_WALL in text
    assert "elapsed=61.3s" in text
    assert "wall=420s" in text
    assert "child_pid=4242" in text


def test_fanout_report_shows_sibling_gate_states(tmp_path, monkeypatch) -> None:
    """Contention evidence: a live sibling and a finished sibling must appear."""
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    (status / "battery.pid").write_text("111")
    (status / "mypy.pid").write_text("222")
    (status / "ruff.rc").write_text("0")
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: True)
    text = gate_fanout._diagnose("battery", status, gate_fanout.FAIL_WALL, "111", 61.3)
    assert "mypy=running" in text
    assert "ruff=verdict:0" in text
