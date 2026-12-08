"""Every dialed surface the service advertises must be a dialable path.

A hostile advertised path answers with the typed contract refusal (exit 4), never
exit 70 from httpx.InvalidURL escaping the links map or a formatted template.
"""

from __future__ import annotations

import httpx
import pytest

from crawlutron_cli.__main__ import EXIT_PROTOCOL, EXIT_SUCCESS, run_crawl
from crawlutron_cli.client import CrawlClient
from tests.cli._contract_fixture import CONTRACT, LINKS, WELL_KNOWN, discovery

BASE = "http://service.example"
URL = "http://127.0.0.1/page"
ENVELOPE = {"request_id": "r1", "success": True, "results": []}


def _crawl_answer(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=ENVELOPE)


def _client(handler, contract=None) -> CrawlClient:
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return CrawlClient(base_url=BASE, api_key=None, timeout=5.0, client=http, contract=contract)


@pytest.mark.parametrize(
    ("template", "reason"),
    [
        ("/v1/jobs/{request_id}\t", "whitespace"),
        ("/v1/jobs/{request_id}\n", "whitespace"),
        ("/v1/jobs/{request_id}\x00", "non-printable"),
    ],
)
def test_a_template_that_formats_to_an_undialable_path_refuses_typed(capsys, template, reason):
    """Mutant killed: validating the template text instead of its formatted result."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, result_retrieval=template))
    code = run_crawl([URL], client=_client(discovery(_crawl_answer, well_known=well_known)))
    assert code == EXIT_PROTOCOL
    stderr = capsys.readouterr().err
    assert "service contract mismatch" in stderr and reason in stderr, stderr


@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("capabilities", "/ca\x00ps", "non-printable"),
        ("liveness", "/hea\tlth", "whitespace"),
        ("trace", "/t/{request_id}\x7f", "non-printable"),
    ],
)
def test_a_link_that_is_not_dialable_refuses_typed(capsys, key, value, reason):
    """Mutant killed: checking only startswith('/') on the advertised links."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, **{key: value}))
    code = run_crawl([URL], client=_client(discovery(_crawl_answer, well_known=well_known)))
    assert code == EXIT_PROTOCOL
    stderr = capsys.readouterr().err
    assert "service contract mismatch" in stderr and reason in stderr, stderr


@pytest.mark.parametrize(
    "template",
    ["/v1/jobs/{request_id}", "/v1/jobs/{request_id}?x=1", "/v1/jobs/{request_id}#frag"],
)
def test_a_dialable_template_stays_quiet(capsys, template):
    """The hardening refuses hostile shapes only: a query or fragment is dialable."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, result_retrieval=template))
    code = run_crawl([URL], client=_client(discovery(_crawl_answer, well_known=well_known)))
    assert code == EXIT_SUCCESS, capsys.readouterr().err


@pytest.mark.parametrize("link", ["/health", "/v1/capabilities", "/v1/jobs/{request_id}"])
def test_a_dialable_link_stays_quiet(capsys, link):
    """The hardening never refuses an ordinary rooted path."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, liveness=link))
    code = run_crawl([URL], client=_client(discovery(_crawl_answer, well_known=well_known)))
    assert code == EXIT_SUCCESS, capsys.readouterr().err


def test_a_template_with_the_field_twice_refuses(capsys):
    """Mutant killed: accepting a template that names request_id more than once."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, trace="/t/{request_id}/{request_id}"))
    code = run_crawl([URL], client=_client(discovery(_crawl_answer, well_known=well_known)))
    assert code == EXIT_PROTOCOL
    assert "cannot be formatted" in capsys.readouterr().err


def test_an_invalid_url_at_the_crawl_door_is_a_contract_refusal(capsys):
    """Defence in depth: httpx.InvalidURL can never leak as exit 70 from ``_send``."""

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.InvalidURL("invalid URL")

    code = run_crawl([URL], client=_client(handler, contract=CONTRACT))
    assert code == EXIT_PROTOCOL
    assert "service contract mismatch" in capsys.readouterr().err


def test_an_invalid_url_while_proving_the_contract_is_a_contract_refusal(capsys):
    """Defence in depth: the same mapping at ``prove_contract``'s dials."""

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.InvalidURL("invalid URL")

    code = run_crawl([URL], client=_client(handler, contract=None))
    assert code == EXIT_PROTOCOL
    assert "service contract mismatch" in capsys.readouterr().err
