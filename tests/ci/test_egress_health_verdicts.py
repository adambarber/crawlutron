"""Verdict rows for the egress health window (#2285).

Each row is decided from a canned payload with no Docker and no wall clock, and names the
mutant that must red it -- the four reportable states each get one, "not healthy" got none.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from scripts.walk_primitives import read_file_text
from tests._clocks import advance_clock, arrange_clock
from tests.chokepoint_paths import REPO_ROOT
from tests.ci._egress_health import (
    DeadlineDerivationError,
    DockerSource,
    HealthTiming,
    StackState,
    State,
    classify_serving,
    derive_setup_deadline,
    dump_diagnostics,
    healthcheck_timing,
    merge_compose_layers,
    parse_duration,
    require_verdict,
    resolve_timeout,
    wait_for_verdict,
    with_probe_output,
)
from tests.ci.test_egress_runtime_proof import (
    bounded_pytest_timeout,
    merged_compose_document,
    setup_deadline_seconds,
)

COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
TEST_COMPOSE_FILE = REPO_ROOT / "docker-compose.test.yml"
HEALTHY = StackState(State.UP_HEALTHY)


@dataclass
class _Reply:
    """A canned subprocess reply."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


def _scripted_timer() -> tuple[Callable[[], float], Callable[[float], None]]:
    """A clock from the sanctioned home that advances only when the loop sleeps: no wall clock."""
    state, clock = arrange_clock(start=0.0)
    return clock, lambda seconds: advance_clock(state, seconds)


def _record(**fields: object) -> str:
    """One `docker compose ps --format json` line."""
    return json.dumps(fields)


def _running(**extra: object) -> str:
    """A running crawlutron record, health field included when the row needs one."""
    return _record(Service="crawlutron", State="running", **extra)


def _stack(*records: str) -> _Reply:
    """One whole-stack ps reply."""
    return _Reply(0, "\n".join(records))


INGRESS_OK = _Reply(0, json.dumps({"status": "ok"}))


def test_a_serving_stack_is_up_healthy_and_quiet() -> None:
    """Killer mutant: reporting healthy while the ingress never answered reds this row."""
    verdict = classify_serving(_stack(_running(Health="healthy")), INGRESS_OK)

    assert verdict.state is State.UP_HEALTHY
    assert verdict.detail == ""
    assert verdict.report() == "up_healthy"


def test_a_running_stack_whose_ingress_never_answered_is_still_starting() -> None:
    """Killer mutant: calling a booting stack healthy on docker's word alone reds this row."""
    verdict = classify_serving(_stack(_running(Health="starting")), None)

    assert verdict.state is State.UP_STARTING
    assert "ingress has not answered" in verdict.detail


def test_a_healthy_app_whose_door_never_opened_is_up_unhealthy() -> None:
    """Killer mutant: waiting forever on an app that reports healthy but has no reachable door reds
    this row (the routing defect the fixture exists to catch)."""
    verdict = classify_serving(_stack(_running(Health="healthy")), None)

    assert verdict.state is State.UP_UNHEALTHY
    assert "published no answer" in verdict.detail


def test_a_booting_app_behind_a_closed_door_stays_up_starting() -> None:
    """Killer mutant: the live 2026-12-15 red - calling a booting app unhealthy on one refused poll."""
    refused = _Reply(1, "", "Connection refused")
    verdict = classify_serving(_stack(_running(Health="starting")), refused)

    assert verdict.state is State.UP_STARTING
    assert "Connection refused" in verdict.detail


def test_a_starting_container_stays_quiet_until_the_deadline() -> None:
    """Killer mutant: making up_starting terminal reds this row by returning on poll one."""
    asked: list[str] = []

    def probe() -> StackState:
        asked.append("starting")
        return StackState(State.UP_STARTING, "crawlutron=created")

    clock, sleep = _scripted_timer()
    verdict = wait_for_verdict(probe, deadline_at=10.0, clock=clock, sleep=sleep)

    assert len(asked) > 2, f"a starting stack was not waited on: {asked}"
    assert verdict.state is State.DEADLINE_TOO_SHORT
    assert "10.0s" in verdict.detail


def test_an_unhealthy_container_names_the_probe_output_not_the_deadline() -> None:
    """Killer mutant: folding up_unhealthy into deadline_too_short reds this row."""

    def enrich(state: StackState) -> StackState:
        return with_probe_output(state, "healthcheck: did not answer: Connection refused")

    clock, sleep = _scripted_timer()
    verdict = wait_for_verdict(
        lambda: StackState(State.UP_UNHEALTHY, "crawlutron: health=unhealthy"),
        deadline_at=10.0,
        clock=clock,
        sleep=sleep,
        enrich=enrich,
    )

    assert verdict.state is State.UP_UNHEALTHY
    assert "Connection refused" in verdict.detail
    assert State.DEADLINE_TOO_SHORT.value not in verdict.report()


def test_never_started_and_up_unhealthy_are_different_states_with_different_evidence() -> None:
    """Killer mutant: collapsing "absent" and "unhealthy" into one False reds this row."""
    absent = classify_serving(_stack(_record(Service="crawlutron", State="created")), None)
    unhealthy = classify_serving(_stack(_running(Health="unhealthy")), None)

    assert absent.state is State.NEVER_STARTED
    assert unhealthy.state is State.UP_UNHEALTHY
    assert absent.state is not unhealthy.state
    assert "created" in absent.detail
    assert "health=unhealthy" in unhealthy.detail
    assert absent.report() != unhealthy.report()


@pytest.mark.parametrize(
    "payload",
    ["", _record(Service="crawlutron", State="exited", ExitCode=0)],
    ids=["no-container", "exited-cleanly"],
)
def test_a_stack_that_never_served_is_never_started(payload: str) -> None:
    """Killer mutant: an empty or cleanly exited ps read as `starting` reds this row."""
    verdict = classify_serving(_Reply(0, payload), None)

    assert verdict.state is State.NEVER_STARTED


@pytest.mark.parametrize(
    "fields",
    [
        {"State": "restarting", "ExitCode": 2},
        {"State": "exited", "ExitCode": 3},
        {"State": "dead", "ExitCode": 137},
    ],
    ids=["restarting", "exited", "dead"],
)
def test_a_crash_looped_container_carries_its_exit_code(fields: dict[str, object]) -> None:
    """Killer mutant: naming a crash loop `never_started` reds this row (no exit code)."""
    verdict = classify_serving(_stack(_running(Health="healthy"), _record(Service="origin", **fields)))

    assert verdict.state is State.CRASH_LOOPED
    assert f"exit {fields['ExitCode']}" in verdict.detail
    assert "origin" in verdict.detail


def test_the_failure_line_names_the_state_and_its_evidence() -> None:
    """Killer mutant: a bare "did not become healthy" sentence reds this row."""
    verdict = classify_serving(_stack(_running(Health="unhealthy")), None)

    assert verdict.report().startswith("up_unhealthy: ")
    assert "crawlutron: health=unhealthy" in verdict.report()


def test_a_refusing_proxy_is_up_unhealthy_with_the_proxys_own_evidence() -> None:
    """The fixture's reason to exist: docker says healthy, the door is shut."""
    verdict = classify_serving(_stack(_running(Health="healthy")), _Reply(1, "", "[Errno 61] refused"))

    assert verdict.state is State.UP_UNHEALTHY
    assert "refused" in verdict.detail


@pytest.mark.parametrize(
    ("reply", "said"),
    [
        (_Reply(0, "<html>bad gateway</html>"), "non-JSON"),
        (_Reply(0, json.dumps({"status": "error"})), "status='error'"),
        (_Reply(503, json.dumps({"status": "ok"})), "answered 503"),
    ],
    ids=["non-json", "not-ok", "refused-status"],
)
def test_an_ingress_that_does_not_answer_ok_carries_its_payload(reply: _Reply, said: str) -> None:
    """Killer mutant: accepting any 200 body as healthy reds the not-ok row."""
    verdict = classify_serving(_stack(_running(Health="healthy")), reply)

    assert verdict.state is State.UP_UNHEALTHY
    assert said in verdict.detail


def test_a_ps_failure_names_its_returncode_and_stderr() -> None:
    """Killer mutant: dropping the returncode or stderr from the verdict reds this row."""
    verdict = classify_serving(_Reply(1, "", "no such project: crawlutron-egress-test-abcd"), None)

    assert verdict.state is State.PROBE_FAILED
    assert "ps exited 1" in verdict.detail
    assert "no such project" in verdict.detail


def test_a_probe_that_never_answers_is_never_a_short_deadline() -> None:
    """Killer mutant: resolving a timeout to deadline_too_short despite a failed probe reds this."""
    clock, sleep = _scripted_timer()
    verdict = wait_for_verdict(
        lambda: classify_serving(_Reply(1, "", "permission denied"), None),
        deadline_at=3.0,
        clock=clock,
        sleep=sleep,
    )

    assert verdict.state is State.PROBE_FAILED
    assert "permission denied" in verdict.detail


@pytest.mark.parametrize(
    "payload",
    [
        "{not json",
        '{"Service": "crawlutron"}',
        "[1, 2]",
        '{"Service": "crawlutron"}\nnot json',
    ],
)
def test_a_payload_that_is_not_records_is_probe_unparsable(payload: str) -> None:
    """Killer mutant: an unreadable payload read as "no container" reds this row."""
    verdict = classify_serving(_Reply(0, payload), None)

    assert verdict.state is State.PROBE_UNPARSABLE


def test_the_array_shape_of_ps_json_is_read_as_records() -> None:
    """Killer mutant: reading only one-object-per-line reds this row (older compose prints an array)."""
    payload = json.dumps([{"Service": "crawlutron", "State": "running", "Health": "healthy"}])

    assert classify_serving(_Reply(0, payload), INGRESS_OK).state is State.UP_HEALTHY


def test_a_timeout_with_no_observation_names_the_probe_not_the_deadline() -> None:
    """Killer mutant: treating an empty history as a slow start reds this row."""
    assert resolve_timeout([], 5.0).state is State.PROBE_FAILED


def test_the_setup_window_is_derived_from_the_test_topologys_own_healthcheck() -> None:
    """Killer mutant: reading only the base compose file reds this row (30s interval, 75s window)."""
    timing = healthcheck_timing(merged_compose_document())
    derived = setup_deadline_seconds()

    assert derived == timing.start_period_seconds + 2 * timing.interval_seconds + timing.timeout_seconds
    assert derived < 60, f"the artifact showed the stack still starting at 60s; derived {derived}"


def test_the_test_layer_is_what_tightens_the_healthcheck() -> None:
    """Killer mutant: dropping the test override reds this row (the base interval is 30s)."""
    import yaml

    base = yaml.safe_load(read_file_text(COMPOSE_FILE))

    assert healthcheck_timing(base).interval_seconds == 30.0
    assert healthcheck_timing(merged_compose_document()).interval_seconds < 30.0


def test_a_healthcheck_the_test_clock_cannot_hold_is_refused_at_derivation() -> None:
    """Killer mutant: dropping the ceiling check reds this row by returning 135.0."""
    timing = HealthTiming(interval_seconds=60.0, start_period_seconds=15.0, timeout_seconds=10.0)

    with pytest.raises(DeadlineDerivationError, match="145s.*exceeds"):
        derive_setup_deadline(timing, ceiling_seconds=100.0)


def test_a_service_without_a_healthcheck_is_refused() -> None:
    """Killer mutant: defaulting a missing healthcheck reds this row with a silent 0s window."""
    with pytest.raises(DeadlineDerivationError, match="declares no healthcheck"):
        healthcheck_timing({"services": {"crawlutron": {}}})


def test_the_setup_window_fits_inside_the_pytest_clock(tmp_path: Path) -> None:
    """Killer mutant: reading a timeout that pytest.ini does not declare reds this row."""
    ini = tmp_path / "pytest.ini"
    ini.write_text("[pytest]\ntimeout = 42\n", encoding="utf-8")
    undeclared = tmp_path / "undeclared.ini"
    undeclared.write_text("[pytest]\naddopts = -q\n", encoding="utf-8")

    assert bounded_pytest_timeout(ini) == 42.0
    with pytest.raises(DeadlineDerivationError, match="declares no timeout"):
        bounded_pytest_timeout(undeclared)


@pytest.mark.parametrize(
    ("text", "seconds"), [("30s", 30.0), ("1m30s", 90.0), ("500ms", 0.5), ("2h", 7200.0)]
)
def test_compose_durations_parse_to_seconds(text: str, seconds: float) -> None:
    """Killer mutant: a seconds-only parser reds on `1m30s` here."""
    assert parse_duration(text) == seconds


def test_a_non_duration_is_refused() -> None:
    """Killer mutant: coercing an unparsable duration to zero reds this row."""
    with pytest.raises(DeadlineDerivationError, match="unparsable"):
        parse_duration("half a minute")


def test_a_later_layer_merges_into_the_earlier_one() -> None:
    """Killer mutant: replacing a service wholesale reds this row (the networks vanish)."""
    merged = merge_compose_layers(
        {"services": {"crawlutron": {"networks": ["internal"], "healthcheck": {"interval": "30s"}}}},
        {"services": {"crawlutron": {"healthcheck": {"interval": "5s"}}}},
    )

    services = merged["services"]
    assert isinstance(services, dict), f"services merged away: {merged}"
    service = services["crawlutron"]
    assert isinstance(service, dict), f"the service merged away: {services}"
    assert service["networks"] == ["internal"]
    assert service["healthcheck"] == {"interval": "5s"}


def _diagnosed_source(ps: _Reply, inspect: _Reply, logs: _Reply) -> DockerSource:
    """A canned source that hides every Docker read behind a constant."""
    return DockerSource(ps=lambda: ps, inspect=lambda _name: inspect, logs=lambda: logs)


def _inspect_state(status: str, health: str, probe: str) -> str:
    """One `docker inspect --format {{json .State}}` payload."""
    return json.dumps(
        {"State": {"Status": status, "ExitCode": 1, "Health": {"Status": health, "Log": [{"Output": probe}]}}}
    )


def test_a_failed_wait_dumps_the_state_before_it_raises(tmp_path: Path) -> None:
    """Killer mutant: raising before the dump reds this row (summary.txt never exists)."""
    source = _diagnosed_source(
        ps=_Reply(0, _running(Health="unhealthy")),
        inspect=_Reply(0, _inspect_state("unhealthy", "unhealthy", "healthcheck: Connection refused")),
        logs=_Reply(0, '{"event": "ready"}\n'),
    )
    out_dir = tmp_path / "diag"
    verdict = StackState(State.UP_UNHEALTHY, "crawlutron: health=unhealthy")

    with pytest.raises(AssertionError) as caught:
        require_verdict(verdict, out_dir=out_dir, services=["crawlutron"], source=source)

    assert "up_unhealthy" in str(caught.value)
    assert "Connection refused" in str(caught.value)
    for name in ("ps.json", "inspect-crawlutron.json", "crawlutron.log", "summary.txt", "state.txt"):
        assert (out_dir / name).exists(), f"{name} was not written before the assertion"
    assert read_file_text(out_dir / "state.txt").startswith("the egress stack: ")


def test_the_dump_names_a_crash_loops_exit_code(tmp_path: Path) -> None:
    """Killer mutant: a summary without the exit code reds this row (the reader cannot tell 0 from 137)."""
    source = _diagnosed_source(
        ps=_Reply(0, _record(Service="origin", State="exited", ExitCode=137)),
        inspect=_Reply(0, json.dumps({"State": {"Status": "exited", "ExitCode": 137}})),
        logs=_Reply(0, ""),
    )

    summary = dump_diagnostics(tmp_path / "diag", ["origin"], source)

    assert "origin state=exited" in summary
    assert "exit=137" in summary


def test_the_dump_names_an_absent_container_and_the_log_tail(tmp_path: Path) -> None:
    """Killer mutant: a generic failure sentence reds this row (it names no state)."""
    out_dir = tmp_path / "diag"
    source = _diagnosed_source(
        ps=_Reply(0, ""), inspect=_Reply(1, "", "no such object"), logs=_Reply(0, '{"event": "shutdown"}\n')
    )

    summary = dump_diagnostics(out_dir, ["crawlutron"], source)

    assert "no container exists for the stack" in summary
    assert "no such object" in read_file_text(out_dir / "inspect-crawlutron.json")
    assert "shutdown" in summary


def test_a_healthy_verdict_writes_the_state_file_without_dumping(tmp_path: Path) -> None:
    """Killer mutant: always dumping reds this row by writing ps.json on the happy path."""
    out_dir = tmp_path / "diag"
    source = _diagnosed_source(ps=_Reply(1), inspect=_Reply(1), logs=_Reply(1))

    require_verdict(HEALTHY, out_dir=out_dir, services=["crawlutron"], source=source)

    assert read_file_text(out_dir / "state.txt") == "the egress stack: up_healthy\n"
    assert not (out_dir / "ps.json").exists()


@pytest.mark.parametrize(
    ("ps", "ingress", "probe", "expected", "said"),
    [
        (_Reply(1, "", "no such project"), None, None, State.PROBE_FAILED, "no such project"),
        (_stack(_running(Health="starting")), INGRESS_OK, None, State.UP_HEALTHY, ""),
        (
            _stack(_running(Health="unhealthy")),
            None,
            "Connection refused",
            State.UP_UNHEALTHY,
            "Connection refused",
        ),
    ],
    ids=["probe-failed", "door-serves", "unhealthy-carries-probe"],
)
def test_the_production_wait_names_its_state(
    monkeypatch: pytest.MonkeyPatch,
    ps: _Reply,
    ingress: _Reply | None,
    probe: str | None,
    expected: State,
    said: str,
) -> None:
    """Killer mutant: a bool-returning wait, a health-string gate, or a dropped probe reds a row."""
    from tests.ci import test_egress_runtime_proof as proof

    monkeypatch.setattr(proof, "_docker_compose", lambda *args, **kwargs: ps)
    monkeypatch.setattr(proof, "_ingress_health", lambda *args: ingress)
    if probe is not None:
        monkeypatch.setattr(proof, "_health_probe_output", lambda *args: probe)
    clock, sleep = _scripted_timer()

    state = proof._wait_for_serving("crawlutron-x", 3.0, clock=clock, sleep=sleep)

    assert state.state is expected, state.report()
    assert said in state.detail


def test_every_stack_row_is_pinned_to_one_worker() -> None:
    """Killer mutant: dropping one ``_SERIALIZED`` reds this row (four stacks, one run)."""
    import inspect

    from tests.ci import test_egress_runtime_proof as proof

    unpinned = []
    for name, member in inspect.getmembers(proof, inspect.isfunction):
        if not name.startswith("test_"):
            continue
        taken = inspect.signature(member).parameters
        if not {"egress_stack", "crawled_origin"} & set(taken):
            continue
        if "xdist_group" not in {mark.name for mark in getattr(member, "pytestmark", [])}:
            unpinned.append(name)
    assert unpinned == [], f"these rows build their own stack beside the grouped one: {unpinned}"
