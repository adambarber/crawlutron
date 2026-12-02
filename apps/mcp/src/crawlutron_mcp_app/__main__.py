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
from crawlutron.models.json_value import JsonValue
from crawlutron_mcp.constants import MCP_PROTOCOL_VERSION
from crawlutron_mcp.registry import TOOLS_BY_NAME
from crawlutron_mcp.transport import ServiceRefusal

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


def _advertised_names(listing: dict[str, JsonValue]) -> set[str]:
    """The tool names a ``tools/list`` answer advertises; anything else names nothing."""
    tools = listing.get("tools")
    if not isinstance(tools, list):
        return set()
    names: set[str] = set()
    for tool in tools:
        name = tool.get("name") if isinstance(tool, dict) else None
        if isinstance(name, str):
            names.add(name)
    return names


async def _prove_contract(transport: HttpServiceTransport) -> None:
    """Refuse a service that speaks another protocol version or lacks a relayed tool.

    The app relays whatever the service answers, so a version or roster skew would
    surface as a caller-visible failure mid-session; it is a startup refusal instead.
    """
    discover = await transport.discover()
    versions = discover.get("supportedVersions")
    if not isinstance(versions, list) or MCP_PROTOCOL_VERSION not in versions:
        raise ServiceRefusal(
            transport.base_url,
            f"service does not advertise supportedVersions with {MCP_PROTOCOL_VERSION}: {versions!r}",
        )
    missing = sorted(set(TOOLS_BY_NAME) - _advertised_names(await transport.list_tools()))
    if missing:
        raise ServiceRefusal(transport.base_url, f"service does not advertise tools: {missing}")


async def _start(arguments: argparse.Namespace) -> int:
    """Build the transport, prove the service reachable and compatible, then serve stdio."""
    transport = HttpServiceTransport(resolve_base_url(arguments.base_url), resolve_api_key(arguments.api_key))
    try:
        await transport.health()
        await _prove_contract(transport)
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
