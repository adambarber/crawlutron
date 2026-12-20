"""Dockerfile HEALTHCHECK derivation and typed health facts."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.release import image as image_module
from scripts.release import image_health, image_smoke
from tests.release._image_health_doubles import (
    REAL_HEALTHCHECK,
    assert_bounded_curl,
    assert_budget_refusal,
    assert_exit,
    assert_healthcheck_refusal,
    completed,
    forbid_probes,
    runner,
    use_dockerfile,
    write_dockerfile,
)
from utils.image_health_model import HealthDuration, HealthTiming

_NS = 1_000_000_000
_OPTIONS = "--interval=30s --timeout=10s --start-period=15s --retries=3"
_CONTINUED_HEALTHCHECK = (
    'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \\\n    CMD ["true"]'
)
_COMMENTED_HEALTHCHECK = (
    "# declared for the runtime stage\n"
    "\n"
    'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 CMD ["true"]'
)
_CONTINUED_WITH_COMMENT = (
    "HEALTHCHECK --interval=30s \\\n"
    "# a comment inside the continuation\n"
    "\n"
    "    --timeout=10s --start-period=15s --retries=3 \\\n"
    '    CMD ["true"]'
)


def _live_timing() -> HealthTiming:
    return HealthTiming(
        start_period=HealthDuration(15 * _NS),
        interval=HealthDuration(30 * _NS),
        timeout=HealthDuration(10 * _NS),
        retries=3,
    )


def test_live_dockerfile_health_timing_is_the_declared_worst_case_plus_margin() -> None:
    """Kills m1-fixed-60s-budget: live HEALTHCHECK yields 15 + 3*(30+10) + 30 = 165s."""
    timing = image_health.load_health_timing()
    assert timing == _live_timing()
    assert timing.budget_nanoseconds == 165 * _NS
    assert timing.budget_seconds == 165.0


@pytest.mark.parametrize(
    ("healthcheck", "expected_seconds"),
    [
        (REAL_HEALTHCHECK, 165.0),
        (REAL_HEALTHCHECK.replace("--interval=30s", "--interval=60s"), 255.0),
        (REAL_HEALTHCHECK.replace("--interval=30s", "--interval=1m"), 255.0),
        (REAL_HEALTHCHECK.replace("--retries=3", "--retries=4"), 205.0),
        (REAL_HEALTHCHECK.replace("--timeout=10s", "--timeout=20s"), 195.0),
        (REAL_HEALTHCHECK.replace("--start-period=15s", "--start-period=45s"), 195.0),
        (_CONTINUED_HEALTHCHECK, 165.0),
        (_COMMENTED_HEALTHCHECK, 165.0),
        (_CONTINUED_WITH_COMMENT, 165.0),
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
        "continuation-comment-blank-inside",
        "compound-duration",
        "decimal-duration",
        "zero-start-period",
    ],
)
def test_budget_derives_every_healthcheck_value_from_the_fixture_dockerfile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    healthcheck: str,
    expected_seconds: float,
) -> None:
    """Kills m2-ignore-interval, m2-ignore-timeout, m2-ignore-start-period,
    m2-ignore-retries, m3-hardcode-timing and skipped continuation/comment rows."""
    use_dockerfile(monkeypatch, write_dockerfile(tmp_path, healthcheck))
    timing = image_health.load_health_timing()
    assert timing.budget_seconds == expected_seconds
    assert timing.budget_nanoseconds == int(expected_seconds * _NS)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", "Dockerfile declares no HEALTHCHECK instruction"),
        ("FROM scratch\n", "Dockerfile declares no HEALTHCHECK instruction"),
        ("HEALTHCHECK NONE\n", "HEALTHCHECK NONE declares no healthcheck budget"),
        ("healthcheck none\n", "HEALTHCHECK NONE declares no healthcheck budget"),
        ("HEALTHCHECK\n", "HEALTHCHECK is missing its command"),
        (f"HEALTHCHECK {_OPTIONS}\n", "HEALTHCHECK declares no CMD"),
        (f"HEALTHCHECK {_OPTIONS} CMD\n", "HEALTHCHECK declares no CMD command"),
        (
            'HEALTHCHECK --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK is missing required option(s): --interval",
        ),
        (
            'HEALTHCHECK --interval=30s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK is missing required option(s): --timeout",
        ),
        (
            'HEALTHCHECK --interval=30s --timeout=10s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK is missing required option(s): --start-period",
        ),
        (
            'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s CMD ["true"]\n',
            "HEALTHCHECK is missing required option(s): --retries",
        ),
        (
            f'HEALTHCHECK {_OPTIONS} --extra=1 CMD ["true"]\n',
            "HEALTHCHECK has unknown option: --extra",
        ),
        (
            "HEALTHCHECK --interval=30s --interval=60s --timeout=10s "
            '--start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK repeats option --interval",
        ),
        (
            "HEALTHCHECK --interval=30s --timeout=10s --start-period=15s "
            '--retries=3 --retries=4 CMD ["true"]\n',
            "HEALTHCHECK repeats option --retries",
        ),
        (
            f"HEALTHCHECK {_OPTIONS}\nHEALTHCHECK {_OPTIONS}\n",
            "Dockerfile declares more than one HEALTHCHECK instruction",
        ),
        (
            'HEALTHCHECK interval=30s --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK has an invalid option token: 'interval=30s'",
        ),
        (
            'HEALTHCHECK --interval --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK has an invalid option token: '--interval'",
        ),
        (
            'HEALTHCHECK --=30s --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK has an invalid option token: '--=30s'",
        ),
        (
            'HEALTHCHECK --interval= --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK has an invalid option token: '--interval='",
        ),
        (
            'HEALTHCHECK --interval=30x --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK --interval has an invalid duration: '30x'",
        ),
        (
            'HEALTHCHECK --interval=30sx --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK --interval has an invalid duration: '30sx'",
        ),
        (
            'HEALTHCHECK --interval=30 --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK --interval has an invalid duration: '30'",
        ),
        (
            'HEALTHCHECK --interval=.s --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK --interval has an invalid duration: '.s'",
        ),
        (
            'HEALTHCHECK --interval=30s --timeout=10s --start-period=+ --retries=3 CMD ["true"]\n',
            "HEALTHCHECK --start-period has an invalid duration: '+'",
        ),
        (
            'HEALTHCHECK --interval=-30s --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK --interval must be a positive duration",
        ),
        (
            'HEALTHCHECK --interval=30s --timeout=-10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK --timeout must be a positive duration",
        ),
        (
            'HEALTHCHECK --interval=30s --timeout=10s --start-period=-15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK --start-period must be a non-negative duration",
        ),
        (
            'HEALTHCHECK --interval=0s --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK --interval must be a positive duration",
        ),
        (
            'HEALTHCHECK --interval=30s --timeout=0s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK --timeout must be a positive duration",
        ),
        (
            'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=0 CMD ["true"]\n',
            "HEALTHCHECK --retries must be between 1 and 2147483647: '0'",
        ),
        (
            'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=-1 CMD ["true"]\n',
            "HEALTHCHECK --retries must be a positive integer: '-1'",
        ),
        (
            'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=three CMD ["true"]\n',
            "HEALTHCHECK --retries must be a positive integer: 'three'",
        ),
        (
            'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3.0 CMD ["true"]\n',
            "HEALTHCHECK --retries must be a positive integer: '3.0'",
        ),
        (
            'HEALTHCHECK --interval=30s junk --timeout=10s --start-period=15s --retries=3 CMD ["true"]\n',
            "HEALTHCHECK has an invalid option token: 'junk'",
        ),
        (
            'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 CMD ["true"] \\\n',
            "Dockerfile HEALTHCHECK ends with an incomplete continuation",
        ),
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
        "sign-only-duration",
        "negative-interval",
        "negative-timeout",
        "negative-start-period",
        "zero-interval",
        "zero-timeout",
        "zero-retries",
        "negative-retries",
        "non-numeric-retries",
        "decimal-retries",
        "stray-option-token",
        "incomplete-trailing-continuation",
    ],
)
def test_malformed_or_incomplete_healthcheck_is_refused_with_exact_message(text: str, expected: str) -> None:
    """Kills m3-fallback-parse and m12-default-missing-options on every refusal row."""
    assert_healthcheck_refusal(text, expected)


def test_wait_refuses_to_guess_budget_when_dockerfile_has_no_healthcheck(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the fallback-to-60s mutant: a missing HEALTHCHECK exits 3 before any curl runs."""
    path = write_dockerfile(tmp_path, "RUN true")
    use_dockerfile(monkeypatch, path)
    expected = (
        "Smoke failed: cannot derive health wait budget: "
        f"{path.as_posix()}: Dockerfile declares no HEALTHCHECK instruction"
    )
    assert_budget_refusal(monkeypatch, capsys, expected)


def test_wait_refuses_when_the_owning_dockerfile_is_unreadable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the mutant that lets a missing Dockerfile surface as an unhandled OSError."""
    missing = tmp_path / "missing" / "Dockerfile"
    use_dockerfile(monkeypatch, missing)
    detail = f"[Errno 2] No such file or directory: '{missing.as_posix()}'"
    assert_budget_refusal(
        monkeypatch,
        capsys,
        f"Smoke failed: cannot derive health wait budget: {missing.as_posix()}: {detail}",
    )


def test_wait_refuses_when_the_owning_dockerfile_has_undecodable_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the mutant that lets a non-UTF-8 Dockerfile raise UnicodeDecodeError."""
    path = tmp_path / "Dockerfile"
    path.write_bytes(b"\xff\xfe")
    use_dockerfile(monkeypatch, path)
    detail = "'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"
    assert_budget_refusal(
        monkeypatch,
        capsys,
        f"Smoke failed: cannot derive health wait budget: {path.as_posix()}: {detail}",
    )


def test_wait_refuses_when_the_owning_dockerfile_resolver_refuses(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills the mutant that lets dockerfile_path's SystemExit escape as exit 1."""

    def refuse() -> str:
        raise SystemExit("expected one service app owning a Dockerfile, found []")

    monkeypatch.setattr(image_module, "dockerfile_path", refuse)
    assert_budget_refusal(
        monkeypatch,
        capsys,
        "Smoke failed: cannot derive health wait budget: "
        "expected one service app owning a Dockerfile, found []",
    )


def test_budget_refusal_uses_the_fail_code_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills a hardcoded exit code in _load_timing: the fail_code seam reaches refusals."""
    path = write_dockerfile(tmp_path, "RUN true")
    use_dockerfile(monkeypatch, path)
    expected = (
        "Smoke failed: cannot derive health wait budget: "
        f"{path.as_posix()}: Dockerfile declares no HEALTHCHECK instruction"
    )
    assert_budget_refusal(monkeypatch, capsys, expected, fail_code=7)


def test_ready_refuses_budget_before_spawning_curl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills a /ready probe that curls before verifying its parsed timing."""
    path = write_dockerfile(tmp_path, "RUN true")
    use_dockerfile(monkeypatch, path)
    commands = forbid_probes(monkeypatch)
    assert_exit(
        image_smoke._check_ready,
        capsys,
        code=3,
        line=(
            "Smoke failed: cannot derive health wait budget: "
            f"{path.as_posix()}: Dockerfile declares no HEALTHCHECK instruction"
        ),
    )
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
    monkeypatch.setattr(image_module, "dockerfile_path", lambda: "apps/service/Dockerfile")
    monkeypatch.setattr(image_smoke, "_run", runner([], lambda: completed(22), None))
    assert_exit(image_smoke._check_ready, capsys, code=3, line="Smoke failed: /ready not accessible")


def test_curl_probe_argv_is_bounded_and_derives_max_time_from_parsed_timeout() -> None:
    """Kills m4-drop-max-time and m4-drop-connect-timeout; parsed timeout caps at 10s."""
    cases = [
        (_live_timing(), "10"),
        (
            HealthTiming(
                HealthDuration(15 * _NS),
                HealthDuration(30 * _NS),
                HealthDuration(20 * _NS),
                3,
            ),
            "10",
        ),
        (
            HealthTiming(
                HealthDuration(15 * _NS),
                HealthDuration(30 * _NS),
                HealthDuration(5 * _NS),
                3,
            ),
            "5",
        ),
    ]
    for timing, expected_max in cases:
        argv = image_health.curl_probe_argv("http://127.0.0.1:8765/health", timing)
        assert_bounded_curl(argv, "http://127.0.0.1:8765/health", max_time=expected_max)


def test_format_container_health_prints_exact_structured_fields() -> None:
    """Kills m7-drop-exit-code-parse and a triage line dropping status/health/streak/budget."""
    timing = _live_timing()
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
