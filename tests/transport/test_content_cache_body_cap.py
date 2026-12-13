"""A replay honours the caller's body cap, never the stored body's.

Split from ``test_content_cache.py`` (the 500-line ceiling): the cache's replay
discipline for oversized bodies is its own seam, so it gets its own module.
"""

from __future__ import annotations

import base64

import pytest

from crawlutron.models.fetch_envelope import SerializedResponse, as_serialized_response
from crawlutron.models.json_value import JsonValue
from crawlutron.transport.content_cache import ContentCache
from crawlutron.transport.http_response import serialized_body_bytes
from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from tests._fetch_doubles import FetcherDouble
from tests._fetcher_factories import run_http_strategy

_URL = "http://example.com/wide-body"
_WIDE_BODY = b"<html>" + b"x" * 4096 + b"</html>"


def _policy(cap: int) -> dict[str, JsonValue]:
    return {
        "strategies": [HTTP_DECLARED_CRAWLER],
        "extraction": "full",
        "headers": {},
        "limits": {"max_content_length_bytes": cap},
    }


class _CountingFetcher(FetcherDouble):
    """The double answers 413 above the cap it is handed, 200 below it."""

    def __init__(self, fetches: dict[str, int]) -> None:
        self._fetches = fetches
        super().__init__(self._answer)

    async def _answer(self, url, sent, _timeout, cap):
        self._fetches["n"] += 1
        if len(_WIDE_BODY) > cap:
            return {"status": 413, "headers": {"content-type": "text/html"}, "body": b""}
        return {
            "status": 200,
            "headers": {"content-type": "text/html", "cache-control": "max-age=600"},
            "body": _WIDE_BODY,
        }


async def _crawl(cache, fetches, cap: int):
    return await run_http_strategy(_URL, _policy(cap), _CountingFetcher(fetches), content_cache=cache)


@pytest.mark.parametrize(
    ("cap", "replayed"),
    [
        (65536, True),
        (len(_WIDE_BODY) + 1, True),
        # The band includes equality: a `<=` becomes `<` and this row reds.
        (len(_WIDE_BODY), True),
        (len(_WIDE_BODY) - 1, False),
        (512, False),
    ],
)
async def test_the_cap_band_is_crossed_from_both_sides(tmp_path, cap: int, replayed: bool):
    """A body is replayed exactly when it fits the cap, equality included.

    Killer mutant: flipping ``<=`` to ``<`` -- the equal-length row reds.
    """
    fetches = {"n": 0}
    cache = ContentCache(tmp_path)
    await _crawl(cache, fetches, 65536)
    assert fetches["n"] == 1, "the seeding crawl did not fetch"

    result = await _crawl(cache, fetches, cap)

    if replayed:
        assert fetches["n"] == 1, "a fitting body was re-fetched instead of replayed"
        assert result.status == "success", result.status
    else:
        assert fetches["n"] == 2, "a body above the cap was replayed from cache"
        assert result.classification == "payload_too_large", result.classification


async def test_a_refusal_never_evicts_the_stored_entry(tmp_path):
    """The narrow caller declined the body; the wide caller still finds it whole.

    Killer mutant: a refusal that deletes the entry (or keys it on the cap) --
    the wide crawl after the refusal re-fetches and reds here.
    """
    fetches = {"n": 0}
    cache = ContentCache(tmp_path)
    await _crawl(cache, fetches, 65536)

    refused = await _crawl(cache, fetches, 512)
    assert refused.classification == "payload_too_large", refused.classification
    dials_after_refusal = fetches["n"]

    again = await _crawl(cache, fetches, 65536)
    assert fetches["n"] == dials_after_refusal, "the narrow refusal dropped the stored entry"
    assert again.status == "success", again.status


async def test_a_malformed_envelope_is_a_miss_not_a_raise(tmp_path, monkeypatch):
    """A stored payload missing any envelope field re-fetches; the guard refuses it.

    Killer mutant: reading ``cached["body_b64"]`` unguarded -- the replay raises.
    """
    cache = ContentCache(tmp_path)

    async def malformed(key: str) -> dict[str, object]:
        return {"headers": {"content-type": "text/html"}}

    monkeypatch.setattr(cache, "aget", malformed)

    fetches = {"n": 0}
    result = await run_http_strategy(_URL, _policy(65536), _CountingFetcher(fetches), content_cache=cache)

    assert fetches["n"] == 1, "a malformed entry was treated as a hit or the crawl never ran"
    assert result.status == "success", result.status


_ENVELOPE: dict[str, JsonValue] = {
    "status_code": 200,
    "headers": {"content-type": "text/html"},
    "body_b64": "aGk=",
    "final_url": _URL,
    "elapsed_ms": 3,
}


def _without(field: str) -> dict[str, JsonValue]:
    return {key: value for key, value in _ENVELOPE.items() if key != field}


def _admitted(_body_b64: str) -> SerializedResponse:
    """The typed envelope the replay door reads, built through the same admission."""
    envelope = as_serialized_response({**_ENVELOPE, "body_b64": _body_b64})
    assert envelope is not None, "the probe's own envelope was refused"
    return envelope


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(_ENVELOPE, id="complete"),
        pytest.param(_without("body_b64"), id="no-body"),
        pytest.param(_without("status_code"), id="no-status"),
        pytest.param(_without("final_url"), id="no-final-url"),
        pytest.param(_without("headers"), id="no-headers"),
        pytest.param({**_ENVELOPE, "body_b64": 5}, id="body-not-text"),
        pytest.param({**_ENVELOPE, "body_b64": "aGk"}, id="body-unpadded"),
        pytest.param({**_ENVELOPE, "body_b64": "a Gk="}, id="body-not-base64"),
        pytest.param({**_ENVELOPE, "status_code": True}, id="status-not-an-int"),
        pytest.param({**_ENVELOPE, "elapsed_ms": "3"}, id="elapsed-not-an-int"),
        pytest.param({**_ENVELOPE, "headers": {"x": 1}}, id="header-not-text"),
        pytest.param([], id="not-a-mapping"),
        pytest.param(None, id="nothing"),
    ],
)
def test_the_envelope_admits_only_a_complete_record(value: JsonValue):
    """Admission is exact in both directions: a complete record in, a corrupt one out.

    Killer mutant: dropping any single field check below -- that case then admits a
    record the replay door would raise on.
    """
    admitted = as_serialized_response(value)

    if value is _ENVELOPE:
        assert admitted == _ENVELOPE, "a complete envelope was refused or altered"
    else:
        assert admitted is None, "a corrupt entry was admitted for replay"


def test_an_envelope_without_an_elapsed_time_admits_with_zero():
    """A record the writer always stamps still replays when that stamp is absent.

    Killer mutant: requiring ``elapsed_ms`` -- a record written by an older build is
    refused and the crawl re-fetches a page it already holds.
    """
    admitted = as_serialized_response(_without("elapsed_ms"))

    assert admitted is not None, "a complete-enough envelope was refused"
    assert admitted["elapsed_ms"] == 0


def test_a_truncated_body_is_refused_before_the_replay_decodes_it():
    """A truncated or unpadded body would raise at ``b64decode``; the door refuses it.

    Killer mutant: dropping the canonical-encoding check -- ``"aGk"`` admits, and
    the replay that promised not to raise does.
    """
    assert as_serialized_response({**_ENVELOPE, "body_b64": "aGk"}) is None
    assert as_serialized_response({**_ENVELOPE, "body_b64": "aGk="}) is not None


@pytest.mark.parametrize("length", [0, 1, 2, 3, 4, 5])
def test_serialized_body_bytes_counts_the_decoded_body(length: int):
    """The envelope length is computed without decoding; padding is subtracted.

    Killer mutant: dropping ``- padding`` -- every length not a multiple of 3 reds.
    """
    body = base64.b64encode(b"y" * length).decode("ascii")

    assert serialized_body_bytes(_admitted(body)) == length
