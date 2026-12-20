"""Shared doubles for the release image health-wait tests."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.release import image as image_module
from scripts.release import image_health, image_smoke
from tests._clocks import Timeline
from utils.image_health_model import (
    HealthOption,
    HealthTimingRefusal,
    HealthTimingRefusalReason,
)

REAL_HEALTHCHECK = 'HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 CMD ["true"]'
EXITED_137_LINE = "Smoke failed: container exited before health passed: exited 137"
Answer = Callable[[], subprocess.CompletedProcess[str]]


def completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    """A stand-in CompletedProcess carrying only the verdict and the report."""
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def sequence(results: list[subprocess.CompletedProcess[str]]) -> Answer:
    """Answer with each planted result in order, holding the last one once spent."""
    replies = list(results)
    assert replies, "a planted answer list must not be empty"

    def answer() -> subprocess.CompletedProcess[str]:
        return replies.pop(0) if len(replies) > 1 else replies[0]

    return answer


def refused() -> subprocess.CompletedProcess[str]:
    """A host curl probe that could not connect."""
    return completed(7, stderr="Connection refused")


def json_state(payload: dict[str, object]) -> subprocess.CompletedProcess[str]:
    """One docker inspect reply carrying the given State object as JSON."""
    return completed(0, stdout=json.dumps(payload))


def state(
    status: str = "running",
    health: str | None = "starting",
    failing: int = 0,
    exit_code: int | None = 0,
) -> subprocess.CompletedProcess[str]:
    """One docker inspect JSON reply with the named State fields."""
    payload: dict[str, object] = {"Status": status, "ExitCode": exit_code}
    if health is not None:
        payload["Health"] = {"Status": health, "FailingStreak": failing}
    return json_state(payload)


def raw_state(raw: str) -> subprocess.CompletedProcess[str]:
    """One docker inspect reply with raw hostile stdout."""
    return completed(0, stdout=raw)


def _record(commands: list[list[str]], command: list[str], kwargs: dict[str, object]) -> list[str]:
    assert kwargs.get("capture") is True
    recorded = list(command)
    commands.append(recorded)
    return recorded


def runner(
    commands: list[list[str]],
    curl: Answer,
    inspect: Answer | None,
    *,
    logs: str = "container logs",
) -> Callable[..., subprocess.CompletedProcess[str]]:
    """A _run double that records argv and answers curl, inspect and logs only."""

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        argv = _record(commands, command, kwargs)
        if argv[0] == "curl":
            return curl()
        if argv[:2] == ["docker", "inspect"]:
            if inspect is None:
                raise AssertionError("docker inspect should not run")
            return inspect()
        if argv[:2] == ["docker", "logs"]:
            return completed(0, stdout=logs)
        raise AssertionError(f"unexpected command: {argv}")

    return run


def smoke_runner(
    commands: list[list[str]],
    *,
    ready: subprocess.CompletedProcess[str] | None = None,
) -> Callable[..., subprocess.CompletedProcess[str]]:
    """A _run double for _smoke_image: docker rm/run and health curl answer, ready as planted."""

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        _record(commands, argv, kwargs)
        if argv[:2] in (["docker", "rm"], ["docker", "run"]):
            return completed(0)
        if argv[0] == "curl" and "/health" in argv[-1]:
            return completed(0)
        if argv[0] == "curl" and ready is not None:
            return ready
        raise AssertionError(f"unexpected command: {argv}")

    return run


def write_dockerfile(tmp_path: Path, healthcheck: str = REAL_HEALTHCHECK) -> Path:
    """A minimal Dockerfile fixture carrying the given HEALTHCHECK instruction."""
    path = tmp_path / "Dockerfile"
    path.write_text(f"FROM scratch\n{healthcheck}\n", encoding="utf-8")
    return path


def use_dockerfile(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Point the owning Dockerfile resolver at the fixture path."""
    monkeypatch.setattr(image_module, "dockerfile_path", lambda: path.as_posix())


def scripted_wait(monkeypatch: pytest.MonkeyPatch) -> tuple[Timeline, list[float]]:
    """Replace the module's one clock and one wait with a zero-wall-time timeline."""
    timeline = Timeline()
    pauses: list[float] = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        timeline.advance(seconds)

    monkeypatch.setattr(image_smoke, "_now", timeline)
    monkeypatch.setattr(image_smoke, "_pause", pause)
    return timeline, pauses


def _wire_wait(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    inspect: Answer | None,
    curl: Answer,
    healthcheck: str = REAL_HEALTHCHECK,
) -> tuple[Timeline, list[float], list[list[str]]]:
    """Wire the Dockerfile fixture, scripted timeline and recording runner together."""
    use_dockerfile(monkeypatch, write_dockerfile(tmp_path, healthcheck))
    timeline, pauses = scripted_wait(monkeypatch)
    commands: list[list[str]] = []
    monkeypatch.setattr(image_smoke, "_run", runner(commands, curl, inspect))
    return timeline, pauses, commands


def arrange_wait(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    inspect: Answer | None,
    curl: Answer = refused,
) -> tuple[Timeline, list[float], list[list[str]]]:
    """Wire the Dockerfile fixture, scripted timeline and recording runner together."""
    return _wire_wait(monkeypatch, tmp_path, inspect=inspect, curl=curl)


def expect_exit(action: Callable[[], object]) -> int | str | None:
    """Run an action that must raise SystemExit; convert crashes to assertion failures."""
    try:
        action()
    except SystemExit as refusal:
        return refusal.code
    except Exception as exc:
        pytest.fail(f"expected SystemExit, got {type(exc).__name__}: {exc}")
    pytest.fail("expected SystemExit, but the call returned normally")


def wait_refusal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    inspect: Answer | None,
    curl: Answer = refused,
    fail_code: int = 3,
    healthcheck: str = REAL_HEALTHCHECK,
) -> tuple[str, Timeline, list[float], list[list[str]]]:
    """Run one expected health wait refusal and return its stderr and instruments."""
    timeline, pauses, commands = _wire_wait(
        monkeypatch,
        tmp_path,
        inspect=inspect,
        curl=curl,
        healthcheck=healthcheck,
    )
    code = expect_exit(lambda: image_smoke._wait_for_health("smoke", fail_code=fail_code))
    assert code == fail_code
    assert code not in (5, 6)
    return capsys.readouterr().err, timeline, pauses, commands


def forbid_probes(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record commands and fail the row if any curl or docker command spawns."""
    commands: list[list[str]] = []
    monkeypatch.setattr(
        image_smoke,
        "_run",
        runner(commands, lambda: pytest.fail("curl must not run"), None),
    )
    return commands


def refuse_without_probes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    fail_code: int = 3,
) -> tuple[int | str | None, str, list[list[str]]]:
    """Run an expected exit refusal where no curl or docker command may spawn."""
    commands = forbid_probes(monkeypatch)
    code = expect_exit(lambda: image_smoke._wait_for_health("smoke", fail_code=fail_code))
    return code, capsys.readouterr().err, commands


def wait_success(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    inspect: Answer | None,
    curl: Answer,
) -> tuple[Timeline, list[float], list[list[str]], int]:
    """Run one healthy health wait and return its instruments and exit code."""
    timeline, pauses, commands = arrange_wait(monkeypatch, tmp_path, inspect=inspect, curl=curl)
    try:
        code = image_smoke._wait_for_health("smoke")
    except SystemExit as refusal:
        pytest.fail(f"healthy wait exited with {refusal.code}")
    except Exception as exc:
        pytest.fail(f"healthy wait crashed with {type(exc).__name__}: {exc}")
    return timeline, pauses, commands, code


def wait_through_starting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    refused_polls: int,
) -> tuple[Timeline, list[float], list[list[str]], int]:
    """Run a wait that sees failed curls with Docker still starting, then succeeds."""
    replies = [completed(7, stderr="Connection refused")] * refused_polls + [completed(0)]
    return wait_success(
        monkeypatch,
        tmp_path,
        inspect=lambda: state("running", "starting", 0, 0),
        curl=sequence(replies),
    )


def matching(commands: list[list[str]], *prefix: str) -> list[list[str]]:
    """Every recorded command whose argv starts with the given tokens."""
    return [command for command in commands if command[: len(prefix)] == list(prefix)]


def assert_budget_refusal(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    expected_line: str,
    *,
    fail_code: int = 3,
) -> None:
    """Assert a clean budget refusal before any probe and no spawned command."""
    code, err, commands = refuse_without_probes(monkeypatch, capsys, fail_code=fail_code)
    assert code == fail_code
    assert code not in (5, 6)
    assert err == f"{expected_line}\n"
    assert commands == []


def assert_exit(
    call: Callable[[], object],
    capsys: pytest.CaptureFixture[str],
    *,
    code: int,
    line: str,
) -> None:
    """Assert a clean SystemExit carrying one exact stderr line."""
    actual = expect_exit(call)
    assert actual == code
    assert capsys.readouterr().err == f"{line}\n"


def assert_healthcheck_refusal(text: str, expected: str) -> None:
    """Assert parse_healthcheck refuses with one exact full message."""
    try:
        image_health.parse_healthcheck(text)
    except image_health.HealthDeclarationError as refusal:
        assert str(refusal) == expected
        return
    except Exception as exc:
        pytest.fail(f"expected HealthDeclarationError, got {type(exc).__name__}: {exc}")
    pytest.fail("expected HealthDeclarationError, but parse_healthcheck returned")


def assert_timing_refusal(
    make_timing: Callable[[], object],
    option: HealthOption,
    reason: HealthTimingRefusalReason,
    message: str,
) -> None:
    """Assert a typed HealthTimingRefusal carries the exact option, reason and message."""
    try:
        make_timing()
    except HealthTimingRefusal as refusal:
        assert refusal.option is option
        assert refusal.reason is reason
        assert str(refusal) == message
        return
    except Exception as exc:
        pytest.fail(f"expected HealthTimingRefusal, got {type(exc).__name__}: {exc}")
    pytest.fail("expected HealthTimingRefusal, but the timing call returned")


def preview_token(token: str) -> str:
    """The exact refusal preview spelling for one hostile option token."""
    return repr(token) if len(token) <= 32 else repr(f"{token[:16]}...<{len(token)} chars>")


def with_option(option: str, value: str) -> str:
    """Replace one REAL_HEALTHCHECK option spelling with a test value."""
    return REAL_HEALTHCHECK.replace(option, value)


def assert_bounded_curl(argv: list[str], url: str, *, max_time: str = "10") -> None:
    """Assert one probe uses the shared bounded curl argv for its URL."""
    assert argv[0] == "curl"
    assert argv[1:4] == ["--noproxy", "*", "-fsS"]
    assert "--connect-timeout" in argv
    assert argv[argv.index("--connect-timeout") + 1] == "5"
    assert "--max-time" in argv
    assert argv[argv.index("--max-time") + 1] == max_time
    assert argv[-1] == url


def assert_immediate_refusal(
    err: str,
    timeline: Timeline,
    pauses: list[float],
    *,
    expected_first: str,
    expected_state: str,
    commands: list[list[str]] | None = None,
) -> None:
    """Assert an immediate refusal line/state, zero pause, and one probe pair."""
    assert timeline.now == 0.0
    assert pauses == []
    lines = err.splitlines()
    assert lines[0] == expected_first
    assert expected_state in err
    assert "timed out" not in err
    if commands is not None:
        assert len(matching(commands, "curl")) == 1
        assert len(matching(commands, "docker", "inspect")) == 1


def assert_timeout_triage(
    err: str,
    timeline: Timeline,
    pauses: list[float],
    *,
    expected_first: str,
    expected_state: str,
) -> None:
    """Assert the 165s fixture timeout and its exact first two lines."""
    assert timeline.now == 165.0
    assert len(pauses) == 165
    lines = err.splitlines()
    assert lines[0] == expected_first
    assert lines[1] == expected_state
