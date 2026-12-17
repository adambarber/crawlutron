"""Anonymous metering identity under a declared trusted proxy hop count (#741).

The knob is off by default: the meter keys on the direct peer and reads no forwarded
header. At N>0 the key is the rightmost ``X-Forwarded-For`` entry N hops back.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator

import httpx
import pytest
from starlette.requests import Request
from starlette.responses import Response

from crawlutron.config.env import get_env_count
from crawlutron.runtime import process_state
from crawlutron_rest.api.anonymous_meter_middleware import throttle_anonymous_surfaces
from crawlutron_rest.api.throttle import ANON_MAX_REQUESTS, shared_throttle

_HOPS = "CRAWLUTRON_TRUSTED_PROXY_HOPS"
_PEER = "10.0.0.9"
_XFF = "x-forwarded-for"
_ADMITTED = 200
_REFUSED = 429
_ENABLED = "hatch CRAWLUTRON_TEST_HATCH_COUNT_PROBE='[REDACTED]'"


@pytest.fixture(autouse=True)
def _fresh_meter() -> Iterator[None]:
    """Every test starts from an empty meter, so residence counts are its own."""
    process_state.reset_all_process_state()
    yield
    process_state.reset_all_process_state()


def _request(headers: dict[str, str] | None = None) -> Request:
    """A built HTTP request whose direct peer is always ``_PEER``."""
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "path": "/v1/jobs",
        "raw_path": b"/v1/jobs",
        "headers": httpx.Headers(headers or {}).raw,
        "client": (_PEER, 1234),
        "server": ("test", 80),
        "scheme": "http",
        "query_string": b"",
        "root_path": "",
    }
    return Request(scope)


async def _meter(headers: dict[str, str] | None = None) -> int:
    """Drive the anonymous middleware once: the admitted status, or the refusal's."""

    async def call_next(_request: Request) -> Response:
        return Response(status_code=_ADMITTED)

    response = await throttle_anonymous_surfaces(_request(headers), call_next)
    return response.status_code


async def _burst(header_sets: list[dict[str, str] | None]) -> list[int]:
    """The status of one metered request per entry, in order."""
    return [await _meter(headers) for headers in header_sets]


async def test_knob_off_ignores_a_spoofed_forwarded_header(monkeypatch: pytest.MonkeyPatch):
    """Off is byte-identical to no header: one peer bucket, spoofing buys no fresh budget."""
    monkeypatch.delenv(_HOPS, raising=False)
    plain = await _burst([None for _ in range(ANON_MAX_REQUESTS + 1)])
    process_state.reset_all_process_state()
    spoofed = await _burst(
        [{_XFF: f"198.51.100.{i % 250}, 203.0.113.{i % 250}"} for i in range(ANON_MAX_REQUESTS + 1)]
    )
    assert spoofed == plain
    assert spoofed[-1] == _REFUSED and spoofed[:-1] == [_ADMITTED] * ANON_MAX_REQUESTS
    assert shared_throttle().residence() == 1, "the spoofed headers minted extra buckets"


async def test_knob_one_meters_the_rightmost_entry(monkeypatch: pytest.MonkeyPatch):
    """One hop: the rightmost entry is the identity, whatever the chain to its left says."""
    monkeypatch.setenv(_HOPS, "1")
    assert await _meter({_XFF: "198.51.100.1, 203.0.113.7"}) == _ADMITTED
    assert await _meter({_XFF: "198.51.100.2, 203.0.113.7"}) == _ADMITTED
    assert shared_throttle().residence() == 1, "the same rightmost entry must share one bucket"
    assert await _meter({_XFF: "198.51.100.2, 203.0.113.8"}) == _ADMITTED
    assert shared_throttle().residence() == 2


async def test_declared_hops_count_back_from_the_rightmost_entry(monkeypatch: pytest.MonkeyPatch):
    """Two hops: the entry two back is the identity, not the rightmost one."""
    monkeypatch.setenv(_HOPS, "2")
    assert await _meter({_XFF: "192.0.2.1, 203.0.113.7, 198.51.100.9"}) == _ADMITTED
    assert await _meter({_XFF: "192.0.2.2, 203.0.113.7, 198.51.100.10"}) == _ADMITTED
    assert shared_throttle().residence() == 1
    assert await _meter({_XFF: "192.0.2.2, 203.0.113.8, 198.51.100.10"}) == _ADMITTED
    assert shared_throttle().residence() == 2


async def test_absent_or_malformed_header_falls_back_to_the_peer(monkeypatch: pytest.MonkeyPatch):
    """No entry means the direct peer -- never a shared bucket the header could name."""
    monkeypatch.setenv(_HOPS, "1")
    for headers in (None, {}, {_XFF: ""}, {_XFF: "   "}, {_XFF: ",,,"}, {_XFF: "198.51.100.1,"}):
        assert await _meter(headers) == _ADMITTED, headers
    assert shared_throttle().residence() == 1, "a malformed header minted a bucket of its own"
    assert await _meter({_XFF: "198.51.100.5"}) == _ADMITTED
    assert shared_throttle().residence() == 2, "a usable header must still key its own bucket"


async def test_hops_beyond_the_chain_fall_back_to_the_leftmost_entry(monkeypatch: pytest.MonkeyPatch):
    """A declared hop count longer than the chain resolves leftmost, never an index error."""
    monkeypatch.setenv(_HOPS, "5")
    assert await _meter({_XFF: "192.0.2.4, 198.51.100.9"}) == _ADMITTED
    assert await _meter({_XFF: "192.0.2.4, 203.0.113.9"}) == _ADMITTED
    assert shared_throttle().residence() == 1, "both chains share the leftmost entry"
    assert await _meter({_XFF: "192.0.2.5, 203.0.113.9"}) == _ADMITTED
    assert shared_throttle().residence() == 2


def test_the_count_door_warns_once_per_enabled_value(caplog: pytest.LogCaptureFixture, monkeypatch):
    """The numeric hatch warns once per distinct enabled value and never re-parses it."""
    probe = "CRAWLUTRON_TEST_HATCH_COUNT_PROBE"
    monkeypatch.setenv(probe, "2")
    with caplog.at_level(logging.WARNING):
        assert get_env_count(probe, 0, logger_name=__name__, warning="hatch %s=%r") == 2
        assert get_env_count(probe, 0, logger_name=__name__, warning="hatch %s=%r") == 2
    assert [record.getMessage() for record in caplog.records].count(_ENABLED) == 1


def test_the_count_door_is_silent_when_disabled_or_malformed(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    """Zero and garbage neither trust anything nor warn about an enabled hatch."""
    probe = "CRAWLUTRON_TEST_HATCH_COUNT_SILENT"
    monkeypatch.setenv(probe, "0")
    with caplog.at_level(logging.WARNING):
        assert get_env_count(probe, 0, logger_name=__name__, warning="hatch %s=%r") == 0
    assert not [record for record in caplog.records if record.getMessage().startswith("hatch")]
    monkeypatch.setenv(probe, "-3")
    with caplog.at_level(logging.WARNING):
        assert get_env_count(probe, 0, logger_name=__name__, warning="hatch %s=%r") == 0
    assert not [record for record in caplog.records if record.getMessage().startswith("hatch")]


def test_a_later_callers_default_and_floor_are_honored(monkeypatch: pytest.MonkeyPatch) -> None:
    """The memo keys on the full decision tuple, so a second caller is never stale-cached."""
    probe = "CRAWLUTRON_TEST_HATCH_COUNT_DIFF"
    monkeypatch.delenv(probe, raising=False)
    assert get_env_count(probe, 0, logger_name=__name__, warning="hatch %s=%r") == 0
    assert get_env_count(probe, 7, logger_name=__name__, warning="hatch %s=%r") == 7
    monkeypatch.setenv(probe, "-3")
    assert get_env_count(probe, 0, logger_name=__name__, warning="hatch %s=%r", lo=0) == 0
    assert get_env_count(probe, 0, logger_name=__name__, warning="hatch %s=%r", lo=-5) == -3
