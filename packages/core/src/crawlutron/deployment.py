"""``crawlutron up``: start the crawl service in Docker.

Explicit image/tag (never latest). Host port from --base-url; health curl
bounded by --max-time so a hung connect cannot outlive --health-timeout.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from urllib.parse import urlparse

from crawlutron.console import Flag, console_parser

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
    "run_up",
]

DEFAULT_IMAGE = "ghcr.io/adambarber/crawlutron"
DEFAULT_BASE_URL = "http://127.0.0.1:8765"
DEFAULT_HEALTH_TIMEOUT = 30.0
DEFAULT_POLL_INTERVAL = 1.0

EXIT_SUCCESS = 0
EXIT_USAGE = 2
EXIT_SERVER_OR_TRANSPORT = 3

#: Max seconds one curl /health attempt may spend; bounded by remaining time.
_CURL_MAX_TIME = 2.0

#: ``crawlutron up``'s flags: the one console door, so this is data, not a second builder.
_UP_FLAGS: tuple[Flag, ...] = (
    Flag("--image", help="Image name (default %(default)s).", default=DEFAULT_IMAGE),
    Flag("--tag", help="Image tag (required; never 'latest' by default).", required=True),
    Flag("--yes", help="Skip pull confirmation (non-interactive).", switch=True),
    Flag("--pull", help="Pull before start (implies --yes).", switch=True),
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


def _default_run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def _host_port(base_url: str) -> int:
    """Extract the host port from a base URL like ``http://127.0.0.1:8765``.

    Falls back to the default port when none is present, so a URL without an
    explicit port still publishes the standard host port.
    """
    try:
        port = urlparse(base_url).port
    except ValueError:
        # An unbracketed IPv6 literal is a malformed base URL; refuse through
        # the existing DockerStartError door rather than an uncaught ValueError.
        raise DockerStartError(
            f"malformed base URL {base_url!r}: port could not be cast to integer"
        ) from None
    return port if port is not None else 8765


def _image_present(image_ref: str, run: Callable[[list[str]], subprocess.CompletedProcess[str]]) -> bool:
    result = run(["docker", "image", "inspect", image_ref])
    return result.returncode == 0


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
    host_port: int = 8765,
) -> str:
    return (
        _run_or_fail(
            [
                "docker",
                "run",
                "-d",
                "-p",
                f"127.0.0.1:{host_port}:8765",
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


def _wait_for_health(
    base_url: str, health_timeout: float, run: Callable[[list[str]], subprocess.CompletedProcess[str]]
) -> bool:
    """Poll /health using curl (docker's own tool, avoids leaking headers).

    Each attempt carries ``--max-time`` bounded by the remaining health budget
    so a single hung connect cannot outlive ``--health-timeout``.
    """
    deadline = time.monotonic() + health_timeout
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        max_time = min(_CURL_MAX_TIME, remaining)
        result = run(["curl", "--max-time", str(max_time), "-fsS", base_url + "/health"])
        if result.returncode == 0:
            return True
        time.sleep(DEFAULT_POLL_INTERVAL)
    return False


def _confirm_pull(image_ref: str) -> bool:
    """Ask once on stdin; return True only for an explicit ``y``."""
    sys.stderr.write(f"image {image_ref} is not present locally; pull it now? [y/N] ")
    sys.stderr.flush()
    line = sys.stdin.readline()
    return line.strip().lower() == "y"


def run_up(
    argv: list[str] | None = None,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]] = _default_run,
) -> int:
    """Start the crawl service in Docker and wait for /health."""
    args = console_parser("crawlutron up", _UP_FLAGS).parse_args(argv)

    if args.tag == "latest":
        sys.stderr.write("refusing to auto-deploy 'latest'; pass an explicit --tag\n")
        return EXIT_USAGE

    if shutil.which("docker") is None:
        sys.stderr.write("docker is not on PATH\n")
        return EXIT_USAGE

    image_ref = f"{args.image}:{args.tag}"

    host_port = _host_port(args.base_url)

    if not _image_present(image_ref, run):
        if not (args.yes or args.pull):
            if not _confirm_pull(image_ref):
                return EXIT_USAGE
        try:
            _pull(image_ref, run)
        except ImageMissing as error:
            sys.stderr.write(f"crawlutron up: {error}\n")
            return EXIT_SERVER_OR_TRANSPORT

    try:
        _start_container(image_ref, run, host_port)
    except DockerStartError as error:
        sys.stderr.write(f"crawlutron up: {error}\n")
        return EXIT_SERVER_OR_TRANSPORT

    if args.no_wait_for_health:
        sys.stdout.write(f"service started: {image_ref}\n")
        return EXIT_SUCCESS

    healthy = _wait_for_health(args.base_url, args.health_timeout, run)
    if not healthy:
        sys.stderr.write(f"service at {args.base_url} did not become healthy\n")
        return EXIT_SERVER_OR_TRANSPORT
    sys.stdout.write("service up and healthy\n")
    return EXIT_SUCCESS
