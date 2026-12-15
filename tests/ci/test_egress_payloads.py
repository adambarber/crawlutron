"""Verdicts on the real four-service ``ps`` payload (#2285).

The payload is a literal: ``origin`` declares no healthcheck, so compose prints ``"Health": ""``
for it, and that empty string must be an absence of a claim rather than an unhealthy report.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence

from tests.ci._egress_health import StackState, State, classify_serving, with_probe_output

# docker compose -p egressprobe -f docker-compose.yml -f docker-compose.test.yml ps --all --format json
# captured 2026-12-15: Service/State/Health/ExitCode verbatim, labels/mounts/image/command/ports dropped.
_STACK: list[dict[str, object]] = [
    {"Service": "api-ingress", "State": "running", "Health": "healthy", "ExitCode": 0},
    {"Service": "crawlutron", "State": "running", "Health": "healthy", "ExitCode": 0},
    {"Service": "egress-proxy", "State": "running", "Health": "healthy", "ExitCode": 0},
    {"Service": "origin", "State": "running", "Health": "", "ExitCode": 0},
]
_REFUSAL = "curl: (7) Failed to connect to 127.0.0.1 port 32777: Connection refused"


def _ps_output(records: Sequence[Mapping[str, object]]) -> str:
    """The newline-delimited JSON one ``ps --format json`` prints for these records."""
    return "\n".join(json.dumps(dict(record)) for record in records)


def _reply(returncode: int, stdout: str, stderr: str = "") -> subprocess.CompletedProcess[str]:
    """A real completed-process object for one canned ``ps`` or ``curl`` answer."""
    return subprocess.CompletedProcess(["docker"], returncode, stdout, stderr)


def _refused() -> subprocess.CompletedProcess[str]:
    """The ingress answering with a refused connection."""
    return _reply(7, "", _REFUSAL)


def _open() -> subprocess.CompletedProcess[str]:
    """The ingress answering that the app serves."""
    return _reply(0, json.dumps({"status": "ok"}))


def test_a_refused_ingress_on_the_real_payload_is_up_unhealthy_with_the_doors_words() -> None:
    """Killer mutant: counting ``Health: ""`` as not-healthy reds this row (up_starting instead)."""
    verdict = classify_serving(_reply(0, _ps_output(_STACK)), _refused())

    assert verdict.state is State.UP_UNHEALTHY
    assert "Connection refused" in verdict.detail


def test_the_real_payload_behind_an_answering_ingress_is_up_healthy() -> None:
    """Killer mutant: a health-string gate that refuses the stack reds this row."""
    assert classify_serving(_reply(0, _ps_output(_STACK)), _open()).state is State.UP_HEALTHY


def test_a_stack_that_declares_no_healthcheck_is_judged_by_its_door() -> None:
    """Killer mutant: requiring a health declaration reds the first leg (the door already answered)."""
    silent = [{**record, "Health": ""} for record in _STACK]

    assert classify_serving(_reply(0, _ps_output(silent)), _open()).state is State.UP_HEALTHY
    # No service claims health, so a shut door is unproven rather than a wiring defect.
    assert classify_serving(_reply(0, _ps_output(silent)), _refused()).state is State.UP_STARTING


def test_probe_output_is_appended_to_the_door_evidence() -> None:
    """Killer mutant: enrichment that replaces the detail reds this row (the door's words vanish)."""
    door = StackState(State.UP_UNHEALTHY, "curl: (7) Failed to connect to 127.0.0.1")

    both = with_probe_output(door, "healthcheck: did not answer\n")
    alone = with_probe_output(StackState(State.UP_UNHEALTHY), "healthcheck: did not answer")
    silent = with_probe_output(door, "")
    bare = with_probe_output(StackState(State.UP_UNHEALTHY), "")

    assert both.detail == "curl: (7) Failed to connect to 127.0.0.1; healthcheck: did not answer"
    assert alone.detail == "healthcheck: did not answer"
    assert silent.detail == "curl: (7) Failed to connect to 127.0.0.1"
    assert bare.detail == "<inspect reported no probe output>"
