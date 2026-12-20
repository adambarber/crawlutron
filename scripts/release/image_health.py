"""Dockerfile HEALTHCHECK parsing and health-wait triage for the release image smoke."""

from __future__ import annotations

import json
from typing import TypeGuard

from scripts.walk_primitives import read_file_text
from utils.image_health_model import (
    MAX_HEALTHCHECK_DURATION_NANOSECONDS,
    MAX_HEALTHCHECK_RETRIES,
    ContainerHealth,
    DockerStatus,
    HealthBudgetRefusal,
    HealthDeclarationError,
    HealthOption,
    HealthPhase,
    HealthRefusalReason,
    HealthTiming,
    InspectStateRefusal,
)
from utils.paths import REPO_ROOT

CURL_CONNECT_TIMEOUT_SECONDS = 5
CURL_MAX_TIME_SECONDS = 10

_OPTION_NAMES: dict[str, HealthOption] = {
    "interval": HealthOption.INTERVAL,
    "timeout": HealthOption.TIMEOUT,
    "start-period": HealthOption.START_PERIOD,
    "retries": HealthOption.RETRIES,
}
_OPTION_TEXT: dict[HealthOption, str] = {option: name for name, option in _OPTION_NAMES.items()}
_REQUIRED_OPTIONS: tuple[HealthOption, ...] = (
    HealthOption.INTERVAL,
    HealthOption.TIMEOUT,
    HealthOption.START_PERIOD,
    HealthOption.RETRIES,
)

_DURATION_UNITS: tuple[tuple[str, int], ...] = (
    ("ns", 1),
    ("us", 1_000),
    ("µs", 1_000),
    ("μs", 1_000),
    ("ms", 1_000_000),
    ("s", 1_000_000_000),
    ("m", 60 * 1_000_000_000),
    ("h", 3600 * 1_000_000_000),
)

_DOCKER_STATUS_NAMES: dict[str, DockerStatus] = {
    "created": DockerStatus.CREATED,
    "running": DockerStatus.RUNNING,
    "exited": DockerStatus.EXITED,
    "dead": DockerStatus.DEAD,
}
_DOCKER_STATUS_TEXT: dict[DockerStatus, str] = {
    **{status: name for name, status in _DOCKER_STATUS_NAMES.items()},
    DockerStatus.UNKNOWN: "unknown",
}
_HEALTH_PHASE_NAMES: dict[str, HealthPhase] = {
    "starting": HealthPhase.STARTING,
    "healthy": HealthPhase.HEALTHY,
    "unhealthy": HealthPhase.UNHEALTHY,
}
_HEALTH_PHASE_TEXT: dict[HealthPhase, str] = {
    **{phase: name for name, phase in _HEALTH_PHASE_NAMES.items()},
    HealthPhase.MISSING: "missing",
    HealthPhase.UNKNOWN: "unknown",
}

_IMMEDIATE_STATUS_REFUSAL: dict[DockerStatus, HealthRefusalReason] = {
    DockerStatus.CREATED: HealthRefusalReason.NEVER_STARTED,
    DockerStatus.EXITED: HealthRefusalReason.EXITED,
    DockerStatus.DEAD: HealthRefusalReason.EXITED,
}
_TIMEOUT_REFUSAL: dict[HealthPhase, HealthRefusalReason] = {
    HealthPhase.STARTING: HealthRefusalReason.TIMEOUT_STARTING,
    HealthPhase.MISSING: HealthRefusalReason.TIMEOUT_NO_HEALTH,
    HealthPhase.HEALTHY: HealthRefusalReason.TIMEOUT_HEALTHY_UNREACHABLE,
    HealthPhase.UNKNOWN: HealthRefusalReason.TIMEOUT_UNKNOWN_HEALTH,
    HealthPhase.UNHEALTHY: HealthRefusalReason.UNHEALTHY,
}
_REFUSAL_TEMPLATES: dict[HealthRefusalReason, str] = {
    HealthRefusalReason.NEVER_STARTED: "container never started before health passed: created",
    HealthRefusalReason.EXITED: "container exited before health passed: {status} {exit_code}",
    HealthRefusalReason.UNHEALTHY: (
        "container healthcheck reported unhealthy after {failing_streak} failed check(s)"
    ),
    HealthRefusalReason.TIMEOUT_STARTING: "health check timed out: container still starting",
    HealthRefusalReason.TIMEOUT_NO_HEALTH: "health check timed out: container reports no health status",
    HealthRefusalReason.TIMEOUT_HEALTHY_UNREACHABLE: (
        "health check timed out: container reports healthy but host /health is unreachable"
    ),
    HealthRefusalReason.TIMEOUT_UNKNOWN_HEALTH: (
        "health check timed out: container health status is not healthy"
    ),
    HealthRefusalReason.INSPECT_REFUSED: "docker inspect failed: {detail}",
    HealthRefusalReason.INSPECT_MALFORMED: "docker inspect returned malformed state: {detail}",
    HealthRefusalReason.BUDGET_REFUSAL: "cannot derive health wait budget: {detail}",
}


def _logical_lines(text: str) -> tuple[str, ...]:
    """Join Dockerfile continuation lines, skipping blank and comment lines."""
    buffer = ""
    instructions: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            buffer += line[:-1].rstrip() + " "
            continue
        buffer += line
        instructions.append(buffer.strip())
        buffer = ""
    if buffer:
        raise HealthDeclarationError("Dockerfile HEALTHCHECK ends with an incomplete continuation")
    return tuple(instructions)


def _healthcheck_instruction(text: str) -> str:
    """The Dockerfile's single HEALTHCHECK instruction, continuation lines joined."""
    instructions = _logical_lines(text)
    for instruction in instructions:
        parts = instruction.split(None, 1)
        if parts and parts[0].upper() != "HEALTHCHECK" and "<<" in instruction:
            raise HealthDeclarationError(
                "Dockerfile heredoc syntax is not supported for HEALTHCHECK derivation"
            )
    healthchecks = [
        instruction
        for instruction in instructions
        if (parts := instruction.split(None, 1)) and parts[0].upper() == "HEALTHCHECK"
    ]
    if not healthchecks:
        raise HealthDeclarationError("Dockerfile declares no HEALTHCHECK instruction")
    if len(healthchecks) > 1:
        raise HealthDeclarationError("Dockerfile declares more than one HEALTHCHECK instruction")
    return healthchecks[0]


def _parse_option_token(token: str) -> tuple[HealthOption, str]:
    """One --name=value option token, translated to a typed option."""
    if not token.startswith("--"):
        raise HealthDeclarationError(f"HEALTHCHECK has an invalid option token: {token!r}")
    name, separator, value = token[2:].partition("=")
    if not separator or not name or not value:
        raise HealthDeclarationError(f"HEALTHCHECK has an invalid option token: {token!r}")
    option = _OPTION_NAMES.get(name)
    if option is None:
        raise HealthDeclarationError(f"HEALTHCHECK has unknown option: --{name}")
    return option, value


def _preview(value: str) -> str:
    """Keep refusal text readable for hostile oversized tokens."""
    return repr(value) if len(value) <= 32 else repr(f"{value[:16]}...<{len(value)} chars>")


def _duration_error(
    option: HealthOption, value: str, *, out_of_range: bool = False
) -> HealthDeclarationError:
    reason = "is outside the int64-nanosecond range" if out_of_range else "has an invalid duration"
    return HealthDeclarationError(f"HEALTHCHECK --{_OPTION_TEXT[option]} {reason}: {_preview(value)}")


def _parse_duration(value: str, option: HealthOption) -> float:
    """Parse a Go duration string into seconds within Go's int64-nanosecond range."""
    index = 0
    sign = 1
    if value[0] in "+-":
        sign = -1 if value[0] == "-" else 1
        index = 1
        if index == len(value):
            raise _duration_error(option, value)
    total_ns = 0
    while index < len(value):
        integer_start = index
        while index < len(value) and "0" <= value[index] <= "9":
            index += 1
        integer_digits = value[integer_start:index]
        fraction_digits = ""
        if index < len(value) and value[index] == ".":
            index += 1
            fraction_start = index
            while index < len(value) and "0" <= value[index] <= "9":
                index += 1
            fraction_digits = value[fraction_start:index]
        if not integer_digits and not fraction_digits:
            raise _duration_error(option, value)
        unit = next(
            (
                (unit_text, nanoseconds)
                for unit_text, nanoseconds in _DURATION_UNITS
                if value.startswith(unit_text, index)
            ),
            None,
        )
        if unit is None:
            raise _duration_error(option, value)
        try:
            whole = int(integer_digits) if integer_digits else 0
            fraction = int(fraction_digits) if fraction_digits else 0
        except ValueError as exc:
            raise _duration_error(option, value) from exc
        unit_text, unit_ns = unit
        if whole > MAX_HEALTHCHECK_DURATION_NANOSECONDS // unit_ns:
            raise _duration_error(option, value, out_of_range=True)
        component_ns = whole * unit_ns
        if fraction_digits:
            component_ns += (fraction * unit_ns) // (10 ** len(fraction_digits))
        if component_ns > MAX_HEALTHCHECK_DURATION_NANOSECONDS - total_ns:
            raise _duration_error(option, value, out_of_range=True)
        total_ns += component_ns
        index += len(unit_text)
    return (total_ns * sign) / 1_000_000_000


def parse_healthcheck(text: str) -> HealthTiming:
    """Parse one Dockerfile's HEALTHCHECK into a frozen HealthTiming."""
    instruction = _healthcheck_instruction(text)
    parts = instruction.split(None, 1)
    tokens = parts[1].split() if len(parts) > 1 else []
    if not tokens:
        raise HealthDeclarationError("HEALTHCHECK is missing its command")
    values: dict[HealthOption, str] = {}
    cursor = 0
    while cursor < len(tokens):
        token = tokens[cursor]
        if token.upper() == "CMD":
            cursor += 1
            break
        if token.upper() == "NONE":
            raise HealthDeclarationError("HEALTHCHECK NONE declares no healthcheck budget")
        option, value = _parse_option_token(token)
        if option in values:
            raise HealthDeclarationError(f"HEALTHCHECK repeats option --{_OPTION_TEXT[option]}")
        values[option] = value
        cursor += 1
    else:
        raise HealthDeclarationError("HEALTHCHECK declares no CMD")
    if cursor >= len(tokens):
        raise HealthDeclarationError("HEALTHCHECK declares no CMD command")
    missing = [option for option in _REQUIRED_OPTIONS if option not in values]
    if missing:
        named = ", ".join(f"--{_OPTION_TEXT[option]}" for option in missing)
        raise HealthDeclarationError(f"HEALTHCHECK is missing required option(s): {named}")
    interval = _parse_duration(values[HealthOption.INTERVAL], HealthOption.INTERVAL)
    timeout = _parse_duration(values[HealthOption.TIMEOUT], HealthOption.TIMEOUT)
    start_period = _parse_duration(values[HealthOption.START_PERIOD], HealthOption.START_PERIOD)
    if start_period < 0:
        raise HealthDeclarationError("HEALTHCHECK --start-period must be a non-negative duration")
    if interval <= 0 or timeout <= 0:
        raise HealthDeclarationError("HEALTHCHECK --interval and --timeout must be positive durations")
    retries_raw = values[HealthOption.RETRIES]
    if not retries_raw or not all("0" <= character <= "9" for character in retries_raw):
        raise HealthDeclarationError(
            f"HEALTHCHECK --retries must be a positive integer: {_preview(retries_raw)}"
        )
    try:
        retries = int(retries_raw)
    except ValueError as exc:
        raise HealthDeclarationError(
            f"HEALTHCHECK --retries is outside the supported range: {_preview(retries_raw)}"
        ) from exc
    if retries < 1 or retries > MAX_HEALTHCHECK_RETRIES:
        raise HealthDeclarationError(
            f"HEALTHCHECK --retries must be between 1 and {MAX_HEALTHCHECK_RETRIES}: {_preview(retries_raw)}"
        )
    return HealthTiming(
        start_period_seconds=start_period,
        interval_seconds=interval,
        timeout_seconds=timeout,
        retries=retries,
    )


def load_health_timing() -> HealthTiming:
    """Read and parse the owning app Dockerfile, naming the resolved path on refusal."""
    from scripts.release import image as image_module

    try:
        dockerfile = image_module._dockerfile_path()
    except SystemExit as exc:
        raise HealthBudgetRefusal(str(exc.code)) from exc
    path = REPO_ROOT / dockerfile
    try:
        text = read_file_text(path)
    except (OSError, UnicodeError) as exc:
        raise HealthBudgetRefusal(f"{path.as_posix()}: {exc}") from exc
    try:
        return parse_healthcheck(text)
    except HealthDeclarationError as exc:
        raise HealthBudgetRefusal(f"{path.as_posix()}: {exc}") from exc


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _status_from_payload(payload: dict[str, object]) -> DockerStatus:
    raw = payload.get("Status")
    if not isinstance(raw, str):
        return DockerStatus.UNKNOWN
    return _DOCKER_STATUS_NAMES.get(raw.strip().lower(), DockerStatus.UNKNOWN)


def _health_phase_and_streak(payload: dict[str, object]) -> tuple[HealthPhase, int]:
    health = payload.get("Health")
    if health is None:
        return HealthPhase.MISSING, 0
    if not isinstance(health, dict):
        return HealthPhase.UNKNOWN, 0
    raw_status = health.get("Status")
    if raw_status is None:
        phase = HealthPhase.MISSING
    elif not isinstance(raw_status, str):
        phase = HealthPhase.UNKNOWN
    else:
        phase = _HEALTH_PHASE_NAMES.get(raw_status.strip().lower(), HealthPhase.UNKNOWN)
    streak: object = health.get("FailingStreak")
    if _is_int(streak):
        return phase, streak
    return phase, 0


def parse_inspect_state(stdout: str) -> ContainerHealth:
    """Translate one docker inspect JSON State payload into typed health facts."""
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        raise InspectStateRefusal(repr(stdout)) from exc
    if not isinstance(payload, dict):
        raise InspectStateRefusal(repr(stdout))
    phase, failing_streak = _health_phase_and_streak(payload)
    exit_raw = payload.get("ExitCode")
    exit_code = exit_raw if _is_int(exit_raw) else None
    return ContainerHealth(
        status=_status_from_payload(payload),
        phase=phase,
        failing_streak=failing_streak,
        exit_code=exit_code,
    )


def immediate_refusal(health: ContainerHealth) -> HealthRefusalReason | None:
    """The immediate refusal a container's Docker state already proves, if any."""
    status_reason = _IMMEDIATE_STATUS_REFUSAL.get(health.status)
    if status_reason is not None:
        return status_reason
    if health.phase is HealthPhase.UNHEALTHY:
        return HealthRefusalReason.UNHEALTHY
    return None


def timeout_refusal(phase: HealthPhase) -> HealthRefusalReason:
    """The timeout refusal that names what Docker's health phase was."""
    return _TIMEOUT_REFUSAL[phase]


def refusal_message(
    reason: HealthRefusalReason,
    *,
    health: ContainerHealth | None = None,
    detail: str = "",
) -> str:
    """The exact one-line message for a refusal reason and its typed state."""
    status_text = _DOCKER_STATUS_TEXT[health.status] if health is not None else "unknown"
    exit_text = "unknown" if health is None or health.exit_code is None else str(health.exit_code)
    failing_streak = health.failing_streak if health is not None else 0
    return _REFUSAL_TEMPLATES[reason].format(
        status=status_text,
        exit_code=exit_text,
        failing_streak=failing_streak,
        detail=detail,
    )


def format_container_health(health: ContainerHealth, timing: HealthTiming) -> str:
    """The structured triage line with state, health, streak, exit code and budget."""
    exit_text = "unknown" if health.exit_code is None else str(health.exit_code)
    return (
        f"State.Status={_DOCKER_STATUS_TEXT[health.status]} "
        f"Health.Status={_HEALTH_PHASE_TEXT[health.phase]} "
        f"FailingStreak={health.failing_streak} "
        f"State.ExitCode={exit_text} wait_budget={timing.budget_seconds:g}s"
    )


def _curl_max_time_seconds(timing: HealthTiming) -> float:
    return min(timing.timeout_seconds, CURL_MAX_TIME_SECONDS)


def _curl_probe_argv(url: str, timing: HealthTiming) -> list[str]:
    """One bounded host curl argv shared by the health and ready probes."""
    return [
        "curl",
        "--noproxy",
        "*",
        "-fsS",
        "--connect-timeout",
        str(CURL_CONNECT_TIMEOUT_SECONDS),
        "--max-time",
        f"{_curl_max_time_seconds(timing):g}",
        url,
    ]
