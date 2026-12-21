"""Runtime proof for default-deny egress topology (app internal, proxy dual-homed, origin egress-only)."""

from __future__ import annotations

import ast
import configparser
import inspect
import json
import os
import subprocess
import time
import uuid
from collections.abc import Callable
from math import inf, isfinite
from pathlib import Path

import pytest
import yaml

from scripts import battery_lock
from scripts.walk_primitives import read_file_text
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT
from tests.ci._egress_crawl import (
    CrawlArtifact,
    HTTPResult,
    crawl_via_api,
    extract_crawl_artifact,
    http_request,
    poll_crawl_result,
    validate_rest_contract,
)
from tests.ci._egress_health import (
    DeadlineDerivationError,
    DockerSource,
    StackState,
    derive_setup_deadline,
    healthcheck_timing,
    merge_compose_layers,
    require_verdict,
    serving_wait,
    with_probe_output,
)
from tests.ci._egress_lock import STACK_LOCK_WAIT_SECONDS, refuse_held_stack, stack_lock_path
from tests.ci._egress_mounts import stack_mount_env

COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
TEST_COMPOSE_FILE = REPO_ROOT / "docker-compose.test.yml"

# Total window for the crawl after the stack is up.
TOTAL_DEADLINE_SECONDS = 90
# Seconds of the pytest clock reserved for image build and `up` before the setup window.
SETUP_RESERVE_SECONDS = 20
# The readiness probe is one request per poll: it must not eat the setup window.
INGRESS_PROBE_TIMEOUT_SECONDS = 2
# The ingress port the topology publishes on host loopback.
INGRESS_SERVICE_PORT = "8765/tcp"

_STACK_SERVICES = ("crawlutron", "egress-proxy", "api-ingress", "origin")
DIAGNOSTICS_DIR = REPO_ROOT / "tmp" / "egress-diagnostics"


def bounded_pytest_timeout(ini_path: Path | None = None) -> float:
    """The global pytest timeout the module must fit inside, read from the declared config."""
    path = ini_path or REPO_ROOT / "pytest.ini"

    class _CaseSensitiveParser(configparser.ConfigParser):
        """Config parser preserving the exact option spelling."""

        def optionxform(self, optionstr: str) -> str:
            return optionstr

    parser = _CaseSensitiveParser(interpolation=None, default_section="\0no-default", strict=True)
    try:
        parser.read_string(read_file_text(path), source=str(path))
    except configparser.Error as error:
        raise DeadlineDerivationError(f"{path}: {error}") from error
    if (raw := parser.get("pytest", "timeout", fallback=None)) is None:
        raise DeadlineDerivationError(f"{path} declares no timeout")
    if not (raw.isascii() and raw.isdigit()):
        raise DeadlineDerivationError(f"timeout {raw!r} is not an unsigned whole number of seconds")
    try:
        seconds = float(int(raw))
    except (OverflowError, ValueError):
        seconds = inf
    if not isfinite(seconds):
        raise DeadlineDerivationError(f"timeout {raw!r} is not finite")
    return seconds


def merged_compose_document(
    base_path: Path = COMPOSE_FILE, override_path: Path = TEST_COMPOSE_FILE
) -> dict[str, object]:
    """The document the fixture's own `-f base -f test` argv resolves to."""
    base = yaml.safe_load(read_file_text(base_path))
    override = yaml.safe_load(read_file_text(override_path))
    assert isinstance(base, dict) and isinstance(override, dict), "compose layers must be mappings"
    return merge_compose_layers(base, override)


def setup_deadline_seconds() -> float:
    """The setup window, derived from the TEST topology's own healthcheck schedule.

    Read from the merged document rather than a literal: the base 30s interval is right for
    production and wrong for a test that owns a 120s clock, so the override is the authority.
    """
    ceiling = bounded_pytest_timeout() - SETUP_RESERVE_SECONDS
    return derive_setup_deadline(healthcheck_timing(merged_compose_document()), ceiling_seconds=ceiling)


def _docker_compose_base_argv(project_name: str) -> list[str]:
    """Base docker compose argv for the test project (main + test override)."""
    return ["docker", "compose", "-p", project_name, "-f", str(COMPOSE_FILE), "-f", str(TEST_COMPOSE_FILE)]


def _docker_compose(project_name: str, cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    """Run docker compose with the main file and test override, scoped to project."""
    base_cmd = _docker_compose_base_argv(project_name)
    return run_cmd(base_cmd + cmd, **kwargs)


def _compose_ps_all(project_name: str) -> subprocess.CompletedProcess[str]:
    """One project-scoped ps read; ``--all`` makes an exited container visible as a state."""
    return _docker_compose(project_name, ["ps", "--all", "--format", "json"])


def _get_container_name(project_name: str, service_name: str) -> str:
    """Get the actual container name for a service in the project."""
    result = _docker_compose(project_name, ["ps", "--all", "--format", "json", service_name])
    if result.returncode == 0 and result.stdout.strip():
        for line in result.stdout.strip().split("\n"):
            try:
                info = json.loads(line)
                return str(info.get("Name", ""))
            except json.JSONDecodeError:
                pass
    return ""


def _published_port_or_zero(project_name: str, service_name: str) -> int:
    """The loopback host port a service publishes, or 0 while there is none to read yet."""
    container = _get_container_name(project_name, service_name)
    if not container:
        return 0
    result = run_cmd(["docker", "inspect", container, "--format", "{{json .NetworkSettings.Ports}}"])
    if result.returncode != 0 or not result.stdout.strip():
        return 0
    try:
        ports = json.loads(result.stdout)
        bindings = ports.get(INGRESS_SERVICE_PORT) if isinstance(ports, dict) else None
    except json.JSONDecodeError:
        return 0
    if not bindings:
        return 0
    return int(bindings[0].get("HostPort", "0") or 0)


def _host_port_for(project_name: str, service_name: str) -> int:
    """Read the loopback host port published by a service's container."""
    container = _get_container_name(project_name, service_name)
    result = run_cmd(["docker", "inspect", container, "--format", "{{json .NetworkSettings.Ports}}"])
    assert result.returncode == 0, f"Failed to inspect {service_name}: {result.stderr}"
    ports = json.loads(result.stdout.strip())
    bindings = ports.get(INGRESS_SERVICE_PORT)
    assert bindings and len(bindings) == 1, f"Expected one {INGRESS_SERVICE_PORT} binding, got: {ports}"
    binding = bindings[0]
    assert binding.get("HostIp") == "127.0.0.1", f"Expected loopback bind, got: {binding}"
    host_port = int(binding.get("HostPort", "0"))
    assert host_port > 0, f"Expected a nonzero assigned host port, got: {binding}"
    return host_port


def _ingress_health(project_name: str) -> HTTPResult | None:
    """One bounded /health request through the ingress, or None before its port exists."""
    host_port = _published_port_or_zero(project_name, "api-ingress")
    if host_port <= 0:
        return None
    return http_request(host_port, "/health", timeout=INGRESS_PROBE_TIMEOUT_SECONDS)


def _health_probe_output(project_name: str, service_name: str) -> str:
    """The last health probe's own words: the discriminator a bare Health string hides."""
    container = _get_container_name(project_name, service_name)
    if not container:
        return ""
    result = run_cmd(["docker", "inspect", container, "--format", "{{json .State}}"])
    if result.returncode != 0:
        return result.stderr.strip()
    try:
        health = json.loads(result.stdout).get("Health") or {}
    except json.JSONDecodeError:
        return result.stdout.strip()
    log = health.get("Log") if isinstance(health, dict) else None
    return str(log[-1].get("Output", "")) if isinstance(log, list) and log else ""


def _wait_for_serving(
    project_name: str,
    deadline: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> StackState:
    """Wait until the ingress serves the app; name the state when it does not.

    The ingress answer is the routing claim itself, so it decides "healthy". Container state
    contributes only the failure vocabulary (never started, crash loop, unhealthy probe).
    """
    return serving_wait(
        lambda: _compose_ps_all(project_name),
        lambda: _ingress_health(project_name),
        deadline_at=deadline,
        clock=clock,
        sleep=sleep,
        enrich=lambda state: with_probe_output(state, _health_probe_output(project_name, "crawlutron")),
    )


def _inspect_state_of(container: str) -> subprocess.CompletedProcess[str]:
    """One container's `docker inspect` State document, as JSON."""
    return run_cmd(["docker", "inspect", container, "--format", "{{json .State}}"])


def _diagnostics_source(project_name: str) -> DockerSource:
    """The live reads a failure dump makes, one callable per file it writes."""
    return DockerSource(
        ps=lambda: _compose_ps_all(project_name),
        inspect=_inspect_state_of,
        logs=lambda: _docker_compose(project_name, ["logs", "--no-color", "crawlutron"]),
    )


def test_egress_stack_build_does_not_force_builder_backend() -> None:
    """Runtime proof must use the supported BuildKit default, never a forced builder backend.

    A forced legacy backend failed live with a credential error; the default builds from cache.
    """
    tree = ast.parse(inspect.getsource(egress_stack))
    offending = [
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value == "DOCKER_BUILDKIT"
    ]
    assert not offending, f"egress_stack must not force a builder backend (lines {offending})"


def test_extract_crawl_artifact_parses_observed_plain_text_contract() -> None:
    """Production returns the origin body as plain key: value lines in result.text."""
    observed_text = "\n".join(
        [
            "success_marker: CRAWLUTRON_EGRESS_PROOF_2624e4daba214411",
            "host_header: origin",
            "path: /",
            "",
        ]
    )
    status_data: dict[str, object] = {
        "request_id": "crawl_observed_contract",
        "results": [
            {
                "original_url": "http://origin:80/",
                "markdown": None,
                "html": None,
                "text": observed_text,
            }
        ],
    }

    artifact = extract_crawl_artifact(status_data)

    assert artifact.success_marker == "CRAWLUTRON_EGRESS_PROOF_2624e4daba214411"
    assert artifact.host_header == "origin"
    assert artifact.result_url == "http://origin:80/"


@pytest.fixture(scope="module")
def egress_stack(tmp_path_factory):
    """Bring up the egress topology stack, holding the one stack lock while it is up.

    The lock is the serialization: a scheduler group cannot pin these rows on pytest 9 + xdist 3.
    """
    lock_path = stack_lock_path()
    project_name = f"crawlutron-egress-test-{uuid.uuid4().hex[:8]}"
    mount_root = tmp_path_factory.mktemp("egress-bind-mounts")
    # Scratch mounts keep repo cache/logs absent; files 0666/dirs 0777 admit the non-root app (#2347).
    env = stack_mount_env(mount_root, os.environ)
    lock_fd = battery_lock.acquire_exclusive_lock(lock_path, STACK_LOCK_WAIT_SECONDS)
    if lock_fd is None:
        raise refuse_held_stack(lock_path)
    try:
        setup_seconds = setup_deadline_seconds()
        out_dir = DIAGNOSTICS_DIR / project_name
        # Written before the build so the artifact is non-empty on every run: an upload
        # that may carry nothing cannot refuse a green lie about the stack (#2285).
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "state.txt").write_text("the egress stack: setup started\n", encoding="utf-8")
        source = _diagnostics_source(project_name)

        # Build images (uses cached base images by default)
        print("Building egress test images...")
        build_cmd = ["build", "crawlutron", "egress-proxy", "api-ingress"]
        build_result = _docker_compose(project_name, build_cmd, capture=False, env=env)
        assert build_result.returncode == 0, "Failed to build images"

        # Bring up the stack with --pull missing on the up command only: the app images
        # are local builds, while the pinned origin fixture image may need fetching.
        print(f"Bringing up egress topology stack (setup window {setup_seconds:.0f}s)...")
        up_result = _docker_compose(project_name, ["up", "-d", "--pull", "missing"], capture=False, env=env)
        assert up_result.returncode == 0, "Failed to bring up stack"

        # One derived deadline for the whole stack, so a slow service exhausts it once.
        setup_deadline = time.monotonic() + setup_seconds

        print("Waiting for the ingress to serve the app...")
        state = _wait_for_serving(project_name, setup_deadline)
        # The failure line names the state and carries the evidence; "did not become
        # healthy" told a reader nothing about which of four things went wrong.
        require_verdict(state, out_dir=out_dir, services=_STACK_SERVICES, source=source)
        yield project_name
    finally:
        try:
            # Teardown - always clean up with bounded wait
            print("Tearing down egress topology stack...")
            down_result = _docker_compose(
                project_name, ["down", "-v", "--remove-orphans"], capture=False, env=env
            )
            # Don't assert on teardown - best effort cleanup
            if down_result.returncode != 0:
                print(f"Teardown warning: down returned {down_result.returncode}: {down_result.stderr}")
        finally:
            # The lock is released even if teardown itself raises.
            os.close(lock_fd)


@pytest.fixture(scope="module")
def crawled_origin(egress_stack) -> CrawlArtifact:
    """Drive the real production POST /v1/crawl and bounded GET /v1/crawl/{id} polling once.
    Returns a single CrawlArtifact that both success tests assert different properties of.
    """
    project_name = egress_stack
    host_port = _host_port_for(project_name, "api-ingress")
    deadline = time.monotonic() + TOTAL_DEADLINE_SECONDS

    # Submit crawl job via production API
    result = crawl_via_api(host_port, "http://origin:80/")
    assert result.returncode == 0, f"Crawl API call failed: {result.stderr}"

    try:
        response_data = json.loads(result.stdout.strip())
    except json.JSONDecodeError as e:
        raise AssertionError(f"Invalid JSON response from crawl API: {result.stdout[:200]}") from e

    validate_rest_contract(response_data)
    request_id = response_data["request_id"]
    print(f"Crawl request submitted: {request_id}")

    # Poll for job completion with bounded monotonic deadline
    status_data = poll_crawl_result(host_port, request_id, deadline)
    assert status_data is not None, f"Crawl job did not complete within {TOTAL_DEADLINE_SECONDS}s deadline"

    # Validate the returned request_id matches submission
    assert status_data["request_id"] == request_id, (
        f"Returned request_id {status_data['request_id']} does not match submitted {request_id}"
    )

    # Extract and validate the crawl artifact
    artifact = extract_crawl_artifact(status_data)
    print(f"Crawl completed: request_id={artifact.request_id}, url={artifact.result_url}")
    print(f"Success marker: {artifact.success_marker}")
    print(f"Host header observed by origin: {artifact.host_header}")

    return artifact


@pytest.mark.slow
def test_direct_app_to_origin_fails(egress_stack) -> None:
    """Direct app→origin must fail (no direct network path)."""
    project_name = egress_stack
    app_container = _get_container_name(project_name, "crawlutron")
    # Try to reach origin directly from crawlutron container
    # The origin is on the egress network only, app is on internal only
    result = run_cmd(["docker", "exec", "-i", app_container, "curl", "--max-time", "5", "http://origin:80/"])
    # Should fail - no direct network path
    assert result.returncode != 0, f"Direct app→origin should fail but got: {result.stdout}"
    print(f"Direct app→origin correctly failed (exit code: {result.returncode})")


@pytest.mark.slow
def test_app_via_proxy_to_origin_succeeds(crawled_origin: CrawlArtifact) -> None:
    """App→proxy→origin succeeds using production proxy configuration via crawl API.
    Asserts: isolated origin content reached through the proxy (success marker present).
    """
    # The success marker proves isolated origin content was reached through the proxy
    assert "CRAWLUTRON_EGRESS_PROOF_" in crawled_origin.success_marker, (
        f"Expected success marker not found: {crawled_origin.success_marker}"
    )
    # The result URL should be the logical origin URL
    assert crawled_origin.result_url == "http://origin:80/", (
        f"Unexpected result URL: {crawled_origin.result_url}"
    )
    print("SUCCESS: App→proxy→origin works via production crawl API")
    print("App→proxy→origin correctly succeeded via production crawl API")


@pytest.mark.slow
def test_logical_host_header_preserved(crawled_origin: CrawlArtifact) -> None:
    """Logical URL/Host identity preserved through proxy via production crawl API.
    Asserts: the origin-observed Host header matches the logical hostname.
    """
    # The origin fixture echoes the Host header it received
    # The logical hostname for "http://origin:80/" is "origin" (default port 80 omitted)
    expected_host = "origin"
    assert crawled_origin.host_header == expected_host, (
        f"Host header not preserved: expected '{expected_host}', got '{crawled_origin.host_header}'"
    )
    # The result URL should be the logical origin URL
    assert crawled_origin.result_url == "http://origin:80/", (
        f"Logical URL not preserved: got {crawled_origin.result_url}"
    )
    print("SUCCESS: Logical URL/Host identity intact via production crawl API")
    print("Logical URL/pinning correctly intact via production crawl API")


@pytest.mark.slow
def test_loopback_only_published_port(egress_stack) -> None:
    """Only the ingress relay publishes a loopback host port; the app publishes none."""
    project_name = egress_stack
    app_container = _get_container_name(project_name, "crawlutron")
    app_ports = run_cmd(["docker", "inspect", app_container, "--format", "{{json .NetworkSettings.Ports}}"])
    assert app_ports.returncode == 0
    published = json.loads(app_ports.stdout.strip())
    assert all(value is None for value in published.values()), (
        f"The app must not publish ports; got: {published}"
    )
    host_port = _host_port_for(project_name, "api-ingress")
    print(f"API ingress correctly publishes loopback port on 127.0.0.1:{host_port}")


@pytest.mark.slow
def test_host_loopback_health_via_ingress(egress_stack) -> None:
    """A real host loopback GET reaches the internal app through the relay."""
    host_port = _host_port_for(egress_stack, "api-ingress")
    result = http_request(host_port, "/health")
    assert result.returncode == 0, f"Host loopback /health failed: {result.stderr}"
    payload = json.loads(result.stdout)
    assert payload.get("status") == "ok", f"Unexpected /health payload: {payload}"
    print(f"Host loopback health via ingress OK on 127.0.0.1:{host_port}")


@pytest.mark.slow
def test_compose_config_parses(egress_stack) -> None:
    """Contract test: the generated Compose argv parses through `config --quiet`."""
    project_name = egress_stack
    # Use the base argv (without --pull) and verify config parses
    base_argv = _docker_compose_base_argv(project_name)
    result = run_cmd(base_argv + ["config", "--quiet"])
    assert result.returncode == 0, f"Compose config failed: {result.stderr}"
    print("Compose config parses successfully")


def _assert_network_internal(net_name: str, expected: str, message: str) -> None:
    result = run_cmd(["docker", "network", "inspect", net_name, "--format", "{{.Internal}}"])
    assert result.returncode == 0
    assert result.stdout.strip() == expected, message


@pytest.mark.slow
def test_network_topology(egress_stack) -> None:
    """Verify network topology: app internal only, proxy dual-homed, origin egress only."""
    project_name = egress_stack
    for name, expected_networks in [
        ("crawlutron", ["internal"]),
        ("egress-proxy", ["internal", "egress"]),
        ("api-ingress", ["internal", "ingress"]),
        ("origin", ["egress"]),
    ]:
        qualified = [f"{project_name}_{net}" for net in expected_networks]
        container_name = _get_container_name(project_name, name)
        fmt = "{{json .NetworkSettings.Networks}}"
        result = run_cmd(["docker", "inspect", container_name, "--format", fmt])
        assert result.returncode == 0, f"Failed to inspect {name}"
        networks = json.loads(result.stdout.strip())
        actual_networks = sorted(networks.keys())
        assert actual_networks == sorted(qualified), (
            f"{name}: expected networks {qualified}, got {actual_networks}"
        )
        print(f"{name}: correctly on networks {actual_networks}")

    # Verify internal network is internal-only
    _assert_network_internal(f"{project_name}_internal", "true", "internal network must be internal-only")
    print("internal network correctly marked as internal-only")

    # Verify egress network is NOT internal-only
    _assert_network_internal(f"{project_name}_egress", "false", "egress network must allow external access")
    print("egress network correctly allows external access")

    # Ingress is an ordinary bridge: only the relay attaches, never the app.
    _assert_network_internal(f"{project_name}_ingress", "false", "ingress network must allocate a host port")
    print("ingress network correctly allows loopback host port allocation")
