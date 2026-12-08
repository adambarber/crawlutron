"""The discovery documents a healthy service serves, plus a transport wrapper.

Both payloads come from the service's own builders, so the fixture cannot drift.
Tests not about discovery inject ``CONTRACT`` and never pay for a round trip.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx

from crawlutron.config.settings import CrawlerSettings
from crawlutron.discovery.links import WELL_KNOWN_LINK
from crawlutron_cli.contract import ServiceContract
from crawlutron_rest.discovery.capabilities import capabilities_payload
from crawlutron_rest.discovery.well_known import discovery_payload

_SETTINGS = CrawlerSettings()

WELL_KNOWN = discovery_payload(_SETTINGS)
CAPABILITIES = capabilities_payload(_SETTINGS)
LINKS = WELL_KNOWN["links"]
SERVICE = WELL_KNOWN["service"]
VERSION = WELL_KNOWN["version"]
SCHEMA_VERSION = WELL_KNOWN["policy_schema_version"]
CAPABILITIES_PATH = LINKS["capabilities"]
RESULT_TEMPLATE = LINKS["result_retrieval"]
TRACE_TEMPLATE = LINKS["trace"]
HEALTH_PATH = LINKS["liveness"]


def _advertised_crawl_path() -> str:
    """The POST door whose terminal segment names the crawl operation."""
    for endpoint in WELL_KNOWN["recommended_endpoints"]:
        method, _, path = endpoint.partition(" ")
        if method == "POST" and path.rstrip("/").endswith("/crawl"):
            return path
    raise AssertionError("the discovery payload advertises no POST crawl door")


CRAWL_PATH = _advertised_crawl_path()

CONTRACT = ServiceContract(
    crawl_path=CRAWL_PATH,
    result_template=RESULT_TEMPLATE,
    trace_template=TRACE_TEMPLATE,
    health_path=HEALTH_PATH,
)


def discovery(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    well_known: object | None = None,
    capabilities: object | None = None,
    caps_path: str = CAPABILITIES_PATH,
    status: int = 200,
) -> Callable[[httpx.Request], httpx.Response]:
    """Answer the two discovery doors from the payloads; everything else is ``handler``."""
    served_well_known = WELL_KNOWN if well_known is None else well_known
    served_capabilities = CAPABILITIES if capabilities is None else capabilities

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == WELL_KNOWN_LINK:
            return httpx.Response(status, json=served_well_known)
        if request.url.path == caps_path:
            return httpx.Response(200, json=served_capabilities)
        return handler(request)

    return handle
