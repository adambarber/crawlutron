"""The pre-commit chain admits a commit only through the full randomized battery.

The old chain ran tree-shape gates plus a pytest subset, so a behavioral
regression could land hooks-green. Each test names the mutant it kills.
"""

from __future__ import annotations

import os
import re
import shlex
import time
from pathlib import Path
from types import SimpleNamespace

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
from tests._walk_primitives import read_file_text
from tests.config._ci_model import PRECOMMIT

BATTERY_HOOK_ID = "battery"


def _config() -> str:
    return CONFIG_PATH.read_text(encoding="utf-8")


def _battery(hooks: list[tuple[str, dict[str, object]]]) -> dict[str, object]:
    found = [block for hook_id, block in hooks if hook_id == BATTERY_HOOK_ID]
    assert len(found) == 1, f"exactly one {BATTERY_HOOK_ID} hook required, found {len(found)}"
    return found[0]


def test_the_battery_hook_is_declared_at_pre_commit() -> None:
    """Kills the delete-the-battery-hook mutant: remove the hook and the chain
    is tree-shape-only again, so a behavioral regression lands hooks-green."""
    battery = _battery(_hook_blocks(_config()))
    assert battery["stages"] == ["pre-commit"]
    assert _field(battery, "files") == ENFORCEMENT_TRIGGER_PATTERN
    assert ENGINE_MODULE in _entry(battery)


def test_one_pytest_child_runs_at_pre_commit_and_it_is_the_battery() -> None:
    """Kills the resurrect-a-subset-pytest-hook mutant: any second pre-commit
    pytest child (the retired invariants-subset shape) reds the census, as does
    a battery missing from the whole-chain pytest surface."""
    at_commit = [
        hook.id for hook in PRECOMMIT.hooks if hook.runs_at("pre-commit") and "-m pytest" in hook.entry
    ]
    assert at_commit == [BATTERY_HOOK_ID], f"pre-commit pytest children: {at_commit}"
    everywhere = {hook.id for hook in PRECOMMIT.hooks if "-m pytest" in hook.entry}
    assert everywhere == {BATTERY_HOOK_ID}, (
        f"unexpected pytest surfaces in the hook chain: {sorted(everywhere)}"
    )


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


def test_fanout_distinguishes_child_death_from_wall(tmp_path, monkeypatch, capsys) -> None:
    """The two failure modes must emit different reason tokens."""
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    (status / "battery.pid").write_text("4242")
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: False)
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "0.01")
    code = gate_fanout._wait_own("battery", status)
    assert code == 1
    assert gate_fanout.FAIL_DIED in capsys.readouterr().err


def test_fanout_wall_kill_reports_wall_reason(tmp_path, monkeypatch, capsys) -> None:
    """A wall kill of a live child must say so, not 'died or hit the wall'."""
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    (status / "battery.pid").write_text("4242")
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: True)
    monkeypatch.setattr(gate_fanout.os, "killpg", lambda pid, sig: None)
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "0.01")
    code = gate_fanout._wait_own("battery", status)
    assert code == 1
    assert gate_fanout.FAIL_WALL in capsys.readouterr().err


def test_a_stale_pidfile_from_another_runner_is_not_a_hung_child(tmp_path, monkeypatch) -> None:
    """The red: a pidfile whose group is gone used to kill the whole gate.

    Every gate job shares one CI cache key, so a pidfile from another runner reads as
    "a hung child from an earlier run": `killpg` on a missing group raised and died.
    """
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    pidfile = status / "mypy.pid"
    pidfile.write_text(str(2**31 - 1), encoding="utf-8")  # no such process
    stale = time.time() - gate_fanout._wall_seconds() - 1
    os.utime(pidfile, (stale, stale))

    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: True)  # stale but "live"

    assert gate_fanout._child_is_running(pidfile) is False


def test_a_foreign_pid_group_is_never_signalled(tmp_path, monkeypatch) -> None:
    """The hazard behind the crash: a reused pid names someone else's group.

    A stale pid can be alive as an unrelated process on the same host, so the kill
    must be refused, not delivered -- otherwise CI takes out a process it never owned.
    """
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    pidfile = status / "mypy.pid"
    pidfile.write_text("4242", encoding="utf-8")
    stale = time.time() - gate_fanout._wall_seconds() - 1
    os.utime(pidfile, (stale, stale))

    signalled: list[int] = []
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: True)

    def refuse(pid: int, sig: int) -> None:
        signalled.append(pid)
        del sig  # sig is the signal number; refuse is a killpg stand-in that never inspects it
        raise PermissionError

    monkeypatch.setattr(gate_fanout.os, "killpg", refuse)

    assert gate_fanout._child_is_running(pidfile) is False
    assert signalled == [4242], "the kill was attempted, so the refusal path is what was exercised"


def test_a_fresh_live_child_is_left_alone(tmp_path, monkeypatch) -> None:
    """The other direction: a live child inside the wall keeps running."""
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    pidfile = status / "mypy.pid"
    pidfile.write_text("4242", encoding="utf-8")

    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: True)
    monkeypatch.setattr(
        gate_fanout.os, "killpg", lambda pid, sig: pytest.fail(f"killed a live child (sig={sig})")
    )

    assert gate_fanout._child_is_running(pidfile) is True


def test_partial_run_status_dir_is_cleaned_in_finally(tmp_path, monkeypatch) -> None:
    """A killed partial run must not leave status residue behind."""
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    (status / "ruff.rc").write_text("0", encoding="utf-8")
    (status / "mypy.pid").write_text("999999", encoding="utf-8")
    (status / "mypy.log").write_text("partial", encoding="utf-8")

    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: False)

    gate_fanout._cleanup(status)

    assert not any(status.iterdir())


def test_a_passing_verdict_written_as_the_child_exits_outranks_the_death_inference(
    tmp_path, monkeypatch, capsys
) -> None:
    """The child can record rc=0 and exit between the verdict probe and the death probe."""
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    (status / "battery.pid").write_text("4242", encoding="utf-8")
    rc = status / "battery.rc"

    def record_and_die(pid: int) -> bool:
        del pid
        rc.write_text("0", encoding="utf-8")
        return False

    monkeypatch.setattr(gate_fanout, "_alive", record_and_die)

    assert gate_fanout._wait_own("battery", status) == 0
    assert gate_fanout.FAIL_DIED not in capsys.readouterr().err


def test_a_failing_verdict_written_as_the_child_exits_is_not_a_death(tmp_path, monkeypatch, capsys) -> None:
    """An rc=1 that lands in the same window is a verdict, so no death diagnosis."""
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    (status / "battery.pid").write_text("4242", encoding="utf-8")
    rc = status / "battery.rc"

    def record_and_die(pid: int) -> bool:
        del pid
        rc.write_text("1", encoding="utf-8")
        return False

    monkeypatch.setattr(gate_fanout, "_alive", record_and_die)

    assert gate_fanout._wait_own("battery", status) == 1
    assert gate_fanout.FAIL_DIED not in capsys.readouterr().err


def test_an_empty_verdict_after_a_death_is_not_a_verdict(tmp_path, monkeypatch, capsys) -> None:
    """An empty rc is residue from an interrupted run, not a verdict: the death stands."""
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    (status / "battery.pid").write_text("4242", encoding="utf-8")
    (status / "battery.rc").write_text("", encoding="utf-8")
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: False)

    assert gate_fanout._wait_own("battery", status) == 1
    assert gate_fanout.FAIL_DIED in capsys.readouterr().err


def test_a_pidfile_replaced_before_the_kill_arm_is_never_signalled(tmp_path, monkeypatch, capsys) -> None:
    """Kills the kill-the-new-group mutant: a sibling run can respawn and rewrite the
    pidfile between our read and the kill, so only the pid we observed is ours."""
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    pidfile = status / "battery.pid"
    pidfile.write_text("111", encoding="utf-8")
    reads = iter([111, 222])

    def recorded_pid(path: Path) -> int | None:
        value = next(reads, 222)
        path.write_text(str(value), encoding="utf-8")
        return value

    monkeypatch.setattr(gate_fanout, "_recorded_pid", recorded_pid)
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: True)
    killed: list[int] = []
    monkeypatch.setattr(gate_fanout.os, "killpg", lambda pid, sig: killed.append(pid))
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "0.01")

    assert gate_fanout._wait_own("battery", status) == 1
    assert killed == [], "the replacement run's group was signalled"
    assert read_file_text(pidfile) == "222", "the sibling's pidfile was unlinked"
    assert "child_pid=111" in capsys.readouterr().err


@pytest.mark.parametrize(
    "text, expected",
    [
        ("4242", 4242),
        ("", None),
        ("   ", None),
        ("not-a-pid", None),
        ("-5", None),
        ("0", None),
        ("12345678901", None),
    ],
)
def test_the_pid_door_admits_only_a_positive_decimal(tmp_path, text, expected) -> None:
    """Every reader shares one contract: junk is 'no child', never a live group."""
    path = tmp_path / "battery.pid"
    path.write_text(text, encoding="utf-8")
    assert gate_fanout._recorded_pid(path) == expected


def test_the_pid_door_reads_a_missing_file_as_no_child(tmp_path) -> None:
    """An absent pidfile is no child of ours, not a crash for the reader."""
    assert gate_fanout._recorded_pid(tmp_path / "absent.pid") is None


def test_a_verdict_already_filed_returns_without_a_kill(tmp_path, monkeypatch) -> None:
    """A filed verdict is taken at the first probe: no wall wait, no kill."""
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    (status / "battery.pid").write_text("4242", encoding="utf-8")
    (status / "battery.rc").write_text("0", encoding="utf-8")
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: True)
    monkeypatch.setattr(
        gate_fanout.os, "killpg", lambda pid, sig: pytest.fail(f"killed after a verdict (sig={sig})")
    )

    assert gate_fanout._wait_own("battery", status) == 0


def test_a_negative_pidfile_never_reads_as_a_live_child(tmp_path, monkeypatch) -> None:
    """The door's contract at the reader: a negative value is not a child of ours."""
    status = tmp_path / "key"
    status.mkdir()
    pidfile = status / "mypy.pid"
    pidfile.write_text("-5", encoding="utf-8")
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: True)
    assert gate_fanout._child_is_running(pidfile) is False


def test_a_zero_pid_is_reported_exited_not_running(tmp_path, monkeypatch) -> None:
    """The door's contract at the diagnosis seam: zero is not a live child."""
    status = tmp_path / "key"
    status.mkdir()
    (status / "mypy.pid").write_text("0", encoding="utf-8")
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: True)
    assert "mypy=exited-no-verdict" in gate_fanout._sibling_states(status, "battery")


def test_publish_writes_a_sibling_then_replaces(tmp_path, monkeypatch) -> None:
    """Kills the truncate-in-place mutant: a direct write of the destination would let
    a reader observe a prefix or an empty intermediate, so publish swaps a sibling."""
    dest = tmp_path / "battery.pid"
    dest.write_text("111", encoding="utf-8")
    written: list[Path] = []
    real_write = Path.write_text

    def record(self: Path, text: str, *args, **kwargs):
        written.append(self)
        return real_write(self, text, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", record)
    gate_fanout._publish(dest, "222")

    assert read_file_text(dest) == "222"
    assert written and all(path != dest for path in written), "published in place"
    assert not (tmp_path / "battery.pid.tmp").exists()


def test_spawn_records_the_child_pid_through_publish(tmp_path, monkeypatch) -> None:
    """A normal first run publishes the pid atomically, never a truncate-then-write."""
    status = tmp_path / "key"
    status.mkdir()
    published: list[str] = []

    def fake_publish(path: Path, text: str) -> None:
        published.append(f"{path.name}={text}")
        path.write_text(text, encoding="utf-8")

    monkeypatch.setattr(gate_fanout, "_publish", fake_publish)
    monkeypatch.setattr(gate_fanout.subprocess, "Popen", lambda *a, **k: SimpleNamespace(pid=4321))
    gate_fanout._spawn("battery", ["true"], status)
    assert published == ["battery.pid=4321"]


def test_an_empty_pidfile_stops_cleanup_from_wiping_siblings(tmp_path) -> None:
    """Kills the empty-pid harm: the old reader called an empty pidfile 'no child', so
    cleanup wiped the whole dir. Empty is 'nothing to do', never a sibling unlink."""
    status = tmp_path / "key"
    status.mkdir()
    (status / "battery.pid").write_text("", encoding="utf-8")
    (status / "battery.rc").write_text("0", encoding="utf-8")
    (status / "battery.log").write_text("gate output", encoding="utf-8")
    (status / "ruff.rc").write_text("0", encoding="utf-8")

    gate_fanout._cleanup(status)

    assert (status / "battery.rc").is_file()
    assert (status / "ruff.rc").is_file()
    assert (status / "battery.log").is_file()


def test_a_finished_run_wipes_its_verdicts(tmp_path) -> None:
    """The finally-wipe invalidates this digest's verdict cache once every child settled."""
    status = tmp_path / "key"
    status.mkdir()
    (status / "battery.rc").write_text("0", encoding="utf-8")
    (status / "ruff.rc").write_text("0", encoding="utf-8")
    (status / "ruff.log").write_text("done", encoding="utf-8")

    gate_fanout._cleanup(status)

    assert not (status / "battery.rc").is_file()
    assert not (status / "ruff.rc").is_file()
    assert not (status / "ruff.log").is_file()


def test_a_filed_verdict_is_reused_without_respawning(tmp_path, monkeypatch) -> None:
    """Cache reuse: a second hook invocation for the same digest finds the .rc and does
    not re-spawn the child (the rc is the artifact seam)."""
    status = tmp_path / "key"
    status.mkdir()
    (status / "battery.rc").write_text("0", encoding="utf-8")
    spawned: list[str] = []
    monkeypatch.setattr(gate_fanout, "_gate_argv", lambda: {"battery": ["true"]})
    monkeypatch.setattr(gate_fanout, "_spawn", lambda hook_id, argv, status_dir: spawned.append(hook_id))

    gate_fanout._dispatch(status)

    assert spawned == []


def test_a_new_digest_dir_has_no_cached_verdict_and_respawns(tmp_path, monkeypatch) -> None:
    """The other direction: a new digest's status dir carries no verdict, so it spawns."""
    status = tmp_path / "other-key"
    status.mkdir()
    spawned: list[str] = []
    monkeypatch.setattr(gate_fanout, "_gate_argv", lambda: {"battery": ["true"]})
    monkeypatch.setattr(gate_fanout, "_spawn", lambda hook_id, argv, status_dir: spawned.append(hook_id))

    gate_fanout._dispatch(status)

    assert spawned == ["battery"]


@pytest.mark.parametrize("planted", ["dead-pid", "nothing"])
def test_a_child_that_cannot_report_fails_without_burning_the_wall(
    tmp_path, monkeypatch, capsys, planted
) -> None:
    """Kills the poll-to-the-wall mutant: a dead pid or a vanished pidfile means the
    child can never file a verdict, so it is FAIL_DIED at once -- zero sleeps."""
    status = tmp_path / ".gate_fanout"
    status.mkdir()
    if planted == "dead-pid":
        (status / "battery.pid").write_text("4242", encoding="utf-8")
    sleeps: list[float] = []
    monkeypatch.setattr(gate_fanout.time, "sleep", sleeps.append)
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: False)
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "0.01")

    assert gate_fanout._wait_own("battery", status) == 1
    assert gate_fanout.FAIL_DIED in capsys.readouterr().err
    assert sleeps == [], "the wait polled toward the wall with nothing to wait for"
