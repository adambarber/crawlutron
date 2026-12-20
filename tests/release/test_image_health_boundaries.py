"""Inspect-boundary, fail-code seam and hostile derived-budget rows."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.release import image_health
from tests.release._image_health_doubles import (
    EXITED_137_LINE,
    REAL_HEALTHCHECK,
    Answer,
    assert_budget_refusal,
    completed,
    raw_state,
    sequence,
    state,
    use_dockerfile,
    wait_refusal,
    write_dockerfile,
)

_INSPECT_STATE_CASES = (
    (
        '{"Status":"created","ExitCode":0}',
        image_health.DockerStatus.CREATED,
        image_health.HealthPhase.MISSING,
        0,
        0,
    ),
    (
        '{"Status":"running","ExitCode":0}',
        image_health.DockerStatus.RUNNING,
        image_health.HealthPhase.MISSING,
        0,
        0,
    ),
    (
        '{"Status":"exited","ExitCode":137}',
        image_health.DockerStatus.EXITED,
        image_health.HealthPhase.MISSING,
        0,
        137,
    ),
    (
        '{"Status":"dead","ExitCode":9}',
        image_health.DockerStatus.DEAD,
        image_health.HealthPhase.MISSING,
        0,
        9,
    ),
    (
        '{"Status":"running","Health":{"Status":"starting","FailingStreak":1},"ExitCode":0}',
        image_health.DockerStatus.RUNNING,
        image_health.HealthPhase.STARTING,
        1,
        0,
    ),
    (
        '{"Status":"running","Health":{"Status":"healthy","FailingStreak":0}}',
        image_health.DockerStatus.RUNNING,
        image_health.HealthPhase.HEALTHY,
        0,
        None,
    ),
    (
        '{"Status":"paused","Health":{"Status":"unhealthy","FailingStreak":3}}',
        image_health.DockerStatus.UNKNOWN,
        image_health.HealthPhase.UNHEALTHY,
        3,
        None,
    ),
    (
        '{"Status":"  ExItEd  ","ExitCode":137}',
        image_health.DockerStatus.EXITED,
        image_health.HealthPhase.MISSING,
        0,
        137,
    ),
    (
        '{"Status":"  RUNNING ","Health":{"Status":"  HeAlThY ","FailingStreak":0},"ExitCode":0}',
        image_health.DockerStatus.RUNNING,
        image_health.HealthPhase.HEALTHY,
        0,
        0,
    ),
    (
        '{"Status":"running","Health":{"Status":"  UnHeAlThY ","FailingStreak":3},"ExitCode":0}',
        image_health.DockerStatus.RUNNING,
        image_health.HealthPhase.UNHEALTHY,
        3,
        0,
    ),
)


@pytest.mark.parametrize(
    ("raw", "status", "phase", "streak", "exit_code"),
    _INSPECT_STATE_CASES,
)
def test_parse_inspect_state_translates_external_names_into_typed_values(
    raw: str,
    status: image_health.DockerStatus,
    phase: image_health.HealthPhase,
    streak: int,
    exit_code: int | None,
) -> None:
    """Kills m14-status-no-normalization and m14-health-no-normalization."""
    assert image_health.parse_inspect_state(raw) == image_health.ContainerHealth(
        status, phase, streak, exit_code
    )


@pytest.mark.parametrize(
    ("healthcheck", "expected"),
    [
        (
            REAL_HEALTHCHECK.replace("--retries=3", "--retries=" + "9" * 310),
            "Smoke failed: cannot derive health wait budget: "
            "{path}: HEALTHCHECK --retries must be between 1 and 2147483647: "
            "'9999999999999999...<310 chars>'",
        ),
        (
            REAL_HEALTHCHECK.replace("--retries=3", "--retries=" + "9" * 4299),
            "Smoke failed: cannot derive health wait budget: "
            "{path}: HEALTHCHECK --retries must be between 1 and 2147483647: "
            "'9999999999999999...<4299 chars>'",
        ),
        (
            REAL_HEALTHCHECK.replace("--retries=3", "--retries=2147483648"),
            "Smoke failed: cannot derive health wait budget: "
            "{path}: HEALTHCHECK --retries must be between 1 and 2147483647: '2147483648'",
        ),
        (
            REAL_HEALTHCHECK.replace("--interval=30s", "--interval=" + "1" + "0" * 308 + "s").replace(
                "--timeout=10s", "--timeout=" + "1" + "0" * 308 + "s"
            ),
            "Smoke failed: cannot derive health wait budget: "
            "{path}: HEALTHCHECK --interval is outside the int64-nanosecond range: "
            "'1000000000000000...<310 chars>'",
        ),
        (
            REAL_HEALTHCHECK.replace("--interval=30s", "--interval=" + "1" + "0" * 20 + "s"),
            "Smoke failed: cannot derive health wait budget: "
            "{path}: HEALTHCHECK --interval is outside the int64-nanosecond range: "
            "'100000000000000000000s'",
        ),
    ],
    ids=[
        "retries-310-digits",
        "retries-4299-digits",
        "retries-over-int32-bound",
        "interval-timeout-1e308s",
        "interval-1e20s",
    ],
)
def test_wait_refuses_hostile_derived_budgets_with_exit3_and_no_probes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    healthcheck: str,
    expected: str,
) -> None:
    """Kills m13-no-retry-upper-bound and m15-go-duration-no-range-guard."""
    path = write_dockerfile(tmp_path, healthcheck)
    use_dockerfile(monkeypatch, path)
    assert_budget_refusal(monkeypatch, capsys, expected.format(path=path.as_posix()))


def test_heredoc_syntax_is_refused_with_named_message(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills m13-heredoc-parsed: heredoc body is refused before parsing its fake HEALTHCHECK."""
    heredoc = REAL_HEALTHCHECK + "\nRUN <<EOF\nHEALTHCHECK NONE\nEOF"
    with pytest.raises(image_health.HealthDeclarationError) as refusal:
        image_health.parse_healthcheck(heredoc)
    assert str(refusal.value) == ("Dockerfile heredoc syntax is not supported for HEALTHCHECK derivation")
    path = write_dockerfile(tmp_path, heredoc)
    use_dockerfile(monkeypatch, path)
    expected = (
        "Smoke failed: cannot derive health wait budget: "
        f"{path.as_posix()}: Dockerfile heredoc syntax is not supported for HEALTHCHECK derivation"
    )
    assert_budget_refusal(monkeypatch, capsys, expected)


def test_fail_code_seam_covers_immediate_inspect_timeout_and_malformed_refusals(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills hardcoded exit 3 on timeout and malformed-inspect paths; never 5/6."""
    cases: list[tuple[Answer, str]] = [
        (
            lambda: state("exited", None, 0, 137),
            EXITED_137_LINE,
        ),
        (
            lambda: completed(1, stderr="No such object"),
            "Smoke failed: docker inspect failed: No such object",
        ),
        (
            sequence([raw_state("not-json")]),
            "Smoke failed: docker inspect returned malformed state: 'not-json'",
        ),
        (
            lambda: state("running", "starting", 0, 0),
            "Smoke failed: health check timed out: container still starting",
        ),
    ]
    for inspect, expected in cases:
        err, _, _, _ = wait_refusal(
            monkeypatch,
            tmp_path,
            capsys,
            inspect=inspect,
            fail_code=7,
        )
        assert err.splitlines()[0] == expected


def test_timeout_refusal_covers_every_health_phase() -> None:
    """Kills any missing phase-to-reason arm in the timeout decision table."""
    expected = {
        image_health.HealthPhase.STARTING: image_health.HealthRefusalReason.TIMEOUT_STARTING,
        image_health.HealthPhase.HEALTHY: image_health.HealthRefusalReason.TIMEOUT_HEALTHY_UNREACHABLE,
        image_health.HealthPhase.UNHEALTHY: image_health.HealthRefusalReason.UNHEALTHY,
        image_health.HealthPhase.MISSING: image_health.HealthRefusalReason.TIMEOUT_NO_HEALTH,
        image_health.HealthPhase.UNKNOWN: image_health.HealthRefusalReason.TIMEOUT_UNKNOWN_HEALTH,
    }
    assert set(expected) == set(image_health.HealthPhase)
    for phase, reason in expected.items():
        assert image_health.timeout_refusal(phase) is reason


def test_immediate_refusal_classifies_every_terminal_docker_state() -> None:
    """Kills m5-unhealthy-ignored and ignored created/exited/dead statuses."""
    cases = [
        (
            image_health.DockerStatus.CREATED,
            image_health.HealthPhase.MISSING,
            image_health.HealthRefusalReason.NEVER_STARTED,
        ),
        (
            image_health.DockerStatus.EXITED,
            image_health.HealthPhase.MISSING,
            image_health.HealthRefusalReason.EXITED,
        ),
        (
            image_health.DockerStatus.DEAD,
            image_health.HealthPhase.MISSING,
            image_health.HealthRefusalReason.EXITED,
        ),
        (
            image_health.DockerStatus.RUNNING,
            image_health.HealthPhase.UNHEALTHY,
            image_health.HealthRefusalReason.UNHEALTHY,
        ),
        (image_health.DockerStatus.RUNNING, image_health.HealthPhase.STARTING, None),
        (image_health.DockerStatus.UNKNOWN, image_health.HealthPhase.UNKNOWN, None),
    ]
    for status, phase, expected in cases:
        health = image_health.ContainerHealth(status, phase, 0, 0)
        assert image_health.immediate_refusal(health) is expected


def test_refusal_message_table_prints_exact_text_for_every_reason() -> None:
    """Kills a missing or stale message table entry for any refusal reason."""
    health = image_health.ContainerHealth(
        status=image_health.DockerStatus.EXITED,
        phase=image_health.HealthPhase.MISSING,
        failing_streak=3,
        exit_code=137,
    )
    expected = {
        image_health.HealthRefusalReason.NEVER_STARTED: (
            "container never started before health passed: created"
        ),
        image_health.HealthRefusalReason.EXITED: "container exited before health passed: exited 137",
        image_health.HealthRefusalReason.UNHEALTHY: (
            "container healthcheck reported unhealthy after 3 failed check(s)"
        ),
        image_health.HealthRefusalReason.TIMEOUT_STARTING: "health check timed out: container still starting",
        image_health.HealthRefusalReason.TIMEOUT_NO_HEALTH: (
            "health check timed out: container reports no health status"
        ),
        image_health.HealthRefusalReason.TIMEOUT_HEALTHY_UNREACHABLE: (
            "health check timed out: container reports healthy but host /health is unreachable"
        ),
        image_health.HealthRefusalReason.TIMEOUT_UNKNOWN_HEALTH: (
            "health check timed out: container health status is not healthy"
        ),
        image_health.HealthRefusalReason.INSPECT_REFUSED: "docker inspect failed: boom",
        image_health.HealthRefusalReason.INSPECT_MALFORMED: "docker inspect returned malformed state: boom",
        image_health.HealthRefusalReason.BUDGET_REFUSAL: "cannot derive health wait budget: boom",
    }
    assert set(expected) == set(image_health.HealthRefusalReason)
    for reason, message in expected.items():
        assert image_health.refusal_message(reason, health=health, detail="boom") == message
