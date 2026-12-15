"""The CLI derives every dialed route from the service's discovery record.

A healthy service is followed wherever it advertises its doors; a service that
does not offer what this CLI must dial is refused by name before a crawl is sent.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import pytest

import crawlutron_cli
from crawlutron.discovery.links import WELL_KNOWN_LINK
from crawlutron.safety.json_safe import ParseRefused, parse_json
from crawlutron_cli import body
from crawlutron_cli.__main__ import (
    EXIT_PROTOCOL,
    EXIT_SERVER_OR_TRANSPORT,
    EXIT_SUCCESS,
    run_crawl,
)
from crawlutron_cli.client import CrawlClient, CrawlClientError, TransportError
from crawlutron_cli.contract import DEFAULT_CONTRACT, MIN_SUPPORTED_SERVICE_VERSION
from tests._walk_primitives import discovered_files
from tests.cli._contract_fixture import (
    BASE,
    CAPABILITIES,
    CAPABILITIES_PATH,
    CONTRACT,
    LINKS,
    URL,
    VERSION,
    WELL_KNOWN,
    discovery,
    skewed_version,
)
from tests.cli._contract_fixture import (
    client_for as _client,
)
from tests.cli._contract_fixture import (
    dialed as _dials,
)
from tests.cli._contract_fixture import (
    empty_envelope as _crawl_answer,
)
from tests.cli._contract_fixture import (
    outcome as _outcome,
)
from tests.cli._contract_fixture import (
    recording as _recording,
)
from tests.cli._contract_fixture import (
    refused as _refused,
)
from tests.cli._contract_fixture import (
    refused_handler as _refused_handler,
)
from tests.cli._contract_fixture import (
    served as _served,
)
from tests.cli._contract_fixture import (
    two_doors as _two_doors,
)


def _connect_refused(_request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused")


def test_the_crawl_door_is_the_one_the_service_advertises():
    """Mutant killed: a hardcoded /v1/crawl (the service moved it to /v2)."""
    moved = dict(
        WELL_KNOWN,
        links=dict(LINKS, result_retrieval="/v2/jobs/{request_id}", trace="/v2/jobs/{request_id}/trace"),
        recommended_endpoints=["POST /v2/crawl"],
    )
    record: list[httpx.Request] = []
    client = _client(discovery(_recording(record), well_known=moved), contract=None)
    with client:
        assert client.crawl({}).status_code == 200
        assert client.result("r1").status_code == 200
        assert client.trace("r1").status_code == 200
    assert _dials(record) == [
        ("POST", "/v2/crawl"),
        ("GET", "/v2/jobs/r1"),
        ("GET", "/v2/jobs/r1/trace"),
    ]


def test_the_capabilities_door_comes_from_the_advertised_links():
    """Mutant killed: a hardcoded /v1/capabilities ignoring the advertised link."""
    moved = dict(WELL_KNOWN, links=dict(LINKS, capabilities="/v9/capabilities"))
    record: list[httpx.Request] = []
    handler = _recording(record, discovery(_crawl_answer, well_known=moved, caps_path="/v9/capabilities"))
    with _client(handler, contract=None) as client:
        assert client.crawl({}).status_code == 200
    assert [request.url.path for request in record if request.url.path == "/v9/capabilities"]


def test_the_health_door_comes_from_the_advertised_liveness_link():
    """Mutant killed: a hardcoded /health when the service advertises /livez."""
    moved = dict(WELL_KNOWN, links=dict(LINKS, liveness="/livez"))
    record: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/livez":
            record.append(request)
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    with _client(discovery(handler, well_known=moved), contract=None) as client:
        assert client.health().status_code == 200
    assert [request.url.path for request in record] == ["/livez"]


def test_contract_is_proven_once_per_client():
    """Mutant killed: re-fetching discovery on every call (a hidden round trip)."""
    record: list[httpx.Request] = []
    handler = _recording(record, discovery(_crawl_answer))
    with _client(handler) as client:
        client.crawl({})
        client.crawl({})
        client.result("r1")
    discovery_calls = [
        request for request in record if request.url.path in {WELL_KNOWN_LINK, CAPABILITIES_PATH}
    ]
    assert len(discovery_calls) == 2, _dials(record)


def test_offering_an_extraction_the_service_lacks_refuses_before_dialing(capsys):
    """Mutant killed: sending a method the service does not advertise."""
    capabilities = dict(CAPABILITIES, supported_extractions=[])
    record: list[httpx.Request] = []
    stderr = _refused(_outcome(capsys, _recording(record), capabilities=capabilities))
    assert "extraction methods the CLI offers" in stderr, stderr
    assert [request for request in record if request.method == "POST"] == []


def test_identity_skew_between_discovery_documents_refuses(capsys):
    """Mutant killed: mixing doors from two builds behind one URL."""
    skewed = skewed_version()
    capabilities = dict(CAPABILITIES, version=skewed)
    stderr = _refused(_outcome(capsys, capabilities=capabilities))
    assert "identity skew" in stderr and VERSION in stderr and skewed in stderr, stderr


def test_the_skew_helper_cannot_collide_with_the_served_version():
    """Mutant killed: a skew literal that stops being a skew at its own release."""
    assert skewed_version() != VERSION


def test_a_well_known_without_a_required_link_refuses_by_name(capsys):
    """Mutant killed: trusting a discovery record that omits a dialed link."""
    well_known = dict(WELL_KNOWN, links={key: value for key, value in LINKS.items() if key != "trace"})
    assert "'trace' link" in _refused(_outcome(capsys, well_known=well_known))


def test_an_old_service_without_the_well_known_door_falls_back_loudly(capsys):
    """Owner decision: a 404 discovery answer uses the documented default routes, loudly."""
    record: list[httpx.Request] = []
    code, stderr = _outcome(capsys, _recording(record), status=404)
    assert code == EXIT_SUCCESS, stderr
    assert "warning" in stderr and WELL_KNOWN_LINK in stderr and "default routes" in stderr, stderr
    assert _dials(record) == [("POST", "/v1/crawl")]


def test_a_broken_discovery_door_refuses_naming_the_minimum_version(capsys):
    """A non-404 discovery failure is not an old service: refuse with the version floor."""
    stderr = _refused(_outcome(capsys, status=500))
    assert "answered 500" in stderr, stderr
    assert MIN_SUPPORTED_SERVICE_VERSION in stderr, stderr


def test_a_capabilities_404_does_not_fall_back(capsys):
    """Only the well-known 404 means an old service; a missing caps door is a broken contract."""
    stderr = _refused_handler(
        capsys, _two_doors(httpx.Response(200, json=WELL_KNOWN), httpx.Response(404, json={}))
    )
    assert "answered 404" in stderr


def test_a_well_known_answer_that_is_not_json_refuses(capsys):
    """Mutant killed: parsing a non-JSON discovery body as if it were a contract."""
    stderr = _refused_handler(capsys, _two_doors(httpx.Response(200, text="<html>hello</html>")))
    assert "did not answer JSON" in stderr


def test_a_discovery_answer_that_is_not_an_object_refuses(capsys):
    """Mutant killed: indexing a JSON list as if it were the discovery map."""
    assert "not a JSON object" in _refused(_outcome(capsys, well_known=["nope"]))


def test_links_that_are_not_a_map_refuse(capsys):
    """Mutant killed: iterating a non-map links value without validating it."""
    malformed = dict(WELL_KNOWN, links=[])
    assert "links map" in _refused(_outcome(capsys, well_known=malformed))


def test_recommended_endpoints_absent_refuse(capsys):
    """Mutant killed: assuming a recommended_endpoints list the record omits."""
    well_known = {key: value for key, value in WELL_KNOWN.items() if key != "recommended_endpoints"}
    assert "recommended_endpoints" in _refused(_outcome(capsys, well_known=well_known))


def test_endpoints_without_a_post_crawl_door_refuse(capsys):
    """Mutant killed: falling back to a guessed crawl path when none is advertised."""
    well_known = dict(WELL_KNOWN, recommended_endpoints=["GET /health", "GET /v1/crawl/{request_id}"])
    assert "no POST crawl endpoint" in _refused(_outcome(capsys, well_known=well_known))


def test_non_string_endpoint_entries_are_skipped():
    """A malformed advertised row is passed over, not crashed on."""
    well_known = dict(WELL_KNOWN, recommended_endpoints=[123, "POST /v1/crawl"])
    with _client(discovery(_crawl_answer, well_known=well_known), contract=None) as client:
        assert client.crawl({}).status_code == 200


def test_a_retrieval_link_without_the_request_id_placeholder_refuses(capsys):
    """Mutant killed: formatting a retrieval link that carries no placeholder."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, result_retrieval="/v1/results"))
    assert "{request_id}" in _refused(_outcome(capsys, well_known=well_known))


def test_capabilities_without_supported_extractions_refuse(capsys):
    """Mutant killed: accepting a capabilities payload that never states them."""
    capabilities = {key: value for key, value in CAPABILITIES.items() if key != "supported_extractions"}
    assert "supported_extractions" in _refused(_outcome(capsys, capabilities=capabilities))


def test_a_payload_without_a_service_identity_refuses(capsys):
    """Mutant killed: comparing identities that a document never declared."""
    well_known = {key: value for key, value in WELL_KNOWN.items() if key != "version"}
    assert "does not name its service and version" in _refused(_outcome(capsys, well_known=well_known))


def test_unreachable_discovery_is_a_transport_failure(capsys):
    """A refused connection while proving the contract exits as unreachable, not protocol."""
    code, stderr = _served(capsys, _connect_refused, contract=None)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "cannot reach crawl service" in stderr


def test_an_api_key_reaches_an_injected_client():
    """Mutant killed: dropping the credential when the caller supplies its own client."""
    http = httpx.Client(transport=httpx.MockTransport(_crawl_answer))
    client = CrawlClient(base_url=BASE, api_key="secret-key", timeout=5.0, client=http, contract=CONTRACT)
    try:
        client.crawl({})
        assert http.headers["X-API-Key"] == "secret-key"
    finally:
        client.close()


def test_a_retrieval_get_that_cannot_connect_is_a_transport_error():
    """Mutant killed: letting httpx's own transport error escape the GET door unwrapped."""
    with _client(discovery(_connect_refused)) as client:
        with pytest.raises(TransportError, match="cannot reach crawl service"):
            client.result("r1")


#: The one admitted endpoint table: the documented defaults for a pre-discovery service.
_FALLBACK_ROUTES = frozenset(
    {"/v1/crawl", "/v1/crawl/{request_id}", "/v1/crawl/{request_id}/trace", "/health"}
)


def test_the_fallback_contract_is_the_one_admitted_table():
    """The admitted literals are the fallback contract's, not a second hand-kept table."""
    assert {
        DEFAULT_CONTRACT.crawl_path,
        DEFAULT_CONTRACT.result_template,
        DEFAULT_CONTRACT.trace_template,
        DEFAULT_CONTRACT.health_path,
    } == _FALLBACK_ROUTES


def test_the_cli_sources_no_endpoint_table_of_its_own():
    """Mutant killed: any NEW literal route beyond the documented fallback table.

    The fallback table is the owner-recorded P2.6 decision (an old service keeps
    working, loudly); an assembled route escapes this walk by construction.
    """
    package = Path(crawlutron_cli.__file__).parent
    sources = discovered_files(package, "*.py", include_content=True)
    assert sources, "the walk found no CLI sources; it would guard nothing"
    literals: set[str] = set()
    for text in sources.values():
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value.startswith("/") and len(node.value) > 1:
                    literals.add(node.value)
    assert literals == _FALLBACK_ROUTES, (
        f"route literals drifted: {sorted(literals)} != {sorted(_FALLBACK_ROUTES)}"
    )


def test_a_crawl_endpoint_that_is_not_rooted_refuses(capsys):
    """Mutant killed: dialing an unrooted crawl path the record advertised."""
    well_known = dict(WELL_KNOWN, recommended_endpoints=["POST v1/crawl"])
    assert "not a rooted path" in _refused(_outcome(capsys, well_known=well_known))


def test_a_crawl_endpoint_with_whitespace_refuses(capsys):
    """Mutant killed: accepting a crawl path whose middle segment carries a space."""
    well_known = dict(WELL_KNOWN, recommended_endpoints=["POST /v1/crawl extra/crawl"])
    assert "whitespace" in _refused(_outcome(capsys, well_known=well_known))


def test_a_crawl_endpoint_carrying_a_network_location_refuses(capsys):
    """Mutant killed: accepting a path whose leading // parses as a host."""
    well_known = dict(WELL_KNOWN, recommended_endpoints=["POST //evil.example/crawl"])
    assert "network location" in _refused(_outcome(capsys, well_known=well_known))


def test_a_crawl_endpoint_with_a_control_character_refuses(capsys):
    """Mutant killed: forwarding a NUL to httpx, whose InvalidURL exits 70."""
    well_known = dict(WELL_KNOWN, recommended_endpoints=["POST /v1/cra\x00wl/crawl"])
    assert "non-printable" in _refused(_outcome(capsys, well_known=well_known))


def test_a_retrieval_template_with_an_unknown_field_refuses(capsys):
    """Mutant killed: deferring a KeyError in the result template to the poll call."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, result_retrieval="/v1/jobs/{request_id}/{other}"))
    assert "cannot be formatted" in _refused(_outcome(capsys, well_known=well_known))


def test_a_trace_template_with_an_unknown_field_refuses(capsys):
    """Mutant killed: deferring a KeyError in the trace template to the trace call."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, trace="/v1/jobs/{request_id}/{other}"))
    assert "cannot be formatted" in _refused(_outcome(capsys, well_known=well_known))


def test_a_discovery_body_declaring_over_the_cap_refuses(capsys):
    """Mutant killed: reading a discovery body whose declared length exceeds the cap."""

    well_known_response = httpx.Response(200, json=WELL_KNOWN, headers={"Content-Length": str(1 << 30)})
    stderr = _refused_handler(capsys, _two_doors(well_known_response))
    assert "declares" in stderr and "-byte cap" in stderr, stderr


def test_a_discovery_body_over_the_cap_refuses(monkeypatch, capsys):
    """Mutant killed: buffering a discovery body past the cap whole."""
    monkeypatch.setattr(body, "BODY_CAP", 32)
    streamed = httpx.Response(200, stream=httpx.ByteStream(b"{" + b"x" * 64))
    assert "exceeds the 32-byte cap" in _refused_handler(capsys, _two_doors(streamed))


def test_a_non_numeric_declared_length_falls_back_to_the_streaming_cap(capsys):
    """Mutant killed: trusting a non-numeric Content-Length as zero or crashing on it."""

    declared = httpx.Response(200, json=WELL_KNOWN, headers={"Content-Length": "not-a-number"})
    code, stderr = _served(capsys, _two_doors(declared))
    assert code == EXIT_SUCCESS, stderr


def test_a_crawl_body_over_the_cap_is_a_client_error(monkeypatch):
    """Mutant killed: buffering an oversized service body past the cap at the client door."""
    monkeypatch.setattr(body, "BODY_CAP", 32)
    http = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"x" * 64)))
    client = CrawlClient(base_url=BASE, api_key=None, timeout=5.0, client=http, contract=CONTRACT)
    try:
        with pytest.raises(CrawlClientError, match="32-byte cap"):
            client.result("r1")
    finally:
        client.close()


@pytest.mark.parametrize(
    "template",
    [
        "/v1/jobs/{request_id.foo}",
        "/v1/jobs/{request_id[foo]}",
        "/v1/jobs/{request_id!r}",
        "/v1/jobs/{request_id:>5}",
    ],
)
def test_a_retrieval_template_that_is_not_one_plain_request_id_field_refuses(capsys, template):
    """Mutant killed: format() raising AttributeError/TypeError past the refusal door."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, result_retrieval=template))
    assert "cannot be formatted" in _refused(_outcome(capsys, well_known=well_known))


def test_the_discovery_depth_cap_admits_exactly_its_value():
    """Mutant killed: an off-by-one at the depth boundary (31 admitted, 32 refused)."""
    document: object = {"leaf": True}
    for _ in range(body.DISCOVERY_MAX_DEPTH - 1):
        document = {"a": document}
    assert parse_json(json.dumps(document), expected=object, max_depth=body.DISCOVERY_MAX_DEPTH) == document
    with pytest.raises(ParseRefused, match="depth"):
        parse_json(json.dumps({"a": document}), expected=object, max_depth=body.DISCOVERY_MAX_DEPTH)


def test_a_discovery_document_nested_past_the_depth_cap_refuses(capsys):
    """Mutant killed: dropping max_depth at the discovery parse door."""
    document: object = {"leaf": True}
    for _ in range(body.DISCOVERY_MAX_DEPTH):
        document = {"a": document}
    code = run_crawl([URL], client=_client(discovery(_crawl_answer, well_known=document)))
    assert code == EXIT_PROTOCOL
    assert "depth" in capsys.readouterr().err


def test_a_retrieval_template_with_an_unbalanced_brace_refuses(capsys):
    """Mutant killed: Formatter().parse() raising ValueError past the refusal door."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, result_retrieval="/v1/jobs/{request_id"))
    assert "cannot be formatted" in _refused(_outcome(capsys, well_known=well_known))
