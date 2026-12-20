"""Dockerfile HEALTHCHECK derivation, typed health facts and release smoke contracts."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.release import image as image_module
from scripts.release import image_health, image_smoke
from tests.release._image_health_doubles import (
    REAL_HEALTHCHECK,
    assert_bounded_curl,
    completed,
    forbid_probes,
    refuse_without_probes,
    runner,
    use_dockerfile,
    write_dockerfile,
)

_OPTIONS = "--interval=30s --timeout=10s --start-period=15s --retries=3"
_CONTINUED_HEALTHCHECK = (
    'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \\\n    CMD ["true"]'
)
_COMMENTED_HEALTHCHECK = (
    "# declared for the runtime stage\n"
    "\n"
    'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 CMD ["true"]'
)


def _assert_budget_refusal(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *fragments: str,
    fail_code: int = 3,
) -> None:
    """Assert a clean budget refusal before any probe and no spawned command."""
    code, err, commands = refuse_without_probes(monkeypatch, capsys, fail_code=fail_code)
    assert code == fail_code
    assert "Smoke failed: cannot derive health wait budget" in err
    for fragment in fragments:
        assert fragment in err
    assert commands == []


def test_live_dockerfile_health_timing_is_the_declared_worst_case_plus_margin() -> None:
    """Kills a fixed 60s budget: the live HEALTHCHECK yields 15 + 3*(30+10) + 30 = 165."""
    timing = image_health.load_health_timing()
    assert timing == image_health.HealthTiming(
        start_period_seconds=15.0,
        interval_seconds=30.0,
        timeout_seconds=10.0,
        retries=3,
    )
    assert timing.budget_seconds == 165.0


@pytest.mark.parametrize(
    ("healthcheck", "expected"),
    [
        (REAL_HEALTHCHECK, 165.0),
        (REAL_HEALTHCHECK.replace("--interval=30s", "--interval=60s"), 255.0),
        (REAL_HEALTHCHECK.replace("--interval=30s", "--interval=1m"), 255.0),
        (REAL_HEALTHCHECK.replace("--retries=3", "--retries=4"), 205.0),
        (REAL_HEALTHCHECK.replace("--timeout=10s", "--timeout=20s"), 195.0),
        (REAL_HEALTHCHECK.replace("--start-period=15s", "--start-period=45s"), 195.0),
        (_CONTINUED_HEALTHCHECK, 165.0),
        (_COMMENTED_HEALTHCHECK, 165.0),
        (REAL_HEALTHCHECK.replace("--interval=30s", "--interval=1m30s"), 345.0),
        (REAL_HEALTHCHECK.replace("--interval=30s", "--interval=30.5s"), 166.5),
        (REAL_HEALTHCHECK.replace("--start-period=15s", "--start-period=0s"), 150.0),
    ],
    ids=[
        "live-values",
        "interval-60s",
        "interval-1m",
        "retries-4",
        "timeout-20s",
        "start-45s",
        "continued-production-shape",
        "comments-and-blanks",
        "compound-duration",
        "decimal-duration",
        "zero-start-period",
    ],
)
def test_budget_derives_every_healthcheck_value_from_the_fixture_dockerfile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    healthcheck: str,
    expected: float,
) -> None:
    """Kills ignored fields, hardcoded 60s, skipped continuation/one-unit duration, zero start refusal."""
    use_dockerfile(monkeypatch, write_dockerfile(tmp_path, healthcheck))
    assert image_health.load_health_timing().budget_seconds == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "FROM scratch\n",
        "HEALTHCHECK NONE\n",
        "healthcheck none\n",
        "HEALTHCHECK\n",
        f"HEALTHCHECK {_OPTIONS}\n",
        f"HEALTHCHECK {_OPTIONS} CMD\n",
        'HEALTHCHECK --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --timeout=10s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s CMD ["true"]\n',
        f'HEALTHCHECK {_OPTIONS} --extra=1 CMD ["true"]\n',
        "HEALTHCHECK --interval=30s --interval=60s --timeout=10s "
        '--start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 --retries=4 CMD ["true"]\n',
        f"HEALTHCHECK {_OPTIONS}\nHEALTHCHECK {_OPTIONS}\n",
        'HEALTHCHECK interval=30s --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --=30s --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval= --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30x --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30sx --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30 --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30.s --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        "HEALTHCHECK --interval="
        + "1"
        + "0" * 400
        + 's --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=-30s --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --timeout=-10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --timeout=10s --start-period=-15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=0s --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --timeout=0s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=0 CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=-1 CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=three CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3.0 CMD ["true"]\n',
        "HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries="
        + "9" * 5000
        + ' CMD ["true"]\n',
        'HEALTHCHECK --interval=30s junk --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
        'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 CMD ["true"] \\\n',
    ],
    ids=[
        "empty",
        "no-healthcheck",
        "none",
        "none-lowercase",
        "naked-healthcheck",
        "no-cmd",
        "cmd-without-command",
        "missing-interval",
        "missing-timeout",
        "missing-start-period",
        "missing-retries",
        "unknown-option",
        "duplicate-interval",
        "duplicate-retries",
        "multiple-healthchecks",
        "option-missing-dashes",
        "option-missing-equals",
        "option-empty-name",
        "option-empty-value",
        "bad-unit",
        "trailing-residue",
        "bare-number-duration",
        "fraction-without-digits",
        "non-finite-duration",
        "negative-interval",
        "negative-timeout",
        "negative-start-period",
        "zero-interval",
        "zero-timeout",
        "zero-retries",
        "negative-retries",
        "non-numeric-retries",
        "decimal-retries",
        "oversized-retries",
        "stray-option-token",
        "incomplete-trailing-continuation",
    ],
)
def test_malformed_or_incomplete_healthcheck_is_refused(text: str) -> None:
    """Kills the fallback mutant that quietly uses a default when HEALTHCHECK is malformed."""
    with pytest.raises(image_health.HealthDeclarationError):
        image_health.parse_healthcheck(text)


def test_wait_refuses_to_guess_budget_when_dockerfile_has_no_healthcheck(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the fallback-to-60s mutant: a missing HEALTHCHECK exits 3 before any curl runs."""
    path = write_dockerfile(tmp_path, "RUN true")
    use_dockerfile(monkeypatch, path)
    _assert_budget_refusal(monkeypatch, capsys, path.as_posix(), "no HEALTHCHECK")


def test_wait_refuses_when_the_owning_dockerfile_is_unreadable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the mutant that lets a missing Dockerfile surface as an unhandled OSError."""
    missing = tmp_path / "missing" / "Dockerfile"
    use_dockerfile(monkeypatch, missing)
    _assert_budget_refusal(monkeypatch, capsys, missing.as_posix())


def test_wait_refuses_when_the_owning_dockerfile_has_undecodable_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the mutant that lets a non-UTF-8 Dockerfile raise UnicodeDecodeError."""
    path = tmp_path / "Dockerfile"
    path.write_bytes(b"\xff\xfe")
    use_dockerfile(monkeypatch, path)
    _assert_budget_refusal(monkeypatch, capsys, path.as_posix())


def test_wait_refuses_when_the_owning_dockerfile_resolver_refuses(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the mutant that lets _dockerfile_path's SystemExit escape as exit 1."""

    def refuse() -> str:
        raise SystemExit("expected one service app owning a Dockerfile, found []")

    monkeypatch.setattr(image_module, "_dockerfile_path", refuse)
    _assert_budget_refusal(monkeypatch, capsys, "expected one service app owning a Dockerfile")


def test_budget_refusal_uses_the_fail_code_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills a hardcoded exit code in _load_timing: the fail_code seam reaches refusals."""
    use_dockerfile(monkeypatch, write_dockerfile(tmp_path, "RUN true"))
    _assert_budget_refusal(monkeypatch, capsys, "cannot derive health wait budget", fail_code=7)


def test_ready_refuses_budget_before_spawning_curl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills a /ready probe that curls before verifying its parsed timing."""
    path = write_dockerfile(tmp_path, "RUN true")
    use_dockerfile(monkeypatch, path)
    commands = forbid_probes(monkeypatch)
    with pytest.raises(SystemExit) as refusal:
        image_smoke._check_ready()
    assert refusal.value.code == 3
    err = capsys.readouterr().err
    assert "Smoke failed: cannot derive health wait budget" in err
    assert path.as_posix() in err
    assert commands == []


def test_ready_probe_curl_is_bounded_by_the_same_single_argv_door(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills the sibling mutant that leaves /ready's curl without its per-probe bounds."""
    use_dockerfile(monkeypatch, write_dockerfile(tmp_path))
    commands: list[list[str]] = []
    monkeypatch.setattr(image_smoke, "_run", runner(commands, lambda: completed(0), None))
    image_smoke._check_ready()
    assert len(commands) == 1
    assert_bounded_curl(commands[0], "http://127.0.0.1:8765/ready")


def test_ready_probe_failure_keeps_exit_three(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills a /ready refusal that loses its exit 3 and message."""
    monkeypatch.setattr(image_module, "_dockerfile_path", lambda: "apps/service/Dockerfile")
    monkeypatch.setattr(image_smoke, "_run", runner([], lambda: completed(22), None))
    with pytest.raises(SystemExit) as refusal:
        image_smoke._check_ready()
    assert refusal.value.code == 3
    assert "Smoke failed: /ready not accessible" in capsys.readouterr().err


def test_curl_probe_argv_is_bounded_and_derives_max_time_from_parsed_timeout() -> None:
    """Kills dropped curl bounds and an unbound max-time: parsed timeout caps at 10s."""
    cases = [
        (image_health.HealthTiming(15.0, 30.0, 10.0, 3), "10"),
        (image_health.HealthTiming(15.0, 30.0, 20.0, 3), "10"),
        (image_health.HealthTiming(15.0, 30.0, 5.0, 3), "5"),
    ]
    for timing, expected_max in cases:
        argv = image_health._curl_probe_argv("http://127.0.0.1:8765/health", timing)
        assert_bounded_curl(argv, "http://127.0.0.1:8765/health", max_time=expected_max)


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
    """Kills ignored created/exited/dead statuses and ignored unhealthy phases."""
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


def test_parse_inspect_state_translates_external_names_into_typed_values() -> None:
    """Kills raw-string status decisions and wrong boundary translations."""
    cases = [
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
    ]
    for raw, status, phase, streak, exit_code in cases:
        health = image_health.parse_inspect_state(raw)
        assert health.status is status
        assert health.phase is phase
        assert health.failing_streak == streak
        assert health.exit_code == exit_code


def test_format_container_health_prints_exact_structured_fields() -> None:
    """Kills a triage line that drops status, health, streak, exit code or budget."""
    timing = image_health.HealthTiming(15.0, 30.0, 10.0, 3)
    exited = image_health.ContainerHealth(
        image_health.DockerStatus.EXITED, image_health.HealthPhase.MISSING, 3, 137
    )
    assert image_health.format_container_health(exited, timing) == (
        "State.Status=exited Health.Status=missing FailingStreak=3 State.ExitCode=137 wait_budget=165s"
    )
    unknown_exit = image_health.ContainerHealth(
        image_health.DockerStatus.RUNNING, image_health.HealthPhase.HEALTHY, 0, None
    )
    assert image_health.format_container_health(unknown_exit, timing) == (
        "State.Status=running Health.Status=healthy FailingStreak=0 State.ExitCode=unknown wait_budget=165s"
    )
