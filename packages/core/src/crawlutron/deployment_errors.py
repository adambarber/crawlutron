"""The typed refusals of ``crawlutron up``, shared by its docker and native doors."""

from __future__ import annotations

__all__ = [
    "ImageMissing",
    "DockerStartError",
    "MalformedBaseUrl",
    "DockerBinaryMissing",
    "DockerDaemonUnreachable",
    "NativePortBusy",
    "ServiceEntrypointMissing",
    "DockerBuildContextMissing",
    "DockerCommandTimeout",
]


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


class DockerCommandTimeout(Exception):
    """A docker subprocess outlived its budget (the daemon hung, not answered)."""
