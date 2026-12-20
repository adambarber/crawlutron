"""Dockerfile HEALTHCHECK parsing and health-wait triage for the release image smoke."""

from __future__ import annotations

import json
from typing import TypeGuard

from scripts.walk_primitives import read_file_text
from utils.image_health_model import (
    HEALTH_OPTION_FLAGS,
    ContainerHealth,
    DockerfileLexState,
    DockerStatus,
    HealthBudgetRefusal,
    HealthDeclarationError,
    HealthOption,
    HealthPhase,
    HealthRefusalReason,
    HealthTiming,
    HealthTimingRefusal,
    InspectStateRefusal,
)
from utils.paths import REPO_ROOT

CURL_CONNECT_TIMEOUT_SECONDS = 5
CURL_MAX_TIME_SECONDS = 10

_OPTION_TEXT: dict[HealthOption, str] = {option: spec.flag for option, spec in HEALTH_OPTION_FLAGS.items()}
_OPTION_NAMES: dict[str, HealthOption] = {flag: option for option, flag in _OPTION_TEXT.items()}
_REQUIRED_OPTIONS: tuple[HealthOption, ...] = (
    HealthOption.INTERVAL,
    HealthOption.TIMEOUT,
    HealthOption.START_PERIOD,
    HealthOption.RETRIES,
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


def _quoted_delimiter_after(instruction: str, position: int) -> tuple[bool, int]:
    """Whether a heredoc delimiter is a non-empty quoted token starting at position."""
    quote = instruction[position]
    cursor = position + 1
    content_start = cursor
    while cursor < len(instruction):
        char = instruction[cursor]
        if char == "\\" and quote == '"' and cursor + 1 < len(instruction):
            cursor += 2
            continue
        if char == quote:
            return cursor > content_start, cursor + 1
        cursor += 1
    return cursor > content_start, cursor


def _lex_angle_operator(instruction: str, index: int) -> tuple[int, bool]:
    """Return the next lexer index and whether << at index is a heredoc introducer."""
    if index + 2 < len(instruction) and instruction[index + 2] == "<":
        return index + 3, False
    position = index + 2
    if position < len(instruction) and instruction[position] == "-":
        position += 1
    if position < len(instruction):
        delimiter_char = instruction[position]
        if delimiter_char in ("'", '"'):
            present, next_index = _quoted_delimiter_after(instruction, position)
            return next_index, present
        if not delimiter_char.isspace() and delimiter_char != "<":
            return index + 2, True
    return index + 2, False


def _lex_step(
    instruction: str,
    index: int,
    state: DockerfileLexState,
    resume_state: DockerfileLexState,
) -> tuple[int, DockerfileLexState, DockerfileLexState, bool]:
    """Advance the quote/escape state machine one character or operator."""
    char = instruction[index]
    if state is DockerfileLexState.BACKSLASH:
        return index + 1, resume_state, resume_state, False
    if state is DockerfileLexState.SINGLE_QUOTE:
        next_state = DockerfileLexState.UNQUOTED if char == "'" else state
        return index + 1, next_state, resume_state, False
    if state is DockerfileLexState.DOUBLE_QUOTE:
        if char == '"':
            return index + 1, DockerfileLexState.UNQUOTED, resume_state, False
        if char == "\\":
            return index + 1, DockerfileLexState.BACKSLASH, state, False
        return index + 1, state, resume_state, False
    if char == "\\":
        return index + 1, DockerfileLexState.BACKSLASH, DockerfileLexState.UNQUOTED, False
    if char == "'":
        return index + 1, DockerfileLexState.SINGLE_QUOTE, resume_state, False
    if char == '"':
        return index + 1, DockerfileLexState.DOUBLE_QUOTE, resume_state, False
    if char == "<" and index + 1 < len(instruction) and instruction[index + 1] == "<":
        next_index, found = _lex_angle_operator(instruction, index)
        return next_index, DockerfileLexState.UNQUOTED, DockerfileLexState.UNQUOTED, found
    return index + 1, state, resume_state, False


def _has_heredoc_introducer(instruction: str) -> bool:
    """Conservatively detect an unquoted << heredoc introducer in one instruction."""
    state = DockerfileLexState.UNQUOTED
    resume_state = DockerfileLexState.UNQUOTED
    index = 0
    while index < len(instruction):
        index, state, resume_state, found = _lex_step(instruction, index, state, resume_state)
        if found:
            return True
    return False


def _scan_instruction_heredoc(instruction: str) -> None:
    """Refuse one complete instruction carrying a conservatively detected heredoc."""
    if _has_heredoc_introducer(instruction):
        raise HealthDeclarationError("Dockerfile heredoc syntax is not supported for HEALTHCHECK derivation")


def _healthcheck_instruction(text: str) -> str:
    """Scan each complete instruction immediately and return the single HEALTHCHECK."""
    buffer = ""
    healthchecks: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            buffer += line[:-1].rstrip() + " "
            continue
        buffer += line
        instruction = buffer.strip()
        buffer = ""
        _scan_instruction_heredoc(instruction)
        parts = instruction.split(None, 1)
        if parts and parts[0].upper() == "HEALTHCHECK":
            healthchecks.append(instruction)
    if buffer:
        raise HealthDeclarationError("Dockerfile HEALTHCHECK ends with an incomplete continuation")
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
    try:
        return HealthTiming.parse(
            start_period=values[HealthOption.START_PERIOD],
            interval=values[HealthOption.INTERVAL],
            timeout=values[HealthOption.TIMEOUT],
            retries=values[HealthOption.RETRIES],
        )
    except HealthTimingRefusal as refusal:
        raise HealthDeclarationError(str(refusal)) from refusal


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
