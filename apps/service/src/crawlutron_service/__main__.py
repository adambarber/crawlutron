"""`crawlutron-service`: serve the REST library's app under the runtime contract.

The console script and the container's command are this same door.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

import uvicorn

from crawlutron.config.settings_cache import get_cached_settings

from .runtime import DEFAULT_LOG_LEVEL, SERVICE_PORT, runtime_from

__all__ = ["main"]


def _parser() -> argparse.ArgumentParser:
    """The console script's flags: the service's runtime, nothing more."""
    parser = argparse.ArgumentParser(prog="crawlutron-service")
    parser.add_argument("--host", default=None, help="Bind interface (default: settings host).")
    parser.add_argument("--port", type=int, default=SERVICE_PORT, help="Bind port.")
    parser.add_argument("--workers", type=int, default=None, help="Worker processes.")
    parser.add_argument("--log-config", default=None, help="uvicorn log configuration file.")
    parser.add_argument("--log-level", default=None, help=f"Log level (default: {DEFAULT_LOG_LEVEL}).")
    parser.add_argument("--reload", action="store_true", help="Hot reload (single worker only).")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Resolve the runtime, start uvicorn, and return its exit code."""
    arguments = _parser().parse_args(argv)
    settings = get_cached_settings()
    if arguments.host is not None:
        from dataclasses import replace

        settings = replace(settings, host=arguments.host)
    runtime = runtime_from(
        settings,
        workers=arguments.workers,
        log_level=arguments.log_level,
        reload=arguments.reload,
        log_config=arguments.log_config,
        port=arguments.port,
    )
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
