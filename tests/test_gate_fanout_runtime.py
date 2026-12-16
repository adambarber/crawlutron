"""The fan-out's wait/kill/cleanup runtime, driven through its own doors.

Complements test_precommit_battery_gate.py (chain declaration): these pin the
per-hook wait, the kill arm's ownership, atomic publish, and cleanup.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import gate_fanout
from tests._walk_primitives import read_file_text


def _status_with(tmp_path, *files: tuple[str, str], name: str = ".gate_fanout") -> Path:
    """A scratch status directory holding the named files."""
    status = tmp_path / name
    status.mkdir()
    for filename, text in files:
        (status / filename).write_text(text, encoding="utf-8")
    return status


def _watch_publish(monkeypatch) -> list[str]:
    """Record every publish call as name=text while still running the real publish."""
    real_publish = gate_fanout._publish
    published: list[str] = []

    def watching_publish(path: Path, text: str) -> None:
        published.append(f"{path.name}={text}")
        real_publish(path, text)

    monkeypatch.setattr(gate_fanout, "_publish", watching_publish)
    return published


def _verdict_writer(monkeypatch, rc: Path, code: str) -> None:
    """An alive probe that files a verdict before reporting the child gone."""

    def record_and_die(pid: int) -> bool:
        del pid
        rc.write_text(code, encoding="utf-8")
        return False

    monkeypatch.setattr(gate_fanout, "_alive", record_and_die)


def _wait_setup(tmp_path, monkeypatch, *, alive, respawn: bool = False):
    """One wall-kill wait over a live owned child at pid 111."""
    status = _status_with(tmp_path, ("battery.pid", "111"))
    pidfile = status / "battery.pid"
    killed: list[int] = []
    monkeypatch.setattr(gate_fanout, "_alive", alive)
    monkeypatch.setattr(gate_fanout.os, "killpg", lambda pid, sig: killed.append(pid))
    if respawn:
        monkeypatch.setattr(gate_fanout.time, "sleep", lambda _s: pidfile.write_text("222", encoding="utf-8"))
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "0.01")
    return status, killed


def _dispatch_case(tmp_path, monkeypatch, *, verdict: bool) -> list[str]:
    status = _status_with(tmp_path, *([("battery.rc", "0")] if verdict else []), name="key")
    spawned: list[str] = []
    monkeypatch.setattr(gate_fanout, "_gate_argv", lambda: {"battery": ["true"]})
    monkeypatch.setattr(gate_fanout, "_spawn", lambda hook_id, argv, status_dir: spawned.append(hook_id))
    gate_fanout._dispatch(status)
    return spawned


def _alive_with_killpg(monkeypatch, killpg) -> None:
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: True)
    monkeypatch.setattr(gate_fanout.os, "killpg", killpg)


def _stale_pidfile(tmp_path, pid: str, name: str = "mypy.pid") -> Path:
    status = _status_with(tmp_path, (name, pid))
    pidfile = status / name
    stale = time.time() - gate_fanout._wall_seconds() - 1
    os.utime(pidfile, (stale, stale))
    return pidfile


def test_fanout_distinguishes_child_death_from_wall(tmp_path, monkeypatch, capsys) -> None:
    """The two failure modes must emit different reason tokens."""
    status = _status_with(tmp_path, ("battery.pid", "4242"))
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: False)
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "0.01")
    code = gate_fanout._wait_own("battery", status)
    assert code == 1
    assert gate_fanout.FAIL_DIED in capsys.readouterr().err


def test_fanout_wall_kill_reports_wall_reason(tmp_path, monkeypatch, capsys) -> None:
    """A wall kill of a live child must say so, not 'died or hit the wall'."""
    status = _status_with(tmp_path, ("battery.pid", "4242"))
    _alive_with_killpg(monkeypatch, lambda pid, sig: None)
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "0.01")
    code = gate_fanout._wait_own("battery", status)
    assert code == 1
    assert gate_fanout.FAIL_WALL in capsys.readouterr().err


def test_a_stale_pidfile_from_another_runner_is_not_a_hung_child(tmp_path, monkeypatch) -> None:
    """The red: a pidfile whose group is gone used to kill the whole gate.

    Every gate job shares one CI cache key, so a pidfile from another runner reads as
    "a hung child from an earlier run": `killpg` on a missing group raised and died.
    """
    pidfile = _stale_pidfile(tmp_path, str(2**31 - 1))

    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: True)  # stale but "live"

    assert gate_fanout._child_is_running(pidfile) is False


def test_a_foreign_pid_group_is_never_signalled(tmp_path, monkeypatch) -> None:
    """The hazard behind the crash: a reused pid names someone else's group.

    A stale pid can be alive as an unrelated process on the same host, so the kill
    must be refused, not delivered -- otherwise CI takes out a process it never owned.
    """
    pidfile = _stale_pidfile(tmp_path, "4242")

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
    status = _status_with(tmp_path, ("mypy.pid", "4242"))
    pidfile = status / "mypy.pid"

    _alive_with_killpg(monkeypatch, lambda pid, sig: pytest.fail(f"killed a live child (sig={sig})"))

    assert gate_fanout._child_is_running(pidfile) is True


def test_partial_run_status_dir_is_cleaned_in_finally(tmp_path, monkeypatch) -> None:
    """A killed partial run must not leave status residue behind."""
    status = _status_with(tmp_path, ("ruff.rc", "0"), ("mypy.pid", "999999"), ("mypy.log", "partial"))

    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: False)

    gate_fanout._cleanup(status)

    assert not any(status.iterdir())


def test_a_passing_verdict_written_as_the_child_exits_outranks_the_death_inference(
    tmp_path, monkeypatch, capsys
) -> None:
    """The child can record rc=0 and exit between the verdict probe and the death probe."""
    status = _status_with(tmp_path, ("battery.pid", "4242"))
    rc = status / "battery.rc"
    _verdict_writer(monkeypatch, rc, "0")

    assert gate_fanout._wait_own("battery", status) == 0
    assert gate_fanout.FAIL_DIED not in capsys.readouterr().err


def test_a_failing_verdict_written_as_the_child_exits_is_not_a_death(tmp_path, monkeypatch, capsys) -> None:
    """An rc=1 that lands in the same window is a verdict, so no death diagnosis."""
    status = _status_with(tmp_path, ("battery.pid", "4242"))
    rc = status / "battery.rc"
    _verdict_writer(monkeypatch, rc, "1")

    assert gate_fanout._wait_own("battery", status) == 1
    assert gate_fanout.FAIL_DIED not in capsys.readouterr().err


def test_an_empty_verdict_after_a_death_is_not_a_verdict(tmp_path, monkeypatch, capsys) -> None:
    """An empty rc is residue from an interrupted run, not a verdict: the death stands."""
    status = _status_with(tmp_path, ("battery.pid", "4242"), ("battery.rc", ""))
    monkeypatch.setattr(gate_fanout, "_alive", lambda pid: False)

    assert gate_fanout._wait_own("battery", status) == 1
    assert gate_fanout.FAIL_DIED in capsys.readouterr().err


def test_a_respawned_sibling_is_never_signalled(tmp_path, monkeypatch) -> None:
    """Kills the kill-the-pidfile's-current-pid mutants: the arm is scoped to the pid it
    observed, so a sibling that respawned mid-wait keeps its group and its pidfile."""
    status, killed = _wait_setup(tmp_path, monkeypatch, alive=lambda pid: True, respawn=True)

    assert gate_fanout._wait_own("battery", status) == 1
    assert killed == [], "the replacement run's group was signalled"
    assert read_file_text(status / "battery.pid") == "222", "the sibling's pidfile was unlinked"


def test_liveness_follows_the_current_pidfile_holder(tmp_path, monkeypatch, capsys) -> None:
    """Kills the check-the-observed-pid mutants: after a respawn the current holder is
    what can file a verdict, so its death ends the wait at once as CHILD_DIED."""
    status, killed = _wait_setup(tmp_path, monkeypatch, alive=lambda pid: pid == 111, respawn=True)

    assert gate_fanout._wait_own("battery", status) == 1
    err = capsys.readouterr().err
    assert gate_fanout.FAIL_DIED in err and gate_fanout.FAIL_WALL not in err
    assert killed == [], "the sibling's group was signalled"


def test_an_unchanged_pidfile_is_killed_and_dropped(tmp_path, monkeypatch) -> None:
    """Kills the never-kill mutant: with no respawn the observed pid's group IS ours to
    kill and its pidfile ours to drop."""
    status, killed = _wait_setup(tmp_path, monkeypatch, alive=lambda pid: True)

    assert gate_fanout._wait_own("battery", status) == 1
    assert killed == [111], "the owned group survived a wall kill"
    assert not (status / "battery.pid").exists(), "the dead run's pidfile outlived it"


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
    status = _status_with(tmp_path, ("battery.pid", "4242"), ("battery.rc", "0"))
    _alive_with_killpg(monkeypatch, lambda pid, sig: pytest.fail(f"killed after a verdict (sig={sig})"))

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
    tmp = tmp_path / "battery.pid.tmp"
    written: list[Path] = []
    real_write = Path.write_text
    real_replace = os.replace

    def record(self: Path, text: str, *args, **kwargs) -> int:
        written.append(self)
        return real_write(self, text, *args, **kwargs)

    def record_replace(src: Path, dst: Path) -> None:
        written.append(src)
        real_replace(src, dst)

    monkeypatch.setattr(Path, "write_text", record)
    monkeypatch.setattr(gate_fanout.os, "replace", record_replace)
    gate_fanout._publish(dest, "222")

    assert read_file_text(dest) == "222"
    assert written == [tmp, tmp], f"published in place: {written}"
    assert not tmp.exists()


def test_spawn_records_the_child_pid_through_publish(tmp_path, monkeypatch) -> None:
    """A normal first run publishes the pid atomically, never a truncate-then-write."""
    status = _status_with(tmp_path, name="key")
    published = _watch_publish(monkeypatch)
    monkeypatch.setattr(gate_fanout.subprocess, "Popen", lambda *a, **k: SimpleNamespace(pid=4321))
    gate_fanout._spawn("battery", ["true"], status)
    assert published == ["battery.pid=4321"]
    assert read_file_text(status / "battery.pid") == "4321"


def test_child_publishes_its_verdict_through_publish(tmp_path, monkeypatch) -> None:
    """Kills the truncate-in-place and no-publish mutants at the child's rc site: the
    verdict must arrive via _publish (sibling then replace), never a direct write."""
    rc = tmp_path / "battery.rc"
    published = _watch_publish(monkeypatch)
    monkeypatch.setattr(
        gate_fanout, "_run_gate", lambda argv: SimpleNamespace(returncode=7, stdout="", stderr="")
    )

    assert gate_fanout._child(str(rc), ["true"]) == 7
    assert published == ["battery.rc=7"], f"the verdict bypassed _publish: {published}"
    assert read_file_text(rc) == "7"
    assert not (tmp_path / "battery.rc.tmp").exists(), "the publish sibling outlived the replace"


@pytest.mark.parametrize("abort_rc", [-6, 134])
def test_child_retries_once_on_an_abort_verdict(tmp_path, monkeypatch, abort_rc) -> None:
    """Kills the retry-first-attempt mutant: an abort rc with no 'failed' report runs the
    gate a second time, and only the LAST attempt is published."""
    rc = tmp_path / "battery.rc"
    calls: list[int] = []
    published = _watch_publish(monkeypatch)

    def run_gate(argv: list[str]) -> SimpleNamespace:
        del argv
        calls.append(abort_rc)
        code = abort_rc if len(calls) == 1 else 0
        return SimpleNamespace(returncode=code, stdout="", stderr="")

    monkeypatch.setattr(gate_fanout, "_run_gate", run_gate)
    monkeypatch.setattr(gate_fanout.time, "sleep", lambda _s: None)

    assert gate_fanout._child(str(rc), ["true"]) == 0
    assert calls == [abort_rc, abort_rc], "the abort verdict was not retried once"
    assert published == ["battery.rc=0"], f"the first attempt's verdict was published: {published}"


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
    spawned = _dispatch_case(tmp_path, monkeypatch, verdict=True)

    assert spawned == []


def test_a_new_digest_dir_has_no_cached_verdict_and_respawns(tmp_path, monkeypatch) -> None:
    """The other direction: a new digest's status dir carries no verdict, so it spawns."""
    spawned = _dispatch_case(tmp_path, monkeypatch, verdict=False)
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
