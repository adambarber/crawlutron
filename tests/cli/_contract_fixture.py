"""The discovery documents a healthy service serves, plus the transport doors.

Both payloads come from the service's own builders, so the fixture cannot drift.
Tests not about discovery inject ``CONTRACT`` and never pay for a round trip.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.discovery.links import WELL_KNOWN_LINK
from crawlutron_cli.__main__ import EXIT_PROTOCOL, run_crawl
from crawlutron_cli.client import CrawlClient
from crawlutron_cli.contract import ServiceContract
from crawlutron_rest.discovery.capabilities import capabilities_payload
from crawlutron_rest.discovery.well_known import discovery_payload

BASE = "http://service.example"
URL = "http://127.0.0.1/page"
ENVELOPE = {"request_id": "r1", "success": True, "results": []}

#: What a mock transport answers one request with.
Handler = Callable[[httpx.Request], httpx.Response]

_SETTINGS = CrawlerSettings()

WELL_KNOWN = discovery_payload(_SETTINGS)
CAPABILITIES = capabilities_payload(_SETTINGS)
LINKS = WELL_KNOWN["links"]
VERSION = WELL_KNOWN["version"]
CAPABILITIES_PATH = LINKS["capabilities"]

RESULT_TEMPLATE = LINKS["result_retrieval"]
TRACE_TEMPLATE = LINKS["trace"]
HEALTH_PATH = LINKS["liveness"]


def skewed_version() -> str:
    """A service version guaranteed to differ from the one this build serves.

    A literal cannot stand in for one: it stops being a skew the day a release
    reaches it, and then no discovery document disagrees at all.
    """
    major, _, _ = VERSION.partition(".")
    skewed = f"{int(major) + 1}.0.0"
    assert skewed != VERSION, f"the skew helper collided with the served version {VERSION}"
    return skewed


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
    handler: Handler,
    *,
    well_known: object | None = None,
    capabilities: object | None = None,
    caps_path: str = CAPABILITIES_PATH,
    status: int = 200,
) -> Handler:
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


def two_doors(
    well_known_response: httpx.Response,
    capabilities_response: httpx.Response | None = None,
) -> Handler:
    """Answer each discovery door with an exact response, whatever its shape."""
    served_capabilities = (
        httpx.Response(200, json=CAPABILITIES) if capabilities_response is None else capabilities_response
    )

    def handle(request: httpx.Request) -> httpx.Response:
        return well_known_response if request.url.path == WELL_KNOWN_LINK else served_capabilities

    return handle


def empty_envelope(_request: httpx.Request) -> httpx.Response:
    """Answer a crawl door with the empty success envelope."""
    return httpx.Response(200, json=ENVELOPE)


def recording(record: list[httpx.Request], handler: Handler = empty_envelope) -> Handler:
    """Record every request the client sends before answering it."""

    def handle(request: httpx.Request) -> httpx.Response:
        record.append(request)
        return handler(request)

    return handle


def client_for(handler: Handler, contract: ServiceContract | None = None) -> CrawlClient:
    """A CLI client over a mock transport, so no test opens a socket."""
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return CrawlClient(base_url=BASE, api_key=None, timeout=5.0, client=http, contract=contract)


def dialed(record: list[httpx.Request]) -> list[tuple[str, str]]:
    """The (method, path) pairs the client dialed, in order."""
    return [(request.method, request.url.path) for request in record]


def outcome(
    capsys: pytest.CaptureFixture[str],
    handler: Handler | None = None,
    *,
    well_known: object | None = None,
    capabilities: object | None = None,
    status: int = 200,
) -> tuple[int, str]:
    """Serve one discovery record, run one crawl, and return the exit code and stderr."""
    served = discovery(
        empty_envelope if handler is None else handler,
        well_known=well_known,
        capabilities=capabilities,
        status=status,
    )
    code = run_crawl([URL], client=client_for(served))
    return code, capsys.readouterr().err


def served(
    capsys: pytest.CaptureFixture[str],
    handler: Handler,
    contract: ServiceContract | None = None,
) -> tuple[int, str]:
    """Run one crawl against an exact handler and return the exit code and stderr."""
    code = run_crawl([URL], client=client_for(handler, contract))
    return code, capsys.readouterr().err


def refused_handler(capsys: pytest.CaptureFixture[str], handler: Handler) -> str:
    """Run one crawl against an exact handler and return its protocol refusal's stderr."""
    code, stderr = served(capsys, handler)
    assert code == EXIT_PROTOCOL, stderr
    return stderr


def refused(outcome_of: tuple[int, str]) -> str:
    """The stderr of one crawl's protocol refusal, asserting it refused."""
    code, stderr = outcome_of
    assert code == EXIT_PROTOCOL, stderr
    return stderr
