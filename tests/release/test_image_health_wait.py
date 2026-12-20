"""Behavioral tests for the release image smoke's Docker-derived health wait triage."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts.release import image_smoke
from tests.release._image_health_doubles import (
    Answer,
    assert_bounded_curl,
    assert_immediate_refusal,
    assert_timeout_triage,
    completed,
    matching,
    raw_state,
    refused,
    sequence,
    state,
    wait_refusal,
    wait_success,
    wait_through_starting,
)

_STATE_UNKNOWN_MISSING = (
    "State.Status=unknown Health.Status=missing FailingStreak=0 State.ExitCode=unknown wait_budget=165s"
)
_STATE_RUNNING_MISSING = (
    "State.Status=running Health.Status=missing FailingStreak=0 State.ExitCode=unknown wait_budget=165s"
)
_STATE_RUNNING_UNKNOWN = (
    "State.Status=running Health.Status=unknown FailingStreak=0 State.ExitCode=unknown wait_budget=165s"
)
_STATE_RUNNING_STARTING_UNKNOWN = (
    "State.Status=running Health.Status=starting FailingStreak=0 State.ExitCode=unknown wait_budget=165s"
)


def test_healthy_first_poll_returns_zero_without_inspect_or_pause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills dropped curl bounds and the inspect-first or pause-after-success mutants."""
    timeline, pauses, commands, code = wait_success(
        monkeypatch, tmp_path, inspect=None, curl=lambda: completed(0)
    )
    assert code == 0
    assert pauses == []
    assert timeline.now == 0.0
    assert len(commands) == 1
    assert_bounded_curl(commands[0], "http://127.0.0.1:8765/health")


def test_now_and_pause_seams_delegate_to_real_time_primitives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills a no-op seam while keeping the real bodies covered without sleeping."""
    slept: list[float] = []
    monkeypatch.setattr(image_smoke.time, "sleep", slept.append)
    monkeypatch.setattr(image_smoke.time, "monotonic", lambda: 12.5)

    assert image_smoke._now() == 12.5
    image_smoke._pause(0.25)
    assert slept == [0.25]


def test_starting_container_polls_the_full_derived_budget_then_times_out(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the stale range(60) budget: 166 polls reach the exact 165s boundary."""
    err, timeline, pauses, commands = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: state("running", "starting", 0, 0),
    )
    assert_timeout_triage(
        err,
        timeline,
        pauses,
        expected_first="Smoke failed: health check timed out: container still starting",
        expected_state=(
            "State.Status=running Health.Status=starting FailingStreak=0 State.ExitCode=0 wait_budget=165s"
        ),
    )
    assert all(delay == 1.0 for delay in pauses)
    assert len(matching(commands, "curl")) == 166
    assert len(matching(commands, "docker", "inspect")) == 166
    lines = err.splitlines()
    assert lines[2] == "host probe: Connection refused"
    assert lines[3] == "logs: container logs"


def test_unhealthy_container_fails_immediately_naming_unhealthy_and_failing_streak(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the ignore-unhealthy mutant and the dropped FailingStreak/Health.Status fields."""
    err, timeline, pauses, commands = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: state("running", "unhealthy", 3, 0),
    )
    assert_immediate_refusal(
        err,
        timeline,
        pauses,
        expected_first="Smoke failed: container healthcheck reported unhealthy after 3 failed check(s)",
        expected_state=(
            "State.Status=running Health.Status=unhealthy FailingStreak=3 State.ExitCode=0 wait_budget=165s"
        ),
        commands=commands,
    )


def test_exited_container_fails_immediately_naming_exited_and_exit_code(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the ignore-exited mutant and any inspect parse that drops State.ExitCode."""
    err, timeline, pauses, commands = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: state("exited", None, 0, 137),
    )
    assert_immediate_refusal(
        err,
        timeline,
        pauses,
        expected_first="Smoke failed: container exited before health passed: exited 137",
        expected_state=(
            "State.Status=exited Health.Status=missing FailingStreak=0 State.ExitCode=137 wait_budget=165s"
        ),
        commands=commands,
    )


def test_created_container_fails_immediately_as_never_started(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the ignore-created mutant: a never-started container has its own first line."""
    err, timeline, pauses, commands = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: state("created", None, 0, 0),
    )
    assert_immediate_refusal(
        err,
        timeline,
        pauses,
        expected_first="Smoke failed: container never started before health passed: created",
        expected_state=(
            "State.Status=created Health.Status=missing FailingStreak=0 State.ExitCode=0 wait_budget=165s"
        ),
        commands=commands,
    )


def test_dead_container_fails_immediately_as_exited(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the dead-status omission: dead reports its own status and exit code."""
    err, timeline, pauses, commands = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: state("dead", None, 0, 9),
    )
    assert_immediate_refusal(
        err,
        timeline,
        pauses,
        expected_first="Smoke failed: container exited before health passed: dead 9",
        expected_state=(
            "State.Status=dead Health.Status=missing FailingStreak=0 State.ExitCode=9 wait_budget=165s"
        ),
        commands=commands,
    )


def test_healthy_after_three_starting_polls_succeeds_without_consuming_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Kills the fail-on-starting mutant: starting is slow, not broken."""
    timeline, pauses, commands, code = wait_through_starting(monkeypatch, tmp_path, refused_polls=3)
    assert code == 0
    assert timeline.now == 3.0
    assert pauses == [1.0, 1.0, 1.0]
    assert len(matching(commands, "docker", "inspect")) == 3
    assert len(matching(commands, "curl")) == 4


def test_healthy_at_the_exact_budget_boundary_passes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Kills an early deadline check that fails at t=165 before the poll could succeed."""
    timeline, pauses, commands, code = wait_through_starting(monkeypatch, tmp_path, refused_polls=165)
    assert code == 0
    assert timeline.now == 165.0
    assert len(pauses) == 165
    assert commands[-1][0] == "curl"
    assert len(matching(commands, "docker", "inspect")) == 165


def test_healthy_container_with_unreachable_host_times_out_with_its_own_triage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the healthy-means-host-reachable and healthy-treated-as-starting mutants."""
    err, timeline, pauses, _ = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: state("running", "healthy", 0, 0),
    )
    assert_timeout_triage(
        err,
        timeline,
        pauses,
        expected_first=(
            "Smoke failed: health check timed out: container reports healthy but host /health is unreachable"
        ),
        expected_state=(
            "State.Status=running Health.Status=healthy FailingStreak=0 State.ExitCode=0 wait_budget=165s"
        ),
    )
    assert "still starting" not in err


def test_no_health_status_times_out_with_its_own_triage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the no-health-status branch collapse and the missing-ExitCode default."""
    err, timeline, pauses, _ = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: raw_state('{"Status":"running"}'),
    )
    assert_timeout_triage(
        err,
        timeline,
        pauses,
        expected_first="Smoke failed: health check timed out: container reports no health status",
        expected_state=_STATE_RUNNING_MISSING,
    )


def test_unknown_health_status_times_out_with_its_own_triage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the unknown-health branch being folded into still-starting or healthy."""
    err, timeline, pauses, _ = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: raw_state('{"Status":"running","Health":{"Status":"mystery","FailingStreak":0}}'),
    )
    assert_timeout_triage(
        err,
        timeline,
        pauses,
        expected_first="Smoke failed: health check timed out: container health status is not healthy",
        expected_state=_STATE_RUNNING_UNKNOWN,
    )


def test_five_failure_stories_have_pairwise_distinct_first_lines(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills any collapse of exited, created, unhealthy, starting and healthy-unreachable lines."""
    scenarios: list[tuple[Answer, str]] = [
        (
            lambda: state("exited", None, 0, 137),
            "Smoke failed: container exited before health passed: exited 137",
        ),
        (
            lambda: state("created", None, 0, 0),
            "Smoke failed: container never started before health passed: created",
        ),
        (
            lambda: state("running", "unhealthy", 3, 0),
            "Smoke failed: container healthcheck reported unhealthy after 3 failed check(s)",
        ),
        (
            lambda: state("running", "starting", 0, 0),
            "Smoke failed: health check timed out: container still starting",
        ),
        (
            lambda: state("running", "healthy", 0, 0),
            "Smoke failed: health check timed out: container reports healthy but host /health is unreachable",
        ),
    ]
    first_lines: list[str] = []
    for inspect, expected in scenarios:
        err, _, _, _ = wait_refusal(monkeypatch, tmp_path, capsys, inspect=inspect)
        first_line = err.splitlines()[0]
        assert first_line == expected
        first_lines.append(first_line)
    assert len(set(first_lines)) == 5


@pytest.mark.parametrize(
    ("inspection", "expected"),
    [
        (completed(1, stderr="No such object"), "docker inspect failed: No such object"),
        (completed(0, stdout="not-json"), "docker inspect returned malformed state: 'not-json'"),
        (completed(0, stdout="[]"), "docker inspect returned malformed state: '[]'"),
        (completed(0, stdout="null"), "docker inspect returned malformed state: 'null'"),
    ],
    ids=["inspect-refused", "invalid-json", "json-list", "json-null"],
)
def test_unreadable_inspect_state_refuses_cleanly_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    inspection: subprocess.CompletedProcess[str],
    expected: str,
) -> None:
    """Kills the raw json.loads/dict-access mutant that crashes on hostile inspect output."""
    err, timeline, pauses, commands = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=sequence([inspection]),
    )
    assert timeline.now == 0.0
    assert pauses == []
    assert err.splitlines()[0] == f"Smoke failed: {expected}"
    assert "Traceback" not in err
    assert len(matching(commands, "curl")) == 1
    assert len(matching(commands, "docker", "inspect")) == 1
    assert len(matching(commands, "docker", "logs")) == 0


@pytest.mark.parametrize(
    ("raw", "expected_first", "expected_state"),
    [
        (
            "{}",
            "Smoke failed: health check timed out: container reports no health status",
            _STATE_UNKNOWN_MISSING,
        ),
        (
            '{"Status":"running"}',
            "Smoke failed: health check timed out: container reports no health status",
            _STATE_RUNNING_MISSING,
        ),
        (
            '{"Status":"running","Health":null}',
            "Smoke failed: health check timed out: container reports no health status",
            _STATE_RUNNING_MISSING,
        ),
        (
            '{"Status":"running","Health":"oops"}',
            "Smoke failed: health check timed out: container health status is not healthy",
            _STATE_RUNNING_UNKNOWN,
        ),
        (
            '{"Status":"running","Health":{"Status":123,"FailingStreak":"x"}}',
            "Smoke failed: health check timed out: container health status is not healthy",
            _STATE_RUNNING_UNKNOWN,
        ),
        (
            '{"Status":"running","Health":{"Status":"starting","FailingStreak":"x"},"ExitCode":"zero"}',
            "Smoke failed: health check timed out: container still starting",
            _STATE_RUNNING_STARTING_UNKNOWN,
        ),
        (
            '{"Status":"running","Health":{"Status":"mystery","FailingStreak":0}}',
            "Smoke failed: health check timed out: container health status is not healthy",
            _STATE_RUNNING_UNKNOWN,
        ),
        (
            '{"Status":"running","Health":{"Status":"starting","FailingStreak":2},"ExitCode":42}',
            "Smoke failed: health check timed out: container still starting",
            "State.Status=running Health.Status=starting FailingStreak=2 State.ExitCode=42 wait_budget=165s",
        ),
        (
            '{"Status":123,"ExitCode":true}',
            "Smoke failed: health check timed out: container reports no health status",
            _STATE_UNKNOWN_MISSING,
        ),
        (
            '{"Status":"running","Health":{},"ExitCode":false}',
            "Smoke failed: health check timed out: container reports no health status",
            _STATE_RUNNING_MISSING,
        ),
        (
            '{"Status":"running","Health":{"Status":"healthy"},"ExitCode":999}',
            "Smoke failed: health check timed out: container reports healthy but host /health is unreachable",
            "State.Status=running Health.Status=healthy FailingStreak=0 State.ExitCode=999 wait_budget=165s",
        ),
    ],
    ids=[
        "empty-object",
        "missing-health",
        "null-health",
        "string-health",
        "wrong-health-types",
        "wrong-streak-and-exit-types",
        "unknown-health-status",
        "valid-starting-with-values",
        "wrong-status-and-bool-exit",
        "empty-health-dict",
        "healthy-missing-streak",
    ],
)
def test_missing_or_hostile_health_fields_time_out_cleanly_without_crashing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    raw: str,
    expected_first: str,
    expected_state: str,
) -> None:
    """Kills the .State.Health.Status template mutant that crashes on missing/hostile fields."""
    err, timeline, pauses, _ = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=sequence([raw_state(raw)]),
    )
    assert_timeout_triage(
        err,
        timeline,
        pauses,
        expected_first=expected_first,
        expected_state=expected_state,
    )
    assert "Traceback" not in err


def test_fail_code_seam_reaches_immediate_and_inspect_refusals(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills a hardcoded exit 3 on wait refusals and never consumes 5 or 6."""
    err, _, _, _ = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: state("exited", None, 0, 137),
        fail_code=7,
    )
    assert err.splitlines()[0] == "Smoke failed: container exited before health passed: exited 137"
    err, _, _, _ = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: completed(1, stderr="No such object"),
        fail_code=7,
    )
    assert err.splitlines()[0] == "Smoke failed: docker inspect failed: No such object"


def test_curl_failure_uses_the_refused_stderr_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills a timeout detail that drops the host probe stderr."""
    err, _, _, _ = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: state("running", "starting", 0, 0),
        curl=refused,
    )
    assert "host probe: Connection refused" in err
