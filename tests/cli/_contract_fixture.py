"""The discovery documents a healthy service serves, plus a transport wrapper.

Tests that are not about discovery inject ``CONTRACT`` so the CrawlClient never
pays for a round trip; tests that exercise discovery itself serve the payloads.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx

from crawlutron.discovery.links import WELL_KNOWN_LINK
from crawlutron.models.crawl_extraction_method import CrawlExtractionMethod
from crawlutron_cli.contract import ServiceContract

SERVICE = "crawlutron"
VERSION = "0.6.0"
SCHEMA_VERSION = "1"
CAPABILITIES_PATH = "/v1/capabilities"
CRAWL_PATH = "/v1/crawl"
RESULT_TEMPLATE = "/v1/crawl/{request_id}"
TRACE_TEMPLATE = "/v1/crawl/{request_id}/trace"
HEALTH_PATH = "/health"

LINKS: dict[str, str] = {
    "openapi": "/openapi.json",
    "liveness": HEALTH_PATH,
    "readiness": "/ready",
    "capabilities": CAPABILITIES_PATH,
    "result_retrieval": RESULT_TEMPLATE,
    "trace": TRACE_TEMPLATE,
}

WELL_KNOWN: dict[str, object] = {
    "service": SERVICE,
    "version": VERSION,
    "policy_schema_version": SCHEMA_VERSION,
    "links": dict(LINKS),
    "recommended_endpoints": ["GET /health", "POST /v1/crawl", "GET /v1/crawl/{request_id}"],
    "description": "Policy-driven universal crawler execution service.",
    "auth": {},
    "is_operator_sealed": True,
}

CAPABILITIES: dict[str, object] = {
    "service": SERVICE,
    "version": VERSION,
    "policy_schema_version": SCHEMA_VERSION,
    "supported_extractions": [member.value for member in CrawlExtractionMethod],
}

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
