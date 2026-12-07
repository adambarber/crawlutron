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
from safe_url.address_class import is_loopback_bind

__all__ = [
    "DEFAULT_IMAGE",
    "DEFAULT_BASE_URL",
    "DEFAULT_HEALTH_TIMEOUT",
    "DEFAULT_POLL_INTERVAL",
    "EXIT_SUCCESS",
    "EXIT_USAGE",
    "EXIT_SERVER_OR_TRANSPORT",
    "ImageMissing",
    "DockerStartError",
    "DockerBinaryMissing",
    "DockerDaemonUnreachable",
    "NativePortBusy",
    "ServiceEntrypointMissing",
    "DockerBuildContextMissing",
    "MalformedBaseUrl",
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

#: The docker inspect message that alone means "image absent, pull it".
_NO_SUCH_IMAGE = "no such image"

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


class ImageMissing(Exception):
    """The requested image:tag is not present locally."""


class DockerStartError(Exception):
    """``docker run`` failed."""


class MalformedBaseUrl(Exception):
    """``--base-url`` is not a URL the CLI can publish a port from."""


class DockerBinaryMissing(Exception):
    """The docker CLI is not on PATH, with docker intent (--build) declared."""


class DockerDaemonUnreachable(Exception):
    """docker is present but the daemon does not answer (dead socket, no VM)."""


class NativePortBusy(Exception):
    """Native start refused: something already answers the target /health."""


class ServiceEntrypointMissing(Exception):
    """Native start impossible: ``crawlutron-service`` is not on PATH."""


class DockerBuildContextMissing(Exception):
    """``--build`` cannot find apps/service/Dockerfile above the working directory."""


class _StartedProc(Protocol):
    """The one liveness door run_up reads off a spawned service process."""

    def poll(self) -> int | None: ...


def _default_run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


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


def _host_port(base_url: str) -> int:
    """Extract the host port from a base URL like ``http://127.0.0.1:8765``.

    Falls back to the default port when none is present, so a URL without an
    explicit port still publishes the standard host port.
    """
    try:
        port = urlparse(base_url).port
    except ValueError as exc:
        raise MalformedBaseUrl(f"malformed base URL {base_url!r}: {exc}") from exc
    return port if port is not None else _SERVICE_PORT


def _base_origin(base_url: str, host_port: int) -> str:
    """The origin this CLI dials: published port kept, credential and path dropped."""
    parsed = urlparse(base_url)
    host = parsed.hostname or "127.0.0.1"
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port if parsed.port is not None else host_port
    return f"{parsed.scheme or 'http'}://{host}:{port}"


def _image_present(image_ref: str, run: Callable[[list[str]], subprocess.CompletedProcess[str]]) -> bool:
    """True when the image is local; only a 'no such image' failure means absent."""
    result = run(["docker", "image", "inspect", image_ref])
    if result.returncode == 0:
        return True
    detail = (result.stderr or result.stdout or "").strip()
    if _NO_SUCH_IMAGE in detail.lower():
        return False
    raise DockerDaemonUnreachable(f"docker image inspect failed for {image_ref}: {detail}")


def _run_or_fail(
    argv: list[str],
    run: Callable[[list[str]], subprocess.CompletedProcess[str]],
    exc_cls: type[Exception],
    message: str,
) -> subprocess.CompletedProcess[str]:
    """Run one docker command and raise the given exception on failure."""
    result = run(argv)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise exc_cls(f"{message}: {detail}")
    return result


def _pull(image_ref: str, run: Callable[[list[str]], subprocess.CompletedProcess[str]]) -> None:
    _run_or_fail(
        ["docker", "pull", image_ref],
        run,
        ImageMissing,
        f"pull failed for {image_ref}",
    )


def _start_container(
    image_ref: str,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]],
    host_port: int = _SERVICE_PORT,
) -> str:
    return (
        _run_or_fail(
            [
                "docker",
                "run",
                "-d",
                "-p",
                f"127.0.0.1:{host_port}:{_SERVICE_PORT}",
                # The image binds loopback by default; a published port needs 0.0.0.0 inside.
                "-e",
                "CRAWLUTRON_HOST=0.0.0.0",
                image_ref,
            ],
            run,
            DockerStartError,
            f"docker run failed for {image_ref}",
        )
    ).stdout.strip()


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


def _confirm_pull(image_ref: str) -> bool:
    """Ask once on stdin; return True only for an explicit ``y``."""
    sys.stderr.write(f"image {image_ref} is not present locally; pull it now? [y/N] ")
    sys.stderr.flush()
    try:
        line = sys.stdin.readline()
    except (OSError, ValueError):
        return False
    return line.strip().lower() == "y"


def _daemon_reachable(run: Callable[[list[str]], subprocess.CompletedProcess[str]]) -> None:
    """Raise DockerDaemonUnreachable when the daemon does not answer ``docker info``.

    The probe is the discriminator: a dead daemon makes every docker command
    fail identically, and only image absence may trigger a pull.
    """
    result = run(["docker", "info"])
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise DockerDaemonUnreachable(f"docker daemon unreachable: {detail}")


def _find_build_context(start: Path | None) -> Path | None:
    """The nearest ancestor holding apps/service/Dockerfile (the build context)."""
    current = (start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if (candidate / "apps" / "service" / "Dockerfile").is_file():
            return candidate
    return None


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
    if args.no_wait_for_health:
        return EXIT_SUCCESS
    if not _wait_for_health(args.base_url, args.health_timeout, run, proc.poll):
        raise DockerStartError(f"service at {args.base_url} did not become healthy")
    exit_code = proc.poll()
    if exit_code is not None:
        raise DockerStartError(f"native service exited after answering /health (exit {exit_code})")
    sys.stdout.write("service up and healthy\n")
    return EXIT_SUCCESS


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


def _ensure_image(
    image_ref: str,
    args: argparse.Namespace,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]],
) -> bool:
    """Pull only on absence; returns False when the operator declines the pull."""
    if _image_present(image_ref, run):
        return True
    if not (args.yes or args.pull) and not _confirm_pull(image_ref):
        return False
    _pull(image_ref, run)
    return True


def _build_image(
    image_ref: str,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]],
    cwd: Path | None,
) -> None:
    """Build the local image from the repository checkout, refusing outside one."""
    context = _find_build_context(cwd)
    if context is None:
        raise DockerBuildContextMissing(
            "cannot find apps/service/Dockerfile above the working directory; run from a repository checkout"
        )
    _run_or_fail(
        [
            "docker",
            "build",
            "-f",
            str(context / "apps" / "service" / "Dockerfile"),
            "-t",
            image_ref,
            str(context),
        ],
        run,
        DockerStartError,
        f"docker build failed for {image_ref}",
    )


def _run_docker(
    args: argparse.Namespace,
    docker_bin: str | None,
    host_port: int,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]],
    cwd: Path | None,
) -> str | None:
    """Daemon, then image (pull/build), then start; returns the ref, None if declined."""
    if docker_bin is None:
        raise DockerBinaryMissing(
            "docker is not on PATH (--build/--pull need it); install Docker or drop --build/--pull"
        )
    _daemon_reachable(run)
    image_ref = f"{args.image}:{args.tag}"
    if args.build:
        _build_image(image_ref, run, cwd)
    elif not _ensure_image(image_ref, args, run):
        return None
    _start_container(image_ref, run, host_port)
    return image_ref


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
        image_ref = _run_docker(args, docker_bin, host_port, run, cwd)
        if image_ref is None:
            return EXIT_USAGE
        return _report_started(args, run, image_ref)
    except (DockerBinaryMissing, DockerBuildContextMissing) as error:
        sys.stderr.write(f"crawlutron up: {error}\n")
        return EXIT_USAGE
    except (
        DockerDaemonUnreachable,
        NativePortBusy,
        ServiceEntrypointMissing,
        ImageMissing,
        DockerStartError,
    ) as error:
        sys.stderr.write(f"crawlutron up: {error}\n")
        return EXIT_SERVER_OR_TRANSPORT
