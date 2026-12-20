"""Every dialed surface the service advertises must be a dialable path.

A hostile advertised path answers with the typed contract refusal (exit 4), never
exit 70 from httpx.InvalidURL escaping the links map or a formatted template.
"""

from __future__ import annotations

import httpx
import pytest

from crawlutron_cli.__main__ import EXIT_PROTOCOL, EXIT_SUCCESS
from tests.cli._contract_fixture import (
    CONTRACT,
    LINKS,
    WELL_KNOWN,
)
from tests.cli._contract_fixture import (
    outcome as _outcome,
)
from tests.cli._contract_fixture import (
    refused as _refused,
)
from tests.cli._contract_fixture import (
    served as _served,
)


def _invalid_url(_request: httpx.Request) -> httpx.Response:
    raise httpx.InvalidURL("invalid URL")


def _refusal_stderr(capsys, *, reason: str, **link_overrides: str) -> str:
    well_known = dict(WELL_KNOWN, links=dict(LINKS, **link_overrides))
    stderr = _refused(_outcome(capsys, well_known=well_known))
    assert "service contract mismatch" in stderr and reason in stderr, stderr
    return stderr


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
    _refusal_stderr(capsys, reason=reason, result_retrieval=template)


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
    _refusal_stderr(capsys, reason=reason, **{key: value})


@pytest.mark.parametrize(
    "template",
    ["/v1/jobs/{request_id}", "/v1/jobs/{request_id}?x=1", "/v1/jobs/{request_id}#frag"],
)
def test_a_dialable_template_stays_quiet(capsys, template):
    """The hardening refuses hostile shapes only: a query or fragment is dialable."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, result_retrieval=template))
    code, stderr = _outcome(capsys, well_known=well_known)
    assert code == EXIT_SUCCESS, stderr


@pytest.mark.parametrize("link", ["/health", "/v1/capabilities", "/v1/jobs/{request_id}"])
def test_a_dialable_link_stays_quiet(capsys, link):
    """The hardening never refuses an ordinary rooted path."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, liveness=link))
    code, stderr = _outcome(capsys, well_known=well_known)
    assert code == EXIT_SUCCESS, stderr


def test_a_template_with_the_field_twice_refuses(capsys):
    """Mutant killed: accepting a template that names request_id more than once."""
    well_known = dict(WELL_KNOWN, links=dict(LINKS, trace="/t/{request_id}/{request_id}"))
    assert "cannot be formatted" in _refused(_outcome(capsys, well_known=well_known))


def test_an_invalid_url_at_the_crawl_door_is_a_contract_refusal(capsys):
    """Defence in depth: httpx.InvalidURL can never leak as exit 70 from ``_send``."""

    code, stderr = _served(capsys, _invalid_url, contract=CONTRACT)
    assert code == EXIT_PROTOCOL
    assert "service contract mismatch" in stderr


def test_an_invalid_url_while_proving_the_contract_is_a_contract_refusal(capsys):
    """Defence in depth: the same mapping at ``prove_contract``'s dials."""

    code, stderr = _served(capsys, _invalid_url)
    assert code == EXIT_PROTOCOL
    assert "service contract mismatch" in stderr


@pytest.mark.parametrize(
    "endpoint",
    ["POST /evil/crawl", "POST /crawl", "POST /v1/crawl/extra/crawl"],
)
def test_a_crawl_endpoint_with_an_unadmitted_prefix_refuses(capsys, endpoint):
    """Mutant killed: matching the crawl door by its terminal segment alone."""
    well_known = dict(WELL_KNOWN, recommended_endpoints=[endpoint])
    assert "no POST crawl endpoint" in _refused(_outcome(capsys, well_known=well_known))


@pytest.mark.parametrize("endpoint", ["POST /v1/crawl", "POST /v1/crawl/", "POST /v2/crawl"])
def test_the_admitted_crawl_endpoint_accepts_an_optional_trailing_slash(capsys, endpoint):
    """The tightened matcher keeps the advertised versioned door and its slash form."""
    well_known = dict(WELL_KNOWN, recommended_endpoints=[endpoint])
    code, stderr = _outcome(capsys, well_known=well_known)
    assert code == EXIT_SUCCESS, stderr
