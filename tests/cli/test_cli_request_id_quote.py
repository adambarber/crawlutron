"""The CLI percent-encodes a request id as one path segment like the SDK (#2404)."""

from __future__ import annotations

import httpx
import pytest

from tests.cli._contract_fixture import CONTRACT, client_for, recording

_ENVELOPE = {"request_id": "r1", "success": True, "results": []}


def _answer(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=_ENVELOPE)


@pytest.mark.parametrize(("method", "suffix"), [("result", ""), ("trace", "/trace")])
@pytest.mark.parametrize(
    ("request_id", "encoded"),
    [
        ("../admin", "..%2Fadmin"),
        ("x/../../admin", "x%2F..%2F..%2Fadmin"),
        ("a?x=1#f", "a%3Fx%3D1%23f"),
        ("a/b", "a%2Fb"),
        ("r1", "r1"),
    ],
)
def test_request_id_is_quoted_as_one_path_segment(method, suffix, request_id, encoded):
    """Mutant: dropping quote allows traversal; safe='/' keeps the slash unescaped."""
    record: list[httpx.Request] = []
    with client_for(recording(record, _answer), contract=CONTRACT) as client:
        getattr(client, method)(request_id)
    sent = record[-1]
    assert sent.url.raw_path == f"/v1/crawl/{encoded}{suffix}".encode()
    assert sent.url.query == b""
    assert sent.url.fragment == ""
