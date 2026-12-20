"""Inspect-boundary, fail-code seam and hostile derived-budget rows."""

from __future__ import annotations

from pathlib import Path

import pytest

import scripts.release.image as image_module
import scripts.release.image_health as image_health
import scripts.release.image_smoke as image_smoke
from tests.release._image_health_doubles import (
    EXITED_137_LINE,
    REAL_HEALTHCHECK,
    Answer,
    assert_budget_refusal,
    assert_exit,
    completed,
    forbid_probes,
    raw_state,
    runner,
    sequence,
    smoke_runner,
    state,
    use_dockerfile,
    wait_refusal,
    write_dockerfile,
)
from utils.image_health_model import InspectStateRefusal, preview_raw, preview_repr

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
    """Kills m14-status-no-normalization, m14-health-no-normalization,
    m7-drop-state-parse and m7-drop-streak-parse."""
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


def test_fail_code_seam_covers_immediate_inspect_timeout_and_malformed_refusals(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills m16-timeout-fail-code-hardcoded, m16-refused-inspect-fail-code-hardcoded,
    m16-malformed-inspect-fail-code-hardcoded; never 5/6."""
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


def test_ready_budget_refusal_uses_the_fail_code_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills m-ready-budget-fail-code-hardcoded: _check_ready forwards fail_code=7."""
    path = write_dockerfile(tmp_path, "RUN true")
    use_dockerfile(monkeypatch, path)
    commands = forbid_probes(monkeypatch)
    assert_exit(
        lambda: image_smoke._check_ready(fail_code=7),
        capsys,
        code=7,
        line=(
            "Smoke failed: cannot derive health wait budget: "
            f"{path.as_posix()}: Dockerfile declares no HEALTHCHECK instruction"
        ),
    )
    assert commands == []


def test_ready_probe_failure_uses_the_fail_code_seam(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills m-ready-fail-code-hardcoded: a /ready refusal exits the caller's fail_code."""
    monkeypatch.setattr(image_module, "dockerfile_path", lambda: "apps/service/Dockerfile")
    commands: list[list[str]] = []
    monkeypatch.setattr(image_smoke, "_run", runner(commands, lambda: completed(22), None))
    assert_exit(
        lambda: image_smoke._check_ready(fail_code=7),
        capsys,
        code=7,
        line="Smoke failed: /ready not accessible",
    )
    assert len(commands) == 1


def test_smoke_image_threads_fail_code_to_the_health_budget_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills m-smoke-wait-fail-code-hardcoded: _smoke_image passes fail_code to the health wait."""
    path = write_dockerfile(tmp_path, "RUN true")
    use_dockerfile(monkeypatch, path)
    commands: list[list[str]] = []
    monkeypatch.setattr(image_smoke, "_run", smoke_runner(commands))
    assert_exit(
        lambda: image_smoke._smoke_image("smoke", "img", "1.0", fail_code=7),
        capsys,
        code=7,
        line=(
            "Smoke failed: cannot derive health wait budget: "
            f"{path.as_posix()}: Dockerfile declares no HEALTHCHECK instruction"
        ),
    )
    assert [command[:2] for command in commands] == [["docker", "rm"], ["docker", "run"]]


def test_smoke_image_threads_fail_code_to_the_ready_probe_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills m-smoke-ready-fail-code-hardcoded: _smoke_image passes fail_code to _check_ready."""
    use_dockerfile(monkeypatch, write_dockerfile(tmp_path))
    recorded: list[list[str]] = []
    monkeypatch.setattr(image_smoke, "_run", smoke_runner(recorded, ready=completed(22)))
    assert_exit(
        lambda: image_smoke._smoke_image("smoke", "img", "1.0", fail_code=7),
        capsys,
        code=7,
        line="Smoke failed: /ready not accessible",
    )
    assert len(recorded) == 4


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
    """Kills m5-unhealthy-ignored, m5-starting-treated-failure, m6-ignore-exited and m6-ignore-created."""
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


def test_preview_helpers_cap_exact_32_33_boundary_with_literal_messages() -> None:
    """Kills preview-limit-off-by-one, prefix and marker mutants on both helpers."""
    short = "a" * 32
    long = "a" * 33
    assert preview_repr(short) == "'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'"
    assert preview_raw(short) == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert preview_repr(long) == "'aaaaaaaaaaaaaaaa...<33 chars>'"
    assert preview_raw(long) == "aaaaaaaaaaaaaaaa...<33 chars>"


def test_parse_inspect_state_caps_oversized_malformed_and_non_dict_payloads() -> None:
    """Kills inspect-repr-unbounded on both the JSON-decode and non-dict arms."""
    malformed = "x" * 1_000_000
    with pytest.raises(InspectStateRefusal) as malformed_refusal:
        image_health.parse_inspect_state(malformed)
    assert str(malformed_refusal.value) == "'xxxxxxxxxxxxxxxx...<1000000 chars>'"
    non_dict = '"' + "x" * 1_000_000 + '"'
    with pytest.raises(InspectStateRefusal) as non_dict_refusal:
        image_health.parse_inspect_state(non_dict)
    assert str(non_dict_refusal.value) == "'\"xxxxxxxxxxxxxxx...<1000002 chars>'"


def test_parse_healthcheck_caps_oversized_option_token_and_unknown_option_name() -> None:
    """Kills option-token and unknown-option preview mutants with exact messages."""
    bad_token = "z" * 100
    expected_token = "HEALTHCHECK has an invalid option token: 'zzzzzzzzzzzzzzzz...<100 chars>'"
    with pytest.raises(image_health.HealthDeclarationError) as refusal:
        image_health.parse_healthcheck(REAL_HEALTHCHECK.replace("--interval=30s", bad_token))
    assert str(refusal.value) == expected_token
    empty_value = "--" + "b" * 100 + "="
    expected_empty = "HEALTHCHECK has an invalid option token: '--bbbbbbbbbbbbbb...<103 chars>'"
    with pytest.raises(image_health.HealthDeclarationError) as empty_refusal:
        image_health.parse_healthcheck(REAL_HEALTHCHECK.replace("--interval=30s", empty_value))
    assert str(empty_refusal.value) == expected_empty
    unknown = "--" + "q" * 100 + "=1"
    with pytest.raises(image_health.HealthDeclarationError) as unknown_refusal:
        image_health.parse_healthcheck(REAL_HEALTHCHECK.replace("--interval=30s", unknown))
    assert str(unknown_refusal.value) == ("HEALTHCHECK has unknown option: --qqqqqqqqqqqqqqqq...<100 chars>")


def test_inspect_refused_long_stderr_is_capped_in_the_failure_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills inspect-stderr: a hostile long docker inspect stderr is preview_raw capped."""
    err, _, _, _ = wait_refusal(
        monkeypatch,
        tmp_path,
        capsys,
        inspect=lambda: completed(1, stderr="E" * 100),
    )
    assert err.splitlines()[0] == ("Smoke failed: docker inspect failed: EEEEEEEEEEEEEEEE...<100 chars>")
