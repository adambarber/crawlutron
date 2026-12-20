"""Smoke one built platform image: HTTP surface, baked knobs, and a real render."""

from __future__ import annotations

import sys
import time

from scripts.browser_render_smoke import MARKER as _RENDER_MARKER
from scripts.release import image_health
from scripts.release._common import IMAGE_NAME as _IMAGE_NAME
from scripts.release._common import _run
from utils.paths import REPO_ROOT

#: Where the render probe lands inside the container: the runtime user's own
#: home, so ``docker cp`` produces a file that user can read and execute.
_RENDER_PROBE_PATH = "/home/appuser/browser_render_smoke.py"


def _smoke_name(platform: str) -> str:
    """The container name used while smoking one platform."""
    return f"{_IMAGE_NAME}-smoke-{platform.rsplit('/', 1)[-1]}"


def _run_container(name: str, image: str) -> None:
    """Start one platform image detached, on the port the host curls."""
    _run(["docker", "rm", "-f", name], capture=True)
    docker_run = _run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            name,
            "-e",
            "CRAWLUTRON_HOST=0.0.0.0",
            "-e",
            "CRAWLUTRON_EGRESS_PROXY_URL=",
            "-p",
            "8765:8765",
            image,
        ],
        capture=True,
    )
    if docker_run.returncode != 0:
        print(f"Docker run failed: {docker_run.stderr}", file=sys.stderr)
        sys.exit(3)


#: Poll spacing for Docker health polling.
_HEALTH_POLL_INTERVAL_SECONDS = 1.0


def _now() -> float:
    """The one clock; tests replace it so no row depends on wall time."""
    return time.monotonic()


def _pause(seconds: float) -> None:
    """The one wait; tests replace it so no row ever sleeps."""
    time.sleep(seconds)


def _load_timing(fail_code: int) -> image_health.HealthTiming:
    """Load the owning Dockerfile's timing, refusing cleanly before any probe spawns."""
    try:
        return image_health.load_health_timing()
    except image_health.HealthBudgetRefusal as exc:
        reason = image_health.refusal_message(
            image_health.HealthRefusalReason.BUDGET_REFUSAL, detail=str(exc)
        )
        print(f"Smoke failed: {reason}", file=sys.stderr)
        sys.exit(fail_code)


def _refuse_inspect(reason: image_health.HealthRefusalReason, detail: str, fail_code: int) -> None:
    """Print one clean inspect refusal line and exit without a traceback."""
    print(
        f"Smoke failed: {image_health.refusal_message(reason, detail=detail)}",
        file=sys.stderr,
    )
    sys.exit(fail_code)


def _fail_container(
    name: str,
    reason: image_health.HealthRefusalReason,
    health: image_health.ContainerHealth,
    timing: image_health.HealthTiming,
    *,
    fail_code: int,
    detail: str = "",
) -> None:
    """Print the distinct triage lines and container logs, then exit with fail_code."""
    message = image_health.refusal_message(reason, health=health)
    print(f"Smoke failed: {message}", file=sys.stderr)
    print(image_health.format_container_health(health, timing), file=sys.stderr)
    if detail:
        print(detail, file=sys.stderr)
    logs = _run(["docker", "logs", name], capture=True)
    print(f"logs: {logs.stdout}", file=sys.stderr)
    sys.exit(fail_code)


def _wait_for_health(name: str, *, fail_code: int = 3) -> int:
    """Wait for host /health while Docker's own healthcheck bounds the budget."""
    timing = _load_timing(fail_code)
    deadline = _now() + timing.budget_seconds
    health_url = "http://127.0.0.1:8765/health"
    while True:
        result = _run(image_health.curl_probe_argv(health_url, timing), capture=True)
        if result.returncode == 0:
            return 0
        inspected = _run(
            ["docker", "inspect", "--format", "{{json .State}}", name],
            capture=True,
        )
        if inspected.returncode != 0:
            _refuse_inspect(
                image_health.HealthRefusalReason.INSPECT_REFUSED,
                image_health.preview_raw(inspected.stderr),
                fail_code,
            )
        try:
            health = image_health.parse_inspect_state(inspected.stdout)
        except image_health.InspectStateRefusal as exc:
            _refuse_inspect(image_health.HealthRefusalReason.INSPECT_MALFORMED, exc.detail, fail_code)
        immediate = image_health.immediate_refusal(health)
        if immediate is not None:
            _fail_container(name, immediate, health, timing, fail_code=fail_code)
        if _now() >= deadline:
            reason = image_health.timeout_refusal(health.phase)
            detail = f"host probe: {image_health.preview_raw(result.stderr.strip())}"
            _fail_container(name, reason, health, timing, fail_code=fail_code, detail=detail)
        _pause(_HEALTH_POLL_INTERVAL_SECONDS)


def _check_ready(*, fail_code: int = 3) -> None:
    """Refuse a container that answers /health but never becomes ready."""
    timing = _load_timing(fail_code)
    ready_result = _run(image_health.curl_probe_argv("http://127.0.0.1:8765/ready", timing), capture=True)
    if ready_result.returncode != 0:
        print("Smoke failed: /ready not accessible", file=sys.stderr)
        sys.exit(fail_code)


def _exec_python_probe(name: str, probe: str) -> tuple[int, str, str]:
    """Run a Python probe inside the container and return (exit_code, stdout, stderr)."""
    result = _run(
        [
            "docker",
            "exec",
            name,
            "/app/.venv/bin/python",
            "-c",
            probe,
        ],
        capture=True,
        timeout=None,
    )
    return result.returncode, result.stdout, result.stderr


def _check_baked_version(name: str, native_version: str) -> None:
    """The image must report the release version, not the core member's."""
    code, out, err = _exec_python_probe(
        name,
        "from importlib.metadata import version; print(version('crawlutron'))",
    )
    if code != 0:
        print(f"Smoke failed: could not bake version: {err}", file=sys.stderr)
        sys.exit(3)

    baked_version = out.strip()
    if baked_version != native_version:
        msg = f"Smoke failed: version mismatch: baked={baked_version}, expected={native_version}"
        print(msg, file=sys.stderr)
        sys.exit(3)


def _check_baked_proxy(name: str) -> None:
    """Verify the in-process loopback proxy starts and accepts a TCP connection."""
    probe = (
        "from crawlutron.config.settings_cache import get_cached_settings;"
        "from crawlutron.transport.egress_proxy_runtime import egress_proxy_url;"
        "from safe_url import HostPolicy;"
        "import socket;"
        "settings = get_cached_settings();"
        "assert settings.egress_proxy_url == '', "
        "f'Expected empty egress_proxy_url, got {settings.egress_proxy_url}';"
        "policy = HostPolicy.from_settings(settings);"
        "url = egress_proxy_url(policy=policy, settings=settings);"
        "assert url.startswith('http://127.0.0.1:'), "
        "f'Proxy URL not loopback: {url}';"
        "port = int(url.split(':')[-1]);"
        "s = socket.create_connection(('127.0.0.1', port), timeout=2);"
        "s.close();"
        "print(url)"
    )
    code, out, err = _exec_python_probe(name, probe)
    if code != 0:
        print(f"Smoke failed: baked proxy check failed: {err}", file=sys.stderr)
        if out:
            print(f"stdout: {out}", file=sys.stderr)
        sys.exit(3)


def _stage_render_probe(name: str) -> str:
    """Copy the render probe into the container; the image ships no scripts tree."""
    staged = _run(
        [
            "docker",
            "cp",
            str(REPO_ROOT / "scripts" / "browser_render_smoke.py"),
            f"{name}:{_RENDER_PROBE_PATH}",
        ],
        capture=True,
    )
    if staged.returncode != 0:
        print(f"Smoke failed: could not stage the render probe: {staged.stderr}", file=sys.stderr)
        sys.exit(3)
    return _RENDER_PROBE_PATH


def _check_browser_render(name: str) -> None:
    """Launch the bundled browser as the runtime user and render one page.

    The verdict is the probe's marker in stdout, never the exit code alone: a
    crashed launch and a successful render both finish non-zero-free otherwise.
    """
    probe = _stage_render_probe(name)
    result = _run(["docker", "exec", name, "/app/.venv/bin/python", probe], capture=True, timeout=None)
    if result.returncode != 0 or _RENDER_MARKER not in result.stdout:
        print(
            f"Smoke failed: the bundled browser did not render a page: {result.stderr}",
            file=sys.stderr,
        )
        if result.stdout:
            print(f"stdout: {result.stdout}", file=sys.stderr)
        sys.exit(3)


def _smoke_image(name: str, image: str, native_version: str, *, fail_code: int = 3) -> None:
    """Every runtime check for one platform image, in cheapest-first order."""
    _run_container(name, image)
    _wait_for_health(name, fail_code=fail_code)
    _check_ready(fail_code=fail_code)
    _check_baked_version(name, native_version)
    _check_baked_proxy(name)
    _check_browser_render(name)
