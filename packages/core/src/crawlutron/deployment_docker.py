"""The Docker half of ``crawlutron up``: daemon probe, image pull or build, container start.

Every refusal is typed and only a genuinely absent image may trigger a pull.
"""

from __future__ import annotations

import sys
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from crawlutron.deployment_errors import (
    DockerBinaryMissing,
    DockerBuildContextMissing,
    DockerDaemonUnreachable,
    DockerStartError,
    ImageMissing,
)

__all__ = ["run_docker"]

#: The docker inspect message that alone means "image absent, pull it".
_NO_SUCH_IMAGE = "no such image"


class _Completed(Protocol):
    """The subprocess answer fields this door reads."""

    returncode: int
    stdout: str
    stderr: str


_Run = Callable[[list[str]], _Completed]


def _image_present(image_ref: str, run: _Run) -> bool:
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
    run: _Run,
    exc_cls: type[Exception],
    message: str,
) -> _Completed:
    """Run one docker command and raise the given exception on failure."""
    result = run(argv)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise exc_cls(f"{message}: {detail}")
    return result


def _pull(image_ref: str, run: _Run) -> None:
    _run_or_fail(
        ["docker", "pull", image_ref],
        run,
        ImageMissing,
        f"pull failed for {image_ref}",
    )


def _start_container(
    image_ref: str,
    run: _Run,
    host_port: int,
    service_port: int,
) -> str:
    return (
        _run_or_fail(
            [
                "docker",
                "run",
                "-d",
                "-p",
                f"127.0.0.1:{host_port}:{service_port}",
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


def _confirm_pull(image_ref: str) -> bool:
    """Ask once on stdin; return True only for an explicit ``y``."""
    sys.stderr.write(f"image {image_ref} is not present locally; pull it now? [y/N] ")
    sys.stderr.flush()
    try:
        line = sys.stdin.readline()
    except (OSError, ValueError):
        return False
    return line.strip().lower() == "y"


def _daemon_reachable(run: _Run) -> None:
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


def _ensure_image(
    image_ref: str,
    args: Namespace,
    run: _Run,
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
    run: _Run,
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


def run_docker(
    args: Namespace,
    docker_bin: str | None,
    host_port: int,
    run: _Run,
    cwd: Path | None,
    service_port: int,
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
    _start_container(image_ref, run, host_port, service_port)
    return image_ref
