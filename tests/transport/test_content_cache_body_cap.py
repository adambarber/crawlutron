"""A replay honours the caller's body cap, never the stored body's.

New seam: the cache's replay discipline for oversized bodies, wider than any row
``test_content_cache.py`` carried before -- nothing was moved out of that module.
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from crawlutron.admission.policy import read_policy
from crawlutron.models.fetch_envelope import SerializedResponse, as_serialized_response
from crawlutron.models.json_value import JsonValue
from crawlutron.transport.content_cache import ContentCache
from crawlutron.transport.http import http_strategy_result
from crawlutron.transport.http_response import serialized_body_bytes
from crawlutron.transport.strategy_request import StrategyRequest
from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from safe_url.host_policy import HostPolicy
from tests._fetch_doubles import FetcherDouble
from tests._fetcher_factories import run_http_strategy
from tests._policy_factories import canonical

_URL = "http://example.com/wide-body"
_WIDE_BODY = b"<html>" + b"x" * 4096 + b"</html>"


async def _stored_miss(tmp_path, stored, message: str):
    """Crawl over one planted stored value and assert it misses and re-fetches."""
    fetches = {"n": 0}
    planted = _StoredValue(tmp_path, stored)
    result = await _crawl(planted, fetches, 65536)
    assert planted.asked is not None, "the replay never consulted the cache"
    assert fetches["n"] == 1, message
    assert result.status == "success", result.status
    return result


def _policy(cap: int) -> dict[str, JsonValue]:
    return {
        "strategies": [HTTP_DECLARED_CRAWLER],
        "extraction": "full",
        "headers": {},
        "limits": {"max_content_length_bytes": cap},
    }


class _CountingBase(FetcherDouble):
    """Base for counting fetchers: store counters and delegate to ``_answer``."""

    def __init__(self, fetches: dict[str, int]) -> None:
        self._fetches = fetches
        super().__init__(self._answer)

    def _count_dial(self) -> None:
        """Record one outbound dial."""
        self._fetches["n"] += 1


class _CountingFetcher(_CountingBase):
    """The double answers 413 above the cap it is handed, 200 below it."""

    async def _answer(self, url, sent, _timeout, cap):
        self._count_dial()
        if len(_WIDE_BODY) > cap:
            return {"status": 413, "headers": {"content-type": "text/html"}, "body": b""}
        return {
            "status": 200,
            "headers": {"content-type": "text/html", "cache-control": "max-age=600"},
            "body": _WIDE_BODY,
        }


async def _crawl(cache, fetches, cap: int):
    return await run_http_strategy(_URL, _policy(cap), _CountingFetcher(fetches), content_cache=cache)


class _ValidatorFetcher(_CountingBase):
    """200 with an ETag and the wide body; 304 whenever the request names that ETag."""

    def __init__(self, fetches: dict[str, int], headers: dict[str, str]) -> None:
        self._headers = headers
        super().__init__(fetches)

    async def _answer(self, url, sent, _timeout, cap):
        self._count_dial()
        if any(key.lower() == "if-none-match" for key in sent):
            self._fetches["conditional"] += 1
            return {"status": 304, "headers": {"etag": '"v1"'}, "body": b""}
        return {"status": 200, "headers": self._headers, "body": _WIDE_BODY}


async def test_the_cap_gate_sits_above_the_304_arm(tmp_path):
    """An oversized stored body is refused BEFORE revalidation, so a 304 never replays it.

    Killer mutant: relocating the gate into ``_replay_cached_body`` -- the narrow caller
    then revalidates and the 304 arm rebuilds a body above its cap.
    """
    fetches = {"n": 0, "conditional": 0}
    cache = ContentCache(tmp_path)
    revalidating = {"content-type": "text/html", "cache-control": "no-cache", "etag": '"v1"'}
    await run_http_strategy(
        _URL, _policy(65536), _ValidatorFetcher(fetches, revalidating), content_cache=cache
    )
    assert fetches["n"] == 1, "the seeding crawl did not fetch"

    await run_http_strategy(_URL, _policy(512), _ValidatorFetcher(fetches, revalidating), content_cache=cache)

    assert fetches["conditional"] == 0, "a caller revalidated a body above its own cap"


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


async def test_a_corrupt_stored_value_is_a_miss_not_a_raise(tmp_path):
    """A stored value that is not an envelope re-fetches; admission refuses it.

    Killer mutant: dropping the admission's shape checks -- the replay reads a field
    of the corrupt value and raises instead of a miss.
    """
    await _stored_miss(
        tmp_path,
        {"headers": {"content-type": "text/html"}},
        "a malformed entry was served instead of re-fetched",
    )


async def test_a_stored_entry_that_cannot_be_readmitted_is_a_miss(tmp_path):
    """An entry whose final URL no longer admits re-fetches, never raises mid-replay.

    Killer mutant: dropping the re-admission at the cache boundary -- the replay's
    ``NormalizedUrl`` raise escapes the crawl and the row reds on a failed status.
    """
    await _stored_miss(
        tmp_path,
        {**_ENVELOPE, "final_url": ""},
        "an unreadable entry was replayed instead of re-fetched",
    )


_ENVELOPE: dict[str, JsonValue] = {
    "status_code": 200,
    "headers": {"content-type": "text/html"},
    "body_b64": "aGk=",
    "final_url": _URL,
    "elapsed_ms": 3,
}


class _StoredValue(ContentCache):
    """A cache holding one planted value: the replay's read edge, without a disk write."""

    def __init__(self, directory: Path, value: JsonValue) -> None:
        super().__init__(directory)
        self._planted = value
        self.asked: str | None = None

    async def aget(self, key: str) -> JsonValue | None:
        self.asked = key
        return self._planted


def _without(field: str) -> dict[str, JsonValue]:
    return {key: value for key, value in _ENVELOPE.items() if key != field}


def _admitted(_body_b64: str) -> SerializedResponse:
    """The typed envelope the replay door reads, built through the same admission."""
    envelope = as_serialized_response({**_ENVELOPE, "body_b64": _body_b64})
    assert envelope is not None, "the probe's own envelope was refused"
    return envelope


@pytest.mark.parametrize(
    ("value", "admitted"),
    [
        # The expectation rides in the parametrization: inferring it from object
        # identity against one module constant would mis-read any equal copy.
        pytest.param(_ENVELOPE, True, id="complete"),
        pytest.param(dict(_ENVELOPE), True, id="complete-equal-copy"),
        pytest.param(_without("body_b64"), False, id="no-body"),
        pytest.param(_without("status_code"), False, id="no-status"),
        pytest.param(_without("final_url"), False, id="no-final-url"),
        pytest.param(_without("headers"), False, id="no-headers"),
        pytest.param({**_ENVELOPE, "body_b64": 5}, False, id="body-not-text"),
        pytest.param({**_ENVELOPE, "body_b64": "aGk"}, False, id="body-unpadded"),
        pytest.param({**_ENVELOPE, "body_b64": "a Gk="}, False, id="body-not-base64"),
        pytest.param({**_ENVELOPE, "status_code": True}, False, id="status-not-an-int"),
        pytest.param({**_ENVELOPE, "elapsed_ms": "3"}, False, id="elapsed-not-an-int"),
        pytest.param({**_ENVELOPE, "elapsed_ms": None}, False, id="elapsed-explicitly-null"),
        pytest.param({**_ENVELOPE, "body_b64": "===="}, False, id="body-four-pads"),
        pytest.param({**_ENVELOPE, "headers": {"x": 1}}, False, id="header-not-text"),
        pytest.param([], False, id="not-a-mapping"),
        pytest.param(None, False, id="nothing"),
    ],
)
def test_the_envelope_admits_only_a_complete_record(value: JsonValue, admitted: bool):
    """Admission is exact in both directions: a complete record in, a corrupt one out.

    Killer mutant: dropping any single field check below -- that case then admits a
    record the replay door would raise on.
    """
    result = as_serialized_response(value)

    if admitted:
        assert result == _ENVELOPE, "a complete envelope was refused or altered"
    else:
        assert result is None, "a corrupt entry was admitted for replay"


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

    Killer mutant: dropping the canonical-encoding match -- ``"aGk"`` admits, and
    the replay that promised not to raise does.
    """
    assert as_serialized_response({**_ENVELOPE, "body_b64": "aGk"}) is None
    assert as_serialized_response({**_ENVELOPE, "body_b64": "aGk="}) is not None


def test_a_body_using_the_whole_alphabet_admits():
    """``+`` and ``/`` are base64 too: a 3-byte body of them must not be refused.

    Killer mutant: a check that strips the two punctuation chars before ``isalnum`` --
    ``++//`` then reads as empty and a legitimate body is dropped on every read.
    """
    body = base64.b64encode(b"\xfb\xff\xbf").decode("ascii")

    assert as_serialized_response({**_ENVELOPE, "body_b64": body}) is not None
    assert serialized_body_bytes(_admitted(body)) == 3


def test_a_char_outside_the_alphabet_is_refused():
    """``-`` is urlsafe base64, not base64: refuse it rather than decode junk later.

    Killer mutant: dropping the alphabet membership test -- ``ab-d`` admits with the
    right length, and the replay decodes a body the origin never sent.
    """
    assert as_serialized_response({**_ENVELOPE, "body_b64": "ab-d"}) is None
    assert as_serialized_response({**_ENVELOPE, "body_b64": "abcd"}) is not None


async def test_a_callers_policy_is_re_admitted_before_a_warm_body_is_served(tmp_path):
    """A body stored under one policy is not served to a caller that denies its host.

    Killer mutant: re-admitting with an always-admitting policy instead of
    ``ctx.host_policy`` -- the replayed body then raises ``host_denied`` out of the crawl.
    """
    fetches = {"n": 0}
    cache = ContentCache(tmp_path)
    await _crawl(cache, fetches, 65536)
    seeded = fetches["n"]
    denying = HostPolicy.from_strings("", "example.com")
    request = StrategyRequest(
        original_url=_URL,
        normalized_url=canonical(_URL),
        strategy=HTTP_DECLARED_CRAWLER,
        policy=read_policy(_policy(65536)),
        host_policy=denying,
    )

    await http_strategy_result(request=request, http_fetcher=_CountingFetcher(fetches), content_cache=cache)

    assert fetches["n"] == seeded + 1, "a host the caller denies was served from its own warm cache"


@pytest.mark.parametrize("length", [0, 1, 2, 3, 4, 5])
def test_serialized_body_bytes_counts_the_decoded_body(length: int):
    """The envelope length is computed without decoding; padding is subtracted.

    Killer mutant: dropping ``- padding`` -- every length not a multiple of 3 reds.
    """
    body = base64.b64encode(b"y" * length).decode("ascii")

    assert serialized_body_bytes(_admitted(body)) == length
