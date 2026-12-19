"""Named states for the egress topology, decided without Docker and without a clock (#2285).

The fixture this replaces answered one boolean, so a broken probe, an exited container, an
unhealthy one and a cold start were indistinguishable; here the verdict is a value.
"""

from __future__ import annotations

import json
import re
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from os import scandir
from pathlib import Path
from typing import Protocol

#: Seconds between probes inside the wait window.
POLL_INTERVAL_SECONDS = 1.0

#: Docker's container state that means "not running yet", which is a wait, not a verdict.
_CREATED = "created"

_UNIT_SECONDS = {"ns": 1e-9, "us": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}
_DURATION = re.compile(r"(?P<value>\d+(?:\.\d+)?)(?P<unit>ns|us|ms|s|m|h)")


class State(StrEnum):
    """What the stack is doing, as one name a failure line can carry."""

    UP_HEALTHY = "up_healthy"
    UP_STARTING = "up_starting"
    UP_UNHEALTHY = "up_unhealthy"
    NEVER_STARTED = "never_started"
    CRASH_LOOPED = "crash_looped"
    PROBE_FAILED = "probe_failed"
    PROBE_UNPARSABLE = "probe_unparsable"
    DEADLINE_TOO_SHORT = "deadline_too_short"


#: States that end a wait: the stack serves, or it can never serve.
TERMINAL = frozenset({State.UP_HEALTHY, State.UP_UNHEALTHY, State.NEVER_STARTED, State.CRASH_LOOPED})


class ProcessResult(Protocol):
    """The three fields a subprocess reply carries, so no live probe is needed to classify one."""

    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class StackState:
    """One named answer to "is the stack serving"; ``state`` is the discriminator."""

    state: State
    detail: str = ""

    def report(self) -> str:
        """The sentence an assertion reports: the state plus what the probe saw."""
        return f"{self.state.value}: {self.detail}" if self.detail else self.state.value


def _compact(payload: str) -> str:
    """A payload short enough to name in a failure line."""
    text = payload.strip()
    return text[:400] if text else "<empty payload>"


def _records(payload: str) -> list[dict[str, object]] | None:
    """The objects in one ``ps --format json`` reply; None when any part is not an object.

    Compose 5.5.0 prints one object per line, but older builds print a JSON array, so both
    shapes are read and anything else is a broken probe rather than an empty stack.
    """
    text = payload.strip()
    if not text:
        return []
    try:
        whole: object = json.loads(text)
    except json.JSONDecodeError:
        whole = None
    if isinstance(whole, list):
        if not all(isinstance(item, dict) for item in whole):
            return None
        return [item for item in whole if isinstance(item, dict)]
    records: list[dict[str, object]] = []
    for line in text.splitlines():
        try:
            value: object = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(value, dict):
            return None
        records.append(value)
    return records


def _service_of(record: Mapping[str, object]) -> str:
    """The service a ps record names, or its container name when the field is absent."""
    return str(record.get("Service") or record.get("Name") or "?")


def _crash_detail(record: Mapping[str, object]) -> str | None:
    """The exit evidence of a container that died, or None while it is alive or never ran.

    A restart policy turns a dead process into ``restarting`` with the last exit code on the
    record, so that is the crash loop; an ``exited`` container with code 0 never served.
    """
    state = record.get("State")
    exit_code = record.get("ExitCode")
    service = _service_of(record)
    if state == "restarting":
        return f"{service} restarting after exit {exit_code}"
    if state in {"exited", "dead"} and isinstance(exit_code, int) and exit_code != 0:
        return f"{service} {state} with exit {exit_code}"
    return None


def _failed_probe(returncode: int, stdout: str, stderr: str) -> StackState:
    """The state naming a ``ps`` that did not answer, with its own exit code and stderr."""
    said = stderr.strip() or stdout.strip() or "<no output>"
    return StackState(State.PROBE_FAILED, f"ps exited {returncode}: {said}")


def _classify_ingress(ingress: ProcessResult) -> StackState:
    """The state the ingress's own answer names, carrying its refusal verbatim.

    The relay is the only door a caller has, so its answer IS the routing claim: a refused
    connection is the proxy's evidence and outranks any docker health string.
    """
    if ingress.returncode != 0:
        said = ingress.stderr.strip() or f"ingress answered {ingress.returncode}"
        return StackState(State.UP_UNHEALTHY, said)
    body = ingress.stdout.strip()
    try:
        payload: object = json.loads(body)
    except json.JSONDecodeError:
        return StackState(State.UP_UNHEALTHY, f"ingress answered non-JSON: {_compact(body)}")
    status = payload.get("status") if isinstance(payload, Mapping) else None
    if status == "ok":
        return StackState(State.UP_HEALTHY)
    return StackState(State.UP_UNHEALTHY, f"ingress answered status={status!r}: {_compact(body)}")


def _app_reports_healthy(records: Sequence[Mapping[str, object]]) -> bool:
    """Whether every service that declares health currently reports healthy.

    Compose prints ``"Health": ""`` for a service with no healthcheck, which is the absence
    of a claim rather than an unhealthy one; only a non-empty health string is evidence.
    """
    healths = [record.get("Health") for record in records if record.get("Health") not in (None, "")]
    return bool(healths) and all(health == "healthy" for health in healths)


def classify_serving(ps: ProcessResult, ingress: ProcessResult | None = None) -> StackState:
    """Name what one whole-stack ``ps`` reply and one ingress answer say.

    A crash outranks everything, then "never started", then "still starting": only a shut door
    over an app that reports healthy is ``up_unhealthy``, which is the wiring defect.
    """
    if ps.returncode != 0:
        return _failed_probe(ps.returncode, ps.stdout, ps.stderr)
    records = _records(ps.stdout)
    if records is None:
        return StackState(State.PROBE_UNPARSABLE, _compact(ps.stdout))
    stateless: list[str] = []
    for record in records:
        if not str(record.get("State") or "").strip():
            stateless.append(str(record.get("Service") or "?"))
    if stateless:
        return StackState(State.PROBE_UNPARSABLE, f"ps records without a State: {stateless}")
    if not records:
        return StackState(State.NEVER_STARTED, "no container exists for the stack")
    crashes = [detail for record in records if (detail := _crash_detail(record)) is not None]
    if crashes:
        return StackState(State.CRASH_LOOPED, "; ".join(crashes))
    states = {_service_of(record): str(record.get("State") or "") for record in records}
    if all(state == _CREATED for state in states.values()):
        return StackState(State.NEVER_STARTED, "created, never started")
    if "running" not in states.values():
        return StackState(State.NEVER_STARTED, _state_listing(states))
    pending = {name: state for name, state in states.items() if state != "running"}
    if pending:
        return StackState(State.UP_STARTING, _state_listing(pending))
    unhealthy = [
        f"{_service_of(record)}: health={record.get('Health')}"
        for record in records
        if record.get("Health") == "unhealthy"
    ]
    if unhealthy:
        return StackState(State.UP_UNHEALTHY, "; ".join(unhealthy))
    opened = _classify_ingress(ingress) if ingress is not None else None
    if opened is not None and opened.state is State.UP_HEALTHY:
        return opened
    if _app_reports_healthy(records):
        said = opened.detail if opened is not None else "the ingress published no answer"
        return StackState(State.UP_UNHEALTHY, said)
    if opened is None:
        return StackState(State.UP_STARTING, "the ingress has not answered yet")
    return StackState(State.UP_STARTING, opened.detail)


def _state_listing(states: Mapping[str, str]) -> str:
    """One line naming each service's raw container state."""
    return ", ".join(f"{name}={state or '?'}" for name, state in sorted(states.items()))


def with_probe_output(state: StackState, output: str) -> StackState:
    """The same state carrying the container's own probe words beside the evidence it arrived with."""
    probed = output.strip()
    if not probed:
        return StackState(state.state, state.detail or "<inspect reported no probe output>")
    return StackState(state.state, f"{state.detail}; {probed}" if state.detail else probed)


def resolve_timeout(
    observations: Sequence[StackState], elapsed_seconds: float, healthy_at: str = "not-observed"
) -> StackState:
    """The state for a window that closed; a broken probe outranks a slow start.

    A probe that never answered is a defect of the check itself, so it is never reported as
    a short deadline: that collapse is the bug this module exists to kill.
    """
    if not observations:
        return StackState(State.PROBE_FAILED, "the probe never ran")
    last = observations[-1]
    if last.state in {State.PROBE_FAILED, State.PROBE_UNPARSABLE}:
        return last
    if last.state in TERMINAL:
        return last
    return StackState(State.DEADLINE_TOO_SHORT, f"{elapsed_seconds:.1f}s/{healthy_at}")


def wait_for_verdict(
    probe: Callable[[], StackState],
    *,
    deadline_at: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    interval_seconds: float = POLL_INTERVAL_SECONDS,
    enrich: Callable[[StackState], StackState] | None = None,
) -> StackState:
    """Poll until a terminal state or ``deadline_at``; every reason keeps its own name."""
    started = clock()
    observations: list[StackState] = []
    while True:
        state = probe()
        if state.state is State.UP_UNHEALTHY and enrich is not None:
            state = enrich(state)
        observations.append(state)
        if state.state in TERMINAL:
            return state
        now = clock()
        if now >= deadline_at:
            return resolve_timeout(observations, now - started)
        sleep(min(interval_seconds, max(0.0, deadline_at - now)))


def serving_wait(
    ps: Callable[[], ProcessResult],
    ingress: Callable[[], ProcessResult | None],
    *,
    deadline_at: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    enrich: Callable[[StackState], StackState] | None = None,
) -> StackState:
    """Wait until the ingress serves the app, and name the state when it does not."""

    def probe() -> StackState:
        return classify_serving(ps(), ingress())

    return wait_for_verdict(probe, deadline_at=deadline_at, clock=clock, sleep=sleep, enrich=enrich)


@dataclass(frozen=True)
class HealthTiming:
    """The three compose healthcheck numbers the setup deadline is derived from."""

    interval_seconds: float
    start_period_seconds: float
    timeout_seconds: float


class DeadlineDerivationError(AssertionError):
    """A compose healthcheck the test clock cannot give two evaluations to."""


def parse_duration(text: str) -> float:
    """Seconds for a compose duration such as ``30s``, ``1m30s`` or ``500ms``."""
    matches = list(_DURATION.finditer(text))
    if not matches or "".join(match.group(0) for match in matches) != text.strip():
        raise DeadlineDerivationError(f"unparsable compose duration {text!r}")
    return sum(float(match.group("value")) * _UNIT_SECONDS[match.group("unit")] for match in matches)


def merge_compose_layers(base: Mapping[str, object], override: Mapping[str, object]) -> dict[str, object]:
    """The document `docker compose -f base -f override config` would build.

    Compose merges mappings key by key and lets the later file win on a scalar, which is all
    a healthcheck override needs; a list keeps the override whole, as compose does.
    """
    merged: dict[str, object] = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            merged[key] = merge_compose_layers(current, value)
        else:
            merged[key] = value
    return merged


def healthcheck_timing(document: Mapping[str, object], service: str = "crawlutron") -> HealthTiming:
    """The live healthcheck interval and start period for one compose service."""
    services = document.get("services")
    section = services.get(service) if isinstance(services, Mapping) else None
    healthcheck = section.get("healthcheck") if isinstance(section, Mapping) else None
    if not isinstance(healthcheck, Mapping):
        raise DeadlineDerivationError(f"compose service {service!r} declares no healthcheck")
    missing = [key for key in ("interval", "start_period", "timeout") if key not in healthcheck]
    if missing:
        raise DeadlineDerivationError(f"compose healthcheck for {service!r} omits {missing}")
    return HealthTiming(
        interval_seconds=parse_duration(str(healthcheck["interval"])),
        start_period_seconds=parse_duration(str(healthcheck["start_period"])),
        timeout_seconds=parse_duration(str(healthcheck["timeout"])),
    )


def derive_setup_deadline(timing: HealthTiming, ceiling_seconds: float) -> float:
    """Seconds a cold start may take: the start period, two intervals, and one probe's budget.

    Two evaluations are the fewest that can tell "starting" from "never answers", and the
    probe budget covers a check that begins on the last boundary and is still running.
    """
    deadline = timing.start_period_seconds + 2 * timing.interval_seconds + timing.timeout_seconds
    if deadline > ceiling_seconds:
        raise DeadlineDerivationError(
            f"derived setup deadline {deadline:.0f}s (start_period "
            f"{timing.start_period_seconds:.0f}s + 2 x interval {timing.interval_seconds:.0f}s "
            f"+ timeout {timing.timeout_seconds:.0f}s) exceeds the {ceiling_seconds:.0f}s ceiling"
        )
    return deadline


@dataclass(frozen=True)
class DockerSource:
    """The three live reads a failure dump makes, injected so a canned run needs no Docker."""

    ps: Callable[[], ProcessResult]
    inspect: Callable[[str], ProcessResult]
    logs: Callable[[], ProcessResult]


def dump_diagnostics(out_dir: Path, services: Sequence[str], source: DockerSource) -> str:
    """Write the state a failed wait used to discard, and return the summary naming it.

    The dump happens before the caller raises: an assertion that fires first leaves no evidence.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    ps = source.ps()
    ps_payload = ps.stdout or ps.stderr
    (out_dir / "ps.json").write_text(ps_payload, encoding="utf-8")
    records = _records(ps.stdout) or []
    names = {str(record.get("Service") or ""): str(record.get("Name") or "") for record in records}
    inspect_payloads: dict[str, str] = {}
    for service in services:
        inspected = source.inspect(names.get(service) or service)
        payload = inspected.stdout or inspected.stderr
        inspect_payloads[service] = payload
        (out_dir / f"inspect-{service}.json").write_text(payload, encoding="utf-8")
    logs = source.logs()
    log_payload = logs.stdout or logs.stderr
    (out_dir / "crawlutron.log").write_text(log_payload, encoding="utf-8")
    summary = summarize_dump(ps_payload, inspect_payloads, log_payload)
    (out_dir / "summary.txt").write_text(summary, encoding="utf-8")
    return summary


def _inspect_line(service: str, payload: str) -> str:
    """One line naming a service's State: status, exit code and the last health probe's words."""
    try:
        document: object = json.loads(payload)
    except json.JSONDecodeError:
        return f"inspect: {service} unreadable payload: {_compact(payload)}"
    # `docker inspect --format '{{json .State}}'` prints the State object itself; a wrapper
    # is tolerated so a caller that passes the whole document is read too.
    state = document.get("State") if isinstance(document, Mapping) else None
    if not isinstance(state, Mapping):
        state = document if isinstance(document, Mapping) else None
    if not isinstance(state, Mapping) or "Status" not in state:
        return f"inspect: {service} no State in payload: {_compact(payload)}"
    health = state.get("Health")
    log = health.get("Log") if isinstance(health, Mapping) else None
    entry = log[-1] if isinstance(log, list) and log and isinstance(log[-1], Mapping) else {}
    status = health.get("Status") if isinstance(health, Mapping) else None
    said = str(entry.get("Output") or "<none>").strip()
    return (
        f"inspect: {service} status={state.get('Status', '?')} exit={state.get('ExitCode', '?')} "
        f"health={status or '<none>'} last-probe={said[:300] or '<none>'}"
    )


def summarize_dump(ps_payload: str, inspect_payloads: Mapping[str, str], log_payload: str) -> str:
    """Name what the dump holds: each service's state, health and last probe words."""
    lines = ["egress diagnostics"]
    records = _records(ps_payload)
    if records is None:
        lines.append("ps: unreadable payload (see ps.json)")
    elif not records:
        lines.append("ps: no container exists for the stack")
    for record in records or []:
        lines.append(
            f"ps: {record.get('Service', '?')} state={record.get('State', '?')} "
            f"health={record.get('Health') or '<none>'} exit={record.get('ExitCode', '?')}"
        )
    for service, payload in sorted(inspect_payloads.items()):
        lines.append(_inspect_line(service, payload))
    tail = [line for line in log_payload.splitlines() if line.strip()]
    lines.append(f"logs: crawlutron.log {len(tail)} lines, last: {tail[-1][:300] if tail else '<empty>'}")
    return "\n".join(lines)


def require_verdict(
    verdict: StackState,
    *,
    out_dir: Path,
    services: Sequence[str],
    source: DockerSource,
    subject: str = "the egress stack",
) -> None:
    """Pass on a healthy state; otherwise preserve the evidence first and raise with it."""
    out_dir.mkdir(parents=True, exist_ok=True)
    if verdict.state is State.UP_HEALTHY:
        (out_dir / "state.txt").write_text(f"{subject}: {State.UP_HEALTHY.value}\n", encoding="utf-8")
        return
    summary = dump_diagnostics(out_dir, services, source)
    (out_dir / "state.txt").write_text(f"{subject}: {verdict.report()}\n", encoding="utf-8")
    raise AssertionError(f"{subject} did not become ready: {verdict.report()}\n{summary}")


#: The host directories docker-compose.yml bind-mounts over the image's own.
BIND_MOUNTS = ("cache", "logs")

#: Modes and entry budget for repairing bind-mount trees before container start.
BIND_MOUNT_DIR_MODE = 0o777
BIND_MOUNT_FILE_MODE = 0o666
#: 5x ContentCache's 10,000-entry default (test-support cap; production cap gate scans src only).
BIND_MOUNT_ENTRY_LIMIT = 50_000


def _repair_bind_mount_entries(mount: Path) -> None:
    """Repair entry modes; skip symlinks and bound total entries (scandir streams)."""
    pending = [mount]
    seen = 0
    while pending:
        directory = pending.pop()
        try:
            with scandir(directory) as entries:
                for entry in entries:
                    seen += 1
                    if seen > BIND_MOUNT_ENTRY_LIMIT:
                        raise RuntimeError(f"bind mount {mount} exceeds {BIND_MOUNT_ENTRY_LIMIT} entries")
                    if entry.is_symlink():
                        continue
                    entry_path = Path(entry.path)
                    if entry.is_dir(follow_symlinks=False):
                        entry_path.chmod(BIND_MOUNT_DIR_MODE)
                        pending.append(entry_path)
                    elif entry.is_file(follow_symlinks=False):
                        entry_path.chmod(BIND_MOUNT_FILE_MODE)
        except OSError as error:
            raise RuntimeError(
                f"bind mount {mount} cannot read {directory}: {type(error).__name__}"
            ) from error


def prepare_bind_mounts(root: Path) -> None:
    """Create and repair bind-mount trees: files 0666, dirs 0777.
    Symlink entries and symlink mount paths are skipped by contract.
    """
    for name in BIND_MOUNTS:
        mount = root / name
        try:
            info = mount.stat(follow_symlinks=False)
        except FileNotFoundError:
            mount.mkdir(parents=True, exist_ok=True)
            info = mount.stat(follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            continue
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(f"bind mount path {mount} is not a directory")
        mount.chmod(BIND_MOUNT_DIR_MODE)
        _repair_bind_mount_entries(mount)
