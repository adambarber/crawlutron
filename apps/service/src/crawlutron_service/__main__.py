"""`crawlutron-service`: serve the REST library's app under the runtime contract.

The console script and the container's command are this same door.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

import uvicorn

from crawlutron.config.env import set_env_int, set_env_text
from crawlutron.config.env_census import warn_unknown_env_names
from crawlutron.config.policy_file import PolicyFileRefusal
from crawlutron.config.policy_path import PolicyPathRefusal, resolve_policy_path
from crawlutron.config.settings_cache import get_cached_settings
from crawlutron.console import Flag, console_parser, redacted_text

from .runtime import DEFAULT_LOG_LEVEL, SERVICE_PORT, resolve_port, resolve_workers, runtime_from

__all__ = ["main"]

_EXIT_USAGE = 2

#: The knobs the service resolves from flags; each is published for forked workers.
_WORKERS_ENV = "CRAWLUTRON_WORKERS"
_HOST_ENV = "CRAWLUTRON_HOST"
_LOG_LEVEL_ENV = "CRAWLUTRON_LOG_LEVEL"
_POLICY_FILE_ENV = "CRAWLUTRON_POLICY_FILE"

#: The service's runtime knobs; the builder and the flag dataclass are the one console door.
_SERVICE_FLAGS: tuple[Flag, ...] = (
    Flag("--host", help="Bind interface (default: settings host)."),
    Flag("--policy", help="TOML policy file (env CRAWLUTRON_POLICY_FILE)."),
    Flag("--port", help="Bind port.", default=SERVICE_PORT, value_type=int),
    Flag("--workers", help="Worker processes.", value_type=int),
    Flag("--log-config", help="uvicorn log configuration file."),
    Flag("--log-level", help=f"Log level for uvicorn and the service (default: {DEFAULT_LOG_LEVEL})."),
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
        # Both usage rules refuse before settings are read, and this caller maps
        # their ValueError to the door's usage exit (#1925).
        workers = resolve_workers(arguments.workers, reload=arguments.reload)
        port = resolve_port(arguments.port)
    except ValueError as refusal:
        sys.stderr.write(redacted_text(f"crawlutron-service: {refusal}") + "\n")
        return _EXIT_USAGE
    # A forked worker re-imports this app and rebuilds settings, so the environment
    # is the only channel the resolved runtime crosses -- publish it before they run.
    set_env_int(_WORKERS_ENV, workers)
    if arguments.host is not None:
        set_env_text(_HOST_ENV, arguments.host.strip() or "127.0.0.1")
    try:
        policy_path = resolve_policy_path(arguments.policy)
    except PolicyPathRefusal as refusal:
        sys.stderr.write(redacted_text(f"crawlutron-service: {refusal}") + "\n")
        return _EXIT_USAGE
    if policy_path is not None:
        set_env_text(_POLICY_FILE_ENV, policy_path)
    if arguments.log_level is not None and arguments.log_level.strip():
        set_env_text(_LOG_LEVEL_ENV, arguments.log_level.strip())
    try:
        settings = get_cached_settings()
    except (PolicyFileRefusal, PolicyPathRefusal) as refusal:
        sys.stderr.write(redacted_text(f"crawlutron-service: {refusal}") + "\n")
        return _EXIT_USAGE
    runtime = runtime_from(
        settings,
        workers=workers,
        log_level=arguments.log_level,
        reload=arguments.reload,
        log_config=arguments.log_config,
        port=port,
    )
    # Refuse before serving: the hatch is inherited by anonymous callers, so it
    # may never ride a reachable bind. Loopback stays the operator's dev posture.
    from crawlutron_rest.bind_posture import refuse_private_targets_on_exposed_bind

    try:
        refuse_private_targets_on_exposed_bind(runtime.host)
    except RuntimeError as refusal:
        sys.stderr.write(redacted_text(f"crawlutron-service: {refusal}") + "\n")
        return _EXIT_USAGE
    uvicorn.run(
        runtime.app,
        host=runtime.host,
        port=runtime.port,
        workers=runtime.workers,
        log_config=runtime.log_config,
        log_level=runtime.log_level,
        reload=runtime.reload,
        server_header=False,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
