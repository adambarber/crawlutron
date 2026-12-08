"""``crawlutron up``: start the crawl service in Docker, or natively.

Explicit image/tag (never latest); health curl bounded so a hung connect
cannot outlive --health-timeout; the native door starts the real service.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

from crawlutron.console import Flag, console_parser
from crawlutron.deployment_docker import run_docker
from crawlutron.deployment_errors import (
    DockerBinaryMissing,
    DockerBuildContextMissing,
    DockerCommandTimeout,
    DockerDaemonUnreachable,
    DockerStartError,
    ImageMissing,
    MalformedBaseUrl,
    NativePortBusy,
    ServiceEntrypointMissing,
)
from safe_url.address_class import is_loopback_bind

__all__ = [
    "DEFAULT_IMAGE",
    "DEFAULT_BASE_URL",
    "DEFAULT_HEALTH_TIMEOUT",
    "DEFAULT_POLL_INTERVAL",
    "EXIT_SUCCESS",
    "EXIT_USAGE",
    "EXIT_SERVER_OR_TRANSPORT",
    "run_up",
]

DEFAULT_IMAGE = "ghcr.io/adambarber/crawlutron"
#: The port the service listens on inside its container, and the default host port.
_SERVICE_PORT = 8765
DEFAULT_BASE_URL = f"http://127.0.0.1:{_SERVICE_PORT}"
DEFAULT_HEALTH_TIMEOUT = 30.0
DEFAULT_POLL_INTERVAL = 1.0

EXIT_SUCCESS = 0
EXIT_USAGE = 2
EXIT_SERVER_OR_TRANSPORT = 3

#: Max seconds one curl /health attempt may spend; bounded by remaining time.
_CURL_MAX_TIME = 2.0

#: Wall budget for one docker command; a hang is a defect, never a wait.
_RUN_TIMEOUT_SECONDS = 600.0

#: ``crawlutron up``'s flags: the one console door, so this is data, not a second builder.
_UP_FLAGS: tuple[Flag, ...] = (
    Flag("--image", help="Image name (default %(default)s).", default=DEFAULT_IMAGE),
    Flag("--tag", help="Image tag (required in docker mode; never 'latest')."),
    Flag("--yes", help="Skip pull confirmation (non-interactive).", switch=True),
    Flag("--pull", help="Pull before start (implies --yes).", switch=True),
    Flag("--no-docker", help="Start the service natively without Docker.", switch=True),
    Flag("--build", help="Build the local image (apps/service/Dockerfile) instead of pulling.", switch=True),
    Flag("--base-url", help="Health-check base URL.", default=DEFAULT_BASE_URL),
    Flag("--no-wait-for-health", help="Start detached and return without waiting for /health.", switch=True),
    Flag(
        "--health-timeout",
        help="Seconds to wait for /health (default %(default)s).",
        default=DEFAULT_HEALTH_TIMEOUT,
        value_type=float,
    ),
)


class _StartedProc(Protocol):
    """The one liveness door run_up reads off a spawned service process."""

    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...


def _default_run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """Run one docker/curl command under an explicit budget, naming a timeout."""
    try:
        return subprocess.run(argv, capture_output=True, text=True, check=False, timeout=_RUN_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as error:
        raise DockerCommandTimeout(f"{' '.join(argv)} timed out after {_RUN_TIMEOUT_SECONDS:g}s") from error


def _default_spawn(argv: list[str]) -> _StartedProc:
    """Detach the native service from the console; its logs go to the void."""
    return subprocess.Popen(
        argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
    )


def _spawn_or_fail(
    argv: list[str],
    spawn: Callable[[list[str]], _StartedProc],
) -> _StartedProc:
    """Spawn the native service, naming an execution failure instead of a traceback."""
    try:
        return spawn(argv)
    except OSError as error:
        raise DockerStartError(f"cannot start {argv[0]}: {error}") from error


def _without_userinfo(base_url: str) -> str:
    """The URL with any userinfo removed, so a refusal never echoes a credential."""
    if "://" in base_url:
        scheme, _, rest = base_url.partition("://")
        head = f"{scheme}://"
    else:
        head = "//" if base_url.startswith("//") else ""
        rest = base_url.removeprefix("//")
    authority, slash, tail = rest.partition("/")
    if "@" in authority:
        authority = authority.rsplit("@", 1)[1]
    return f"{head}{authority}{slash}{tail}"


def _host_port(base_url: str) -> int:
    """Extract the host port from a base URL like ``http://127.0.0.1:8765``.

    Falls back to the default port when none is present, so a URL without an
    explicit port still publishes the standard host port.
    """
    try:
        port = urlparse(base_url).port
    except ValueError as exc:
        raise MalformedBaseUrl(f"malformed base URL {_without_userinfo(base_url)!r}: {exc}") from exc
    return port if port is not None else _SERVICE_PORT


def _base_origin(base_url: str, host_port: int) -> str:
    """The origin this CLI dials: published port kept, credential and path dropped."""
    parsed = urlparse(base_url)
    host = parsed.hostname or "127.0.0.1"
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port if parsed.port is not None else host_port
    return f"{parsed.scheme or 'http'}://{host}:{port}"


def _probe_health(
    url: str,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]],
    max_time: float = _CURL_MAX_TIME,
) -> int:
    """One bounded curl /health attempt; a missing curl is a typed start failure."""
    try:
        return run(["curl", "--max-time", str(max_time), "-fsS", url]).returncode
    except OSError as error:
        raise DockerStartError(f"curl is not on PATH ({error}); cannot probe {url}") from error


def _wait_for_health(
    base_url: str,
    health_timeout: float,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]],
    poll: Callable[[], int | None] | None = None,
) -> bool:
    """Poll /health with bounded curls; a dead native child aborts the wait at once.

    Each attempt carries ``--max-time`` bounded by the remaining health budget
    so a single hung connect cannot outlive ``--health-timeout``.
    """
    deadline = time.monotonic() + health_timeout
    while time.monotonic() < deadline:
        if poll is not None:
            exit_code = poll()
            if exit_code is not None:
                raise DockerStartError(
                    f"native service exited while waiting for {base_url}/health (exit {exit_code})"
                )
        remaining = deadline - time.monotonic()
        if _probe_health(base_url + "/health", run, min(_CURL_MAX_TIME, remaining)) == 0:
            return True
        time.sleep(DEFAULT_POLL_INTERVAL)
    return False


def _run_native(
    args: argparse.Namespace,
    host_port: int,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]],
    spawn: Callable[[list[str]], _StartedProc],
) -> int:
    """Start the service natively through the ``crawlutron-service`` entrypoint."""
    entrypoint = shutil.which("crawlutron-service")
    if entrypoint is None:
        raise ServiceEntrypointMissing(
            "crawlutron-service is not on PATH; install the crawlutron-api package "
            "(uv sync) or install Docker"
        )
    probe = _probe_health(args.base_url + "/health", run)
    if probe == 0:
        raise NativePortBusy(f"native start refused: {args.base_url}/health already answers")
    host = urlparse(args.base_url).hostname or "127.0.0.1"
    if not is_loopback_bind(host):
        sys.stderr.write(f"warning: binding the service to non-loopback host {host!r}\n")
    native_argv = [entrypoint, "--host", host, "--port", str(host_port)]
    sys.stdout.write(f"starting service natively: {' '.join(native_argv)}\n")
    proc = _spawn_or_fail(native_argv, spawn)
    started = False
    try:
        if args.no_wait_for_health:
            started = True
            return EXIT_SUCCESS
        if not _wait_for_health(args.base_url, args.health_timeout, run, proc.poll):
            raise DockerStartError(f"service at {args.base_url} did not become healthy")
        exit_code = proc.poll()
        if exit_code is not None:
            raise DockerStartError(f"native service exited after answering /health (exit {exit_code})")
        started = True
        sys.stdout.write("service up and healthy\n")
        return EXIT_SUCCESS
    finally:
        if not started:
            proc.terminate()


def _invalid_up_argv(args: argparse.Namespace, docker_bin: str | None) -> int | None:
    """Docker-mode flag refusals, in precedence order; None means proceed."""
    if args.build and args.no_docker:
        sys.stderr.write("--build is a docker operation; drop --no-docker\n")
        return EXIT_USAGE
    if args.pull and args.no_docker:
        sys.stderr.write("--pull is a docker operation; drop --no-docker\n")
        return EXIT_USAGE
    if args.build and args.pull:
        sys.stderr.write("--build and --pull are mutually exclusive\n")
        return EXIT_USAGE
    if args.no_docker and (args.image != DEFAULT_IMAGE or args.tag is not None):
        sys.stderr.write("--no-docker ignores --image/--tag; drop them or omit --no-docker\n")
        return EXIT_USAGE
    if not _docker_mode(args, docker_bin):
        return None
    if args.tag is None:
        sys.stderr.write("crawlutron up: --tag is required in docker mode\n")
        return EXIT_USAGE
    if args.tag == "latest":
        sys.stderr.write("refusing to auto-deploy 'latest'; pass an explicit --tag\n")
        return EXIT_USAGE
    return None


def _docker_mode(args: argparse.Namespace, docker_bin: str | None) -> bool:
    """Docker is the door unless --no-docker, or no binary and no docker intent."""
    return not args.no_docker and (docker_bin is not None or args.build or args.pull)


def _report_started(
    args: argparse.Namespace,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]],
    image_ref: str,
) -> int:
    """Detached success, or wait for /health and report the exact outcome."""
    if args.no_wait_for_health:
        sys.stdout.write(f"service started: {image_ref}\n")
        return EXIT_SUCCESS
    if not _wait_for_health(args.base_url, args.health_timeout, run):
        sys.stderr.write(f"service at {args.base_url} did not become healthy\n")
        return EXIT_SERVER_OR_TRANSPORT
    sys.stdout.write("service up and healthy\n")
    return EXIT_SUCCESS


def run_up(
    argv: list[str] | None = None,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]] = _default_run,
    spawn: Callable[[list[str]], _StartedProc] = _default_spawn,
    cwd: Path | None = None,
) -> int:
    """Start the crawl service (Docker by default, natively with --no-docker).

    Failure modes are typed: binary missing, daemon unreachable, image absent,
    and the native door's own refusals. Only image absence may pull.
    """
    args = console_parser("crawlutron up", _UP_FLAGS).parse_args(argv)
    docker_bin = shutil.which("docker")
    invalid = _invalid_up_argv(args, docker_bin)
    if invalid is not None:
        return invalid

    try:
        host_port = _host_port(args.base_url)
    except MalformedBaseUrl as error:
        sys.stderr.write(f"crawlutron up: {error}; pass a URL like {DEFAULT_BASE_URL}\n")
        return EXIT_USAGE
    args.base_url = _base_origin(args.base_url, host_port)

    try:
        if not _docker_mode(args, docker_bin):
            if not args.no_docker and args.tag is not None:
                sys.stderr.write("docker not found; starting natively (--image/--tag ignored)\n")
            return _run_native(args, host_port, run, spawn)
        image_ref = run_docker(args, docker_bin, host_port, run, cwd, _SERVICE_PORT)
        if image_ref is None:
            return EXIT_USAGE
        return _report_started(args, run, image_ref)
    except (DockerBinaryMissing, DockerBuildContextMissing) as error:
        sys.stderr.write(f"crawlutron up: {error}\n")
        return EXIT_USAGE
    except (
        DockerDaemonUnreachable,
        DockerCommandTimeout,
        NativePortBusy,
        ServiceEntrypointMissing,
        ImageMissing,
        DockerStartError,
    ) as error:
        sys.stderr.write(f"crawlutron up: {error}\n")
        return EXIT_SERVER_OR_TRANSPORT
