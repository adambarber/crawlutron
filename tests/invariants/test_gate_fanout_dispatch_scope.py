"""Dispatch scope: a CI job spawns its own hook only; a local run fans out as before.

Each test names the mutant it kills. The mode is resolved by this engine, never by
the shell door, so a local run and a CI job reach it through the same call.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from scripts import gate_fanout

DISPATCH_ENV = "GATE_FANOUT_DISPATCH"
CI_ENV = "GITHUB_ACTIONS"


class RunSpy:
    """Records the door's decisions so a refusal can be proven to happen first."""

    def __init__(self, status: Path) -> None:
        self.status_path = status
        self.status_calls = 0
        self.purge_calls = 0
        self.dispatch_calls: list[str | None] = []
        self.wait_calls: list[str] = []
        self.cleanup_calls = 0

    def status_dir(self) -> Path:
        self.status_calls += 1
        return self.status_path

    def purge(self, *_args: object) -> None:
        self.purge_calls += 1

    def dispatch(self, _status_dir: Path, only: str | None = None, lock_fd: int | None = None) -> None:
        del lock_fd
        self.dispatch_calls.append(only)

    def wait(self, hook_id: str, _status_dir: Path) -> int:
        self.wait_calls.append(hook_id)
        return 0

    def cleanup(self, *_args: object) -> None:
        self.cleanup_calls += 1

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(gate_fanout, "_status_dir", self.status_dir)
        monkeypatch.setattr(gate_fanout, "_purge", self.purge)
        # The machine-wide lock is shared with any real battery; take a private one.
        monkeypatch.setattr(
            gate_fanout.battery_lock,
            "battery_lock_path",
            lambda capture: self.status_path.parent / "battery-gate.lock",
        )
        monkeypatch.setattr(gate_fanout, "_dispatch", self.dispatch)
        monkeypatch.setattr(gate_fanout, "_wait_own", self.wait)
        monkeypatch.setattr(gate_fanout, "_cleanup", self.cleanup)


def _clear_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DISPATCH_ENV, raising=False)
    monkeypatch.delenv(CI_ENV, raising=False)


def _main_argv(
    monkeypatch: pytest.MonkeyPatch,
    *argv: str,
    dispatch: str | None = None,
    ci: str | None = None,
) -> None:
    _clear_mode(monkeypatch)
    if dispatch is not None:
        monkeypatch.setenv(DISPATCH_ENV, dispatch)
    if ci is not None:
        monkeypatch.setenv(CI_ENV, ci)
    monkeypatch.setattr(sys, "argv", ["scripts/gate_fanout.py", *argv])


def _spy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RunSpy:
    spy = RunSpy(tmp_path / "status")
    spy.install(monkeypatch)
    return spy


def _spawned_hooks(monkeypatch: pytest.MonkeyPatch, status_dir: Path, only: str | None = None) -> list[str]:
    spawned: list[str] = []

    def record(hook_id: str, _argv: list[str], _status_dir: Path) -> None:
        spawned.append(hook_id)

    monkeypatch.setattr(gate_fanout, "_spawn", record)
    gate_fanout._dispatch(status_dir, only=only)
    return spawned


def test_the_unset_mode_spawns_every_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """QUIET: deleting the local branch (or defaulting to own) reds this row."""
    _clear_mode(monkeypatch)
    assert gate_fanout._dispatch_mode() == "all"


@pytest.mark.parametrize("declared", ["true", "TRUE", "True"])
def test_ci_detection_selects_the_own_scope(monkeypatch: pytest.MonkeyPatch, declared: str) -> None:
    """Kills the ignore-CI and the case-sensitive mutants.

    GitHub exports the literal ``true``; the parser lowercases like every other
    workflow reader, so a capitalised value still scopes the run to one hook.
    """
    _clear_mode(monkeypatch)
    monkeypatch.setenv(CI_ENV, declared)
    assert gate_fanout._dispatch_mode() == "own"


def test_an_empty_ci_flag_is_not_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the presence-not-value mutant: ``GITHUB_ACTIONS=`` must not scope a run."""
    _clear_mode(monkeypatch)
    monkeypatch.setenv(CI_ENV, "")
    assert gate_fanout._dispatch_mode() == "all"


@pytest.mark.parametrize("declared", ["false", "False", "FALSE", "0", "no"])
def test_a_false_ci_flag_is_not_ci(monkeypatch: pytest.MonkeyPatch, declared: str) -> None:
    """Kills the truthiness mutant: a set ``GITHUB_ACTIONS=false`` is not CI."""
    _clear_mode(monkeypatch)
    monkeypatch.setenv(CI_ENV, declared)
    assert gate_fanout._dispatch_mode() == "all"


@pytest.mark.parametrize("declared", ["all", "own"])
def test_the_explicit_mode_wins_over_ci(monkeypatch: pytest.MonkeyPatch, declared: str) -> None:
    """Kills the CI-precedence mutant: the door's explicit answer must be honoured."""
    _clear_mode(monkeypatch)
    monkeypatch.setenv(CI_ENV, "true")
    monkeypatch.setenv(DISPATCH_ENV, declared)
    assert gate_fanout._dispatch_mode() == declared


def test_an_explicit_own_outside_ci_stays_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the CI-only-owns mutant: an operator opt-in must work off CI too."""
    _clear_mode(monkeypatch)
    monkeypatch.setenv(DISPATCH_ENV, "own")
    assert gate_fanout._dispatch_mode() == "own"


@pytest.mark.parametrize("declared", ["OWN", " own ", "onw", "all ", "1", "own,all"])
def test_a_garbage_mode_refuses_rather_than_degrading(monkeypatch: pytest.MonkeyPatch, declared: str) -> None:
    """Kills the normalize-or-ignore mutant: garbage must never spawn every gate."""
    _clear_mode(monkeypatch)
    monkeypatch.setenv(DISPATCH_ENV, declared)
    with pytest.raises(ValueError, match=DISPATCH_ENV):
        gate_fanout._dispatch_mode()


def test_an_empty_mode_falls_through_to_ci_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the empty-string-is-garbage mutant: an exported empty value means unset."""
    _clear_mode(monkeypatch)
    monkeypatch.setenv(DISPATCH_ENV, "")
    assert gate_fanout._dispatch_mode() == "all"
    monkeypatch.setenv(CI_ENV, "true")
    assert gate_fanout._dispatch_mode() == "own"


def test_own_scope_spawns_only_the_requesting_gate(tmp_path: Path, monkeypatch) -> None:
    """RED of the ticket: own scope spawns exactly [ruff], never the roster."""
    spawned = _spawned_hooks(monkeypatch, tmp_path / "key", only="ruff")
    assert spawned == ["ruff"]


def test_all_scope_spawns_the_whole_roster(tmp_path: Path, monkeypatch) -> None:
    """QUIET: the unfiltered roster is unchanged, so local fan-out keeps its shape."""
    spawned = _spawned_hooks(monkeypatch, tmp_path / "key")
    roster = list(gate_fanout._gate_argv())
    assert spawned == roster
    assert len(roster) > 1


def test_own_mode_without_a_hook_refuses_before_any_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The refuse-garbage law: no requesting hook must exit 2, never idle 420s."""
    spy = _spy(monkeypatch, tmp_path)
    _main_argv(monkeypatch, dispatch="own")
    assert gate_fanout.main() == 2
    err = capsys.readouterr().err
    assert "mode=own" in err
    assert "argv[1]" in err
    assert spy.status_calls == 0
    assert spy.dispatch_calls == []
    assert spy.wait_calls == []


def test_own_mode_with_an_unknown_hook_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the spawn-an-unknown-hook mutant: a typo must not wait on a ghost child."""
    spy = _spy(monkeypatch, tmp_path)
    _main_argv(monkeypatch, "not-a-gate", dispatch="own")
    assert gate_fanout.main() == 2
    assert "not-a-gate" in capsys.readouterr().err
    assert spy.dispatch_calls == []
    assert spy.wait_calls == []


@pytest.mark.parametrize("declared", ["OWN", " own ", "onw"])
def test_garbage_mode_exits_two_without_dispatching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], declared: str
) -> None:
    """DISTINGUISH: a garbage verdict is exit 2, never a downgrade to the roster."""
    spy = _spy(monkeypatch, tmp_path)
    _main_argv(monkeypatch, "ruff", dispatch=declared)
    assert gate_fanout.main() == 2
    assert DISPATCH_ENV in capsys.readouterr().err
    assert spy.dispatch_calls == []
    assert spy.wait_calls == []


def test_own_mode_reports_the_scope_and_spawns_only_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Visible opt-in: an accidental local own run must say so on stderr."""
    spy = _spy(monkeypatch, tmp_path)
    _main_argv(monkeypatch, "ruff", dispatch="own")
    assert gate_fanout.main() == 0
    assert spy.dispatch_calls == ["ruff"]
    assert spy.wait_calls == ["ruff"]
    assert "mode=own" in capsys.readouterr().err


def test_ci_detected_mode_scopes_to_the_job_hook(tmp_path: Path, monkeypatch) -> None:
    """The CI census: a job naming mypy spawns mypy alone, not eleven children."""
    spy = _spy(monkeypatch, tmp_path)
    _main_argv(monkeypatch, "mypy", ci="true")
    assert gate_fanout.main() == 0
    assert spy.dispatch_calls == ["mypy"]
    assert spy.wait_calls == ["mypy"]


def test_all_mode_keeps_the_full_fanout(tmp_path: Path, monkeypatch) -> None:
    """QUIET: unset env and unset CI dispatch unfiltered, exactly as today."""
    spy = _spy(monkeypatch, tmp_path)
    _main_argv(monkeypatch, "ruff")
    assert gate_fanout.main() == 0
    assert spy.dispatch_calls == [None]
    assert spy.wait_calls == ["ruff"]


def test_the_signal_door_suppresses_a_vanished_group(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the unguarded-kill mutant at the shared door: ESRCH must not escape."""

    def gone(_pid: int, _sig: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(gate_fanout.os, "killpg", gone)
    gate_fanout._kill_group(123)


def test_the_signal_door_suppresses_a_foreign_group(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the unguarded-kill mutant: a reused pid group must not crash the gate."""

    def foreign(_pid: int, _sig: int) -> None:
        raise PermissionError

    monkeypatch.setattr(gate_fanout.os, "killpg", foreign)
    gate_fanout._kill_group(4242)


def test_the_signal_door_delivers_sigkill_to_a_held_group(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the never-signal mutant: suppression must not swallow a live kill."""
    seen: list[tuple[int, int]] = []

    def record(pid: int, sig: int) -> None:
        seen.append((pid, sig))

    monkeypatch.setattr(gate_fanout.os, "killpg", record)
    gate_fanout._kill_group(4242)
    assert seen == [(4242, 9)]


def _plant_wait_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seconds: str) -> Path:
    status = tmp_path / "status"
    status.mkdir()
    (status / "battery.pid").write_text("4242")
    monkeypatch.setattr(gate_fanout, "_alive", lambda _pid: True)
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", seconds)
    return status


def test_a_wall_kill_of_a_foreign_group_still_reports_the_wall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Parity: the wait path's kill of a zombie group keeps its diagnostic tail."""
    status = _plant_wait_status(tmp_path, monkeypatch, "0.01")

    def foreign(_pid: int, _sig: int) -> None:
        raise PermissionError

    monkeypatch.setattr(gate_fanout.os, "killpg", foreign)
    assert gate_fanout._wait_own("battery", status) == 1
    err = capsys.readouterr().err
    assert gate_fanout.FAIL_WALL in err
    assert not (status / "battery.pid").exists()


def test_the_wall_is_read_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the import-time mutant: one process can dial a different wall per call."""
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "321")
    assert gate_fanout._wall_seconds() == 321.0
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "0.5")
    assert gate_fanout._wall_seconds() == 0.5


def test_the_diagnose_line_reports_the_dialed_wall(monkeypatch: pytest.MonkeyPatch) -> None:
    """The failure line must name the wall actually in force, not a frozen default."""
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "99")
    text = gate_fanout._diagnose("battery", Path("/none"), gate_fanout.FAIL_WALL, "4242", 61.3)
    assert "wall=99s" in text


def test_a_malformed_wall_names_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the bare-float mutant: the refusal says which key is wrong."""
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "64s")
    with pytest.raises(ValueError, match="GATE_FANOUT_WALL_SECONDS"):
        gate_fanout._wall_seconds()


def test_a_malformed_wall_refuses_before_any_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the crash mutant: a non-numeric wall is exit 2 naming the variable."""
    spy = _spy(monkeypatch, tmp_path)
    _main_argv(monkeypatch, "ruff")
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "soon")
    assert gate_fanout.main() == 2
    err = capsys.readouterr().err
    assert "GATE_FANOUT_WALL_SECONDS" in err
    assert "soon" in err
    assert spy.status_calls == 0
    assert spy.dispatch_calls == []
    assert spy.wait_calls == []


def test_a_malformed_wall_never_masks_the_verdict_in_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills the mask mutant: a broken wall in the finally must not raise."""
    status = _plant_wait_status(tmp_path, monkeypatch, "not-a-number")
    gate_fanout._cleanup(status)
    assert (status / "battery.pid").exists()


@pytest.mark.parametrize("declared", ["0", "-1", "nan", "inf", "1e999"])
def test_a_non_positive_or_non_finite_wall_refuses_before_any_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    declared: str,
) -> None:
    """Kills the float-accepts-anything mutant: nan/inf/0/negative cannot bound a wait.

    A ``nan`` wall makes every deadline comparison false; ``1e999`` parses to
    infinity. Each must refuse with the named exit 2 before spawning anything.
    """
    spy = _spy(monkeypatch, tmp_path)
    _main_argv(monkeypatch, "ruff")
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", declared)
    assert gate_fanout.main() == 2
    err = capsys.readouterr().err
    assert "GATE_FANOUT_WALL_SECONDS" in err
    assert declared in err
    assert spy.status_calls == 0
    assert spy.dispatch_calls == []
    assert spy.wait_calls == []


def test_a_positive_finite_wall_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """QUIET: a normal wall still runs the gate, so the guard bounds only bad values."""
    spy = _spy(monkeypatch, tmp_path)
    _main_argv(monkeypatch, "ruff")
    monkeypatch.setenv("GATE_FANOUT_WALL_SECONDS", "30")
    assert gate_fanout.main() == 0
    assert spy.dispatch_calls == [None]
    assert spy.wait_calls == ["ruff"]
    assert capsys.readouterr().err == ""


def test_an_unreadable_status_dir_never_raises_in_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills the iterdir-escapes mutant: an OSError there must not mask the verdict."""
    status = tmp_path / "status"
    status.mkdir()

    def unreadable(_path: Path) -> object:
        raise PermissionError("status dir unreadable")

    monkeypatch.setattr(Path, "iterdir", unreadable)
    gate_fanout._cleanup(status)


_ENGINE_ENTRY = ".venv/bin/python -m scripts.gate_fanout -- ruff ."


def _hook(hook_id: str, stages: str | None = None, entry: str = _ENGINE_ENTRY) -> str:
    """One hook block; ``stages`` is the YAML list text, None omits the key entirely."""
    block = f"      - id: {hook_id}\n        entry: {entry}\n        language: system\n"
    return block + (f"        stages: {stages}\n" if stages is not None else "")


def _config(tmp_path: Path, *hooks: str, default_stages: str | None = None) -> Path:
    path = tmp_path / ".pre-commit-config.yaml"
    head = f"default_stages: {default_stages}\n" if default_stages is not None else ""
    path.write_text(head + "repos:\n  - repo: local\n    hooks:\n" + "".join(hooks), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("stages", "runs"),
    [
        (None, True),
        ("[]", True),
        ("[pre-commit]", True),
        ("[pre-push]", False),
        ("[pre-commit, pre-push]", True),
    ],
)
def test_a_hook_reaches_pre_commit_exactly_as_pre_commit_decides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stages: str | None, runs: bool
) -> None:
    """Kills the absent-means-pre-commit-only mutant: pre-commit runs a stageless hook everywhere."""
    config = _config(tmp_path, _hook("keep", "[pre-commit]"), _hook("probe", stages))
    monkeypatch.setattr(gate_fanout, "CONFIG_PATH", config)
    assert ("probe" in gate_fanout._gate_argv()) is runs


def test_absent_and_empty_stages_select_the_same_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DISTINGUISH: the two spellings of "no restriction" cannot drift apart."""
    absent = _config(tmp_path, _hook("probe"))
    monkeypatch.setattr(gate_fanout, "CONFIG_PATH", absent)
    without_key = gate_fanout._gate_argv()
    empty = _config(tmp_path, _hook("probe", "[]"))
    monkeypatch.setattr(gate_fanout, "CONFIG_PATH", empty)
    assert without_key and gate_fanout._gate_argv() == without_key


def test_a_no_stages_hook_without_the_engine_is_still_not_a_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills the admit-everything mutant: the stage rule widens no hook into a gate."""
    config = _config(tmp_path, _hook("keep", "[pre-commit]"), _hook("foreign", None, entry="make lint"))
    monkeypatch.setattr(gate_fanout, "CONFIG_PATH", config)
    assert set(gate_fanout._gate_argv()) == {"keep"}


def test_the_live_commit_msg_gate_stays_out_of_the_fanout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit non-pre-commit stage is honoured even for the engine: commit-msg is not fanned."""
    config = _config(tmp_path, _hook("keep", "[pre-commit]"), _hook("citation", "[commit-msg]"))
    monkeypatch.setattr(gate_fanout, "CONFIG_PATH", config)
    assert "citation" not in gate_fanout._gate_argv()


@pytest.mark.parametrize(
    ("default_stages", "hook_stages", "runs"),
    [
        ("[pre-push]", None, False),
        ("[pre-commit, pre-push]", None, True),
        ("[pre-commit]", None, True),
        ("[pre-push]", "[pre-commit]", True),
        ("[pre-commit]", "[pre-push]", False),
        ("[]", None, False),
    ],
)
def test_the_top_level_default_stages_decide_a_stageless_hook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    default_stages: str,
    hook_stages: str | None,
    runs: bool,
) -> None:
    """Kills the ignore-default_stages mutant: a stageless hook inherits the top-level stages."""
    config = _config(
        tmp_path,
        _hook("keep", "[pre-commit]"),
        _hook("probe", hook_stages),
        default_stages=default_stages,
    )
    monkeypatch.setattr(gate_fanout, "CONFIG_PATH", config)
    assert ("probe" in gate_fanout._gate_argv()) is runs
