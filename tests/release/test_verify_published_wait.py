"""Wait, stall and approval rows for the published-roster verifier (#2301)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.release import verify_published as module
from tests.release._verify_door import RUNNER, door, job
from tests.release._verify_rows import (
    concluded,
    judged,
    observed,
    pending_reply,
    pending_word,
    queued_door,
    running_jobs,
    stamp,
    verdict_over_consecutive_minutes,
)


def test_a_leg_queued_with_no_runner_past_the_threshold_is_named_stalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2301's cli leg sat fifty minutes with runner_name null and empty steps."""
    execute, commands = door(
        pending_reply(status="queued"), jobs_by_run={7: [job("Publish one to PyPI"), job("Run CI suite")]}
    )
    (code, lines), pauses = observed(tmp_path, monkeypatch, execute)

    assert (code, lines) == (
        module.EXIT_STALLED,
        ("stalled: one-v2.0.0 queued with no runner for 50 minutes (Publish one to PyPI, Run CI suite)",),
    )
    assert pauses == []
    assert [command[0] for command in commands] == ["gh", "gh"]
    assert not any("--dry-run" in command for command in commands)


@pytest.mark.parametrize(
    ("age", "expected"),
    [(45, module.EXIT_PENDING), (46, module.EXIT_STALLED)],
    ids=["its-own-45th-minute", "the-46th-minute"],
)
def test_the_stall_threshold_gives_a_leg_its_45_minutes_and_no_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age: int, expected: int
) -> None:
    """The cli leg sat 50: exactly 45 is still the leg's own minute, and 46 is the stall."""
    code, lines = judged(tmp_path, monkeypatch, queued_door(stamp(age)))

    assert code == expected
    if expected == module.EXIT_STALLED:
        assert lines == (f"stalled: one-v2.0.0 queued with no runner for {age} minutes (Publish one)",)


def test_the_wait_rereads_until_a_sibling_leg_concludes_before_any_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The P0: the trigger fires while siblings run, so a pending leg is waited on, never red."""
    execute, commands = door([pending_reply(), concluded()], jobs_by_run=running_jobs())
    (code, lines), pauses = observed(tmp_path, monkeypatch, execute)

    assert (code, lines, pauses) == (
        module.EXIT_OK,
        ("ok: one==2.0.0", "ok: crawlutron==1.0.0"),
        [module.LEG_WAIT_SECONDS],
    )
    assert len([command for command in commands if command[0] == "gh"]) == 3  # two reads, one job read


def test_a_leg_that_outlives_the_whole_wait_is_a_stall_not_a_terminal_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never concluded and never got a runner: at the deadline the verdict is the stall."""
    execute, _ = door(
        pending_reply(status="queued", created_at=stamp(2)),
        jobs_by_run={7: [job("Publish one to PyPI")]},
    )
    code, lines, pauses = verdict_over_consecutive_minutes(
        tmp_path, monkeypatch, execute, reads=module.LEG_WAIT_READS + 1
    )

    assert (code, lines, len(pauses)) == (
        module.EXIT_STALLED,
        ("stalled: one-v2.0.0 queued with no runner for 46 minutes (Publish one to PyPI)",),
        44,
    )
    assert code != module.EXIT_PENDING


def test_a_runnerless_leg_at_the_deadline_is_a_stall_not_a_terminal_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A leg created as the trigger fired must reach its own stall verdict inside the wait."""
    code, lines, _pauses = verdict_over_consecutive_minutes(
        tmp_path, monkeypatch, queued_door(stamp()), reads=module.LEG_WAIT_READS + 2
    )

    assert code == module.EXIT_STALLED
    assert lines == ("stalled: one-v2.0.0 queued with no runner for 46 minutes (Publish one)",)


def test_a_leg_in_progress_with_a_runner_stays_pending_not_stalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quiet for a stall: the threshold passed but a runner is serving the leg, to the deadline."""
    execute, _ = door(pending_reply(), jobs_by_run=running_jobs())
    (code, lines), pauses = observed(tmp_path, monkeypatch, execute)

    assert code == module.EXIT_PENDING
    assert lines[0].startswith("still-pending: running: one-v2.0.0 is in_progress")
    assert "a runner is assigned to Publish one to PyPI" in lines[0]
    assert len(pauses) == module.LEG_WAIT_READS - 1


@pytest.mark.parametrize("status", ["waiting", "queued"])
def test_a_leg_blocked_on_its_environment_approval_names_the_job_a_person_must_approve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """An approval gate waits for a person, never for a runner, so it is no stall."""
    code, line = pending_word(
        pending_reply(status=status), {7: [job("Publish one to PyPI", "waiting")]}, tmp_path, monkeypatch
    )

    assert code == module.EXIT_PENDING
    assert line.startswith("still-pending: approval: one-v2.0.0 is")
    assert "awaiting environment approval for Publish one to PyPI" in line
    assert "no runner" not in line


def test_a_leg_queued_with_a_runner_assigned_is_distinguished_from_an_approval_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one shape that tells them apart: queued with a runner is serving, not awaiting a person."""
    execute, _ = door(
        pending_reply(status="queued"), jobs_by_run={7: [job("Publish one to PyPI", "queued", RUNNER)]}
    )
    code, lines = judged(tmp_path, monkeypatch, execute)

    assert code == module.EXIT_PENDING
    assert "a runner is assigned to Publish one to PyPI" in lines[0]
    assert "approval" not in lines[0]


def test_a_leg_younger_than_the_threshold_with_no_runner_is_only_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quiet for a stall: a run created minutes ago has no runner yet, and that is normal."""
    code, _lines = judged(tmp_path, monkeypatch, queued_door(stamp(5)))

    assert code == module.EXIT_PENDING
    assert code != module.EXIT_STALLED
