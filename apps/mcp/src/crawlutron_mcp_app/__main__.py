"""``crawlutron-mcp``: the MCP app's entry point and its one refusal door.

The app is a stdio MCP server that is a thin client of a running service: it proves
the service reachable BEFORE serving, and refuses by name when it cannot.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence

from crawlutron.deployment import DEFAULT_BASE_URL

from .http_transport import HttpServiceTransport
from .server import serve
from .service_url import resolve_api_key, resolve_base_url

__all__ = ["main"]


def _parser() -> argparse.ArgumentParser:
    """The console script's flags: where the service is, and nothing more."""
    parser = argparse.ArgumentParser(prog="crawlutron-mcp")
    parser.add_argument(
        "--base-url",
        default=None,
        help=f"Running service base URL (env CRAWLUTRON_BASE_URL, default {DEFAULT_BASE_URL}).",
    )
    parser.add_argument("--api-key", default=None, metavar="KEY", help="API key (env CRAWLUTRON_API_KEY).")
    return parser


async def _start(arguments: argparse.Namespace) -> int:
    """Build the transport, prove the service reachable, then serve stdio."""
    transport = HttpServiceTransport(resolve_base_url(arguments.base_url), resolve_api_key(arguments.api_key))
    try:
        await transport.health()
        return await serve(transport)
    except Exception as error:
        print(f"crawlutron-mcp: {error}", file=sys.stderr)
        return 3
    finally:
        await transport.aclose()


def main(argv: Sequence[str] | None = None) -> int:
    """Resolve the service address and run the app; the exit code is the verdict."""
    return asyncio.run(_start(_parser().parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
