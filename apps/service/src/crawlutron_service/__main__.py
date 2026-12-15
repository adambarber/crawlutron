"""`crawlutron-service`: serve the REST library's app under the runtime contract.

The console script and the container's command are this same door.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

import uvicorn

from crawlutron.config.env import set_env_int
from crawlutron.config.env_census import warn_unknown_env_names
from crawlutron.config.settings_cache import get_cached_settings
from crawlutron.console import Flag, console_parser

from .runtime import DEFAULT_LOG_LEVEL, SERVICE_PORT, resolve_workers, runtime_from

__all__ = ["main"]

_EXIT_USAGE = 2

#: The knob `worker_count` sizes every pool from; the service publishes what it serves.
_WORKERS_ENV = "CRAWLUTRON_WORKERS"

#: The service's runtime knobs; the builder and the flag dataclass are the one console door.
_SERVICE_FLAGS: tuple[Flag, ...] = (
    Flag("--host", help="Bind interface (default: settings host)."),
    Flag("--port", help="Bind port.", default=SERVICE_PORT, value_type=int),
    Flag("--workers", help="Worker processes.", value_type=int),
    Flag("--log-config", help="uvicorn log configuration file."),
    Flag("--log-level", help=f"Log level (default: {DEFAULT_LOG_LEVEL})."),
    Flag("--reload", help="Hot reload (single worker only).", switch=True),
)


def _parser() -> argparse.ArgumentParser:
    """The console script's flags: the service's runtime, nothing more."""
    return console_parser("crawlutron-service", _SERVICE_FLAGS)


def main(argv: Sequence[str] | None = None) -> int:
    """Resolve the runtime, start uvicorn, and return its exit code."""
    warn_unknown_env_names()
    arguments = _parser().parse_args(argv)
    try:
        # One rule: `resolve_workers` refuses a non-positive fleet, and this caller
        # maps that refusal to the door's usage exit (#1925).
        workers = resolve_workers(arguments.workers, reload=arguments.reload)
    except ValueError as refusal:
        sys.stderr.write(f"crawlutron-service: {refusal}\n")
        return _EXIT_USAGE
    # A forked worker re-imports this app and rebuilds settings, so the environment
    # is the only channel the fleet size crosses -- publish it before they run.
    set_env_int(_WORKERS_ENV, workers)
    settings = get_cached_settings()
    if arguments.host is not None:
        from dataclasses import replace

        settings = replace(settings, host=arguments.host)
    runtime = runtime_from(
        settings,
        workers=workers,
        log_level=arguments.log_level,
        reload=arguments.reload,
        log_config=arguments.log_config,
        port=arguments.port,
    )
    # Refuse before serving: the hatch is inherited by anonymous callers, so it
    # may never ride a reachable bind. Loopback stays the operator's dev posture.
    from crawlutron_rest.bind_posture import refuse_private_targets_on_exposed_bind

    refuse_private_targets_on_exposed_bind(runtime.host)
    uvicorn.run(
        runtime.app,
        host=runtime.host,
        port=runtime.port,
        workers=runtime.workers,
        log_config=runtime.log_config,
        log_level=runtime.log_level,
        reload=runtime.reload,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
