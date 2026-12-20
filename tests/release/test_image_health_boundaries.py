"""Derived-budget, Go-duration, heredoc and fail-code boundary rows."""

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

_E20 = "1" + "0" * 20
_E308 = "1" + "0" * 308
_MAX_GO_DURATION = "2562047h47m16.854775807s"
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
    """Kills raw-string decisions and unpreprocessed status/health translations."""
    assert image_health.parse_inspect_state(raw) == image_health.ContainerHealth(
        status, phase, streak, exit_code
    )


@pytest.mark.parametrize(
    ("healthcheck", "fragment"),
    [
        (REAL_HEALTHCHECK.replace("--retries=3", "--retries=" + "9" * 310), "between 1 and"),
        (REAL_HEALTHCHECK.replace("--retries=3", "--retries=" + "9" * 4299), "between 1 and"),
        (
            REAL_HEALTHCHECK.replace("--retries=3", f"--retries={image_health.MAX_HEALTHCHECK_RETRIES + 1}"),
            "between 1 and",
        ),
        (
            REAL_HEALTHCHECK.replace("--interval=30s", f"--interval={_E308}s").replace(
                "--timeout=10s", f"--timeout={_E308}s"
            ),
            "int64-nanosecond",
        ),
        (REAL_HEALTHCHECK.replace("--interval=30s", f"--interval={_E20}s"), "int64-nanosecond"),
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
    fragment: str,
) -> None:
    """Kills removed derived-budget validation and missing retry upper bounds."""
    use_dockerfile(monkeypatch, write_dockerfile(tmp_path, healthcheck))
    assert_budget_refusal(monkeypatch, capsys, fragment)


def test_health_timing_rejects_unrepresentable_or_nonfinite_derived_budgets() -> None:
    """Kills the model guard removal and inf-accepting mutants."""
    with pytest.raises(image_health.HealthDeclarationError, match="unrepresentable budget"):
        image_health.HealthTiming(15.0, 30.0, 10.0, 10**400)
    with pytest.raises(image_health.HealthDeclarationError, match="non-finite budget"):
        image_health.HealthTiming(15.0, 1e308, 1e308, 3)
    with pytest.raises(image_health.HealthDeclarationError, match="invalid timing fields"):
        image_health.HealthTiming(-1.0, 30.0, 10.0, 3)


@pytest.mark.parametrize(
    ("duration", "expected_seconds"),
    [
        ("1ns", 1e-9),
        ("1us", 1e-6),
        ("1µs", 1e-6),
        ("1μs", 1e-6),
        ("1ms", 1e-3),
        ("1s", 1.0),
        ("1m", 60.0),
        ("1h", 3600.0),
        ("1m30s", 90.0),
        (".5s", 0.5),
        ("30.s", 30.0),
        ("+30s", 30.0),
    ],
    ids=[
        "nanoseconds",
        "micro-ascii",
        "micro-sign",
        "micro-greek",
        "milliseconds",
        "seconds",
        "minutes",
        "hours",
        "compound",
        "leading-dot",
        "trailing-dot",
        "plus-sign",
    ],
)
def test_go_duration_grammar_accepts_units_and_forms(duration: str, expected_seconds: float) -> None:
    """Kills narrowed duration grammars dropping Go forms or any unit."""
    timing = image_health.parse_healthcheck(
        REAL_HEALTHCHECK.replace("--start-period=15s", f"--start-period={duration}")
    )
    assert timing.start_period_seconds == expected_seconds


def test_go_duration_range_bounds_are_exact() -> None:
    """Kills unguarded int64-nanosecond duration range and off-by-one bounds."""
    timing = image_health.parse_healthcheck(
        REAL_HEALTHCHECK.replace("--start-period=15s", f"--start-period={_MAX_GO_DURATION}")
    )
    assert timing.start_period_seconds == 9223372036.854776
    for overflow in (
        "2562047h47m16.854775808s",
        "2562047h47m16s854775808ns",
        "9223372037s",
    ):
        with pytest.raises(image_health.HealthDeclarationError, match="int64-nanosecond"):
            image_health.parse_healthcheck(
                REAL_HEALTHCHECK.replace("--start-period=15s", f"--start-period={overflow}")
            )


def test_heredoc_syntax_is_refused_with_named_message(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills heredoc-body parsing and missing heredoc refusal message."""
    heredoc = REAL_HEALTHCHECK + "\nRUN <<EOF\nHEALTHCHECK NONE\nEOF"
    with pytest.raises(image_health.HealthDeclarationError, match="heredoc syntax is not supported"):
        image_health.parse_healthcheck(heredoc)
    use_dockerfile(monkeypatch, write_dockerfile(tmp_path, heredoc))
    assert_budget_refusal(monkeypatch, capsys, "heredoc syntax is not supported")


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
