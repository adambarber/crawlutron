"""#355/#2037: ``serialize_response`` must encode the body in bounded chunks.

The deterministic pin is the per-call encode census; the peak ceiling is only a
coarse guard, because chunked ``str +=`` peak moves with allocator state.
"""

from __future__ import annotations

import base64
import dataclasses
import gc
import tracemalloc

import pytest

from crawlutron.transport import http_response
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl

#: Pinned literal, not a read of the production constant: the guard states its own bound.
_CHUNK = 3 * 64 * 1024


@dataclasses.dataclass
class _Resp:
    """Minimal fetcher-response shape ``serialize_response`` reads."""

    body: bytes
    status_code: int = 200
    headers: dict[str, str] = dataclasses.field(
        default_factory=lambda: {"content-type": "application/octet-stream"}
    )
    final_url: NormalizedUrl = dataclasses.field(
        default_factory=lambda: NormalizedUrl("http://example.com/final", policy=HostPolicy.unrestricted())
    )
    elapsed_ms: int = 5


class _Base64Census:
    """The ``base64`` door with ``b64encode`` recording every input's size."""

    def __init__(self) -> None:
        self.sizes: list[int] = []

    def b64encode(self, s: bytes, altchars: bytes | None = None) -> bytes:
        self.sizes.append(len(s))
        return base64.b64encode(s, altchars)

    def b64decode(self, s: bytes, altchars: bytes | None = None, validate: bool = False) -> bytes:
        return base64.b64decode(s, altchars, validate)


def _encoded_body(monkeypatch: pytest.MonkeyPatch, body: bytes) -> tuple[list[int], str]:
    """``(per-call input sizes, body_b64)`` for one ``serialize_response`` run."""
    census = _Base64Census()
    monkeypatch.setattr(http_response, "base64", census)
    return census.sizes, http_response.serialize_response(_Resp(body=body))["body_b64"]


def test_the_body_is_encoded_in_bounded_chunks(monkeypatch):
    """Kills the whole-body mutant: one ``b64encode`` call carrying all ``n`` bytes.

    Chunking is the mechanism, so the call census pins it, not the allocator-dependent peak.
    """
    n = 2 * _CHUNK + 7
    body = b"x" * n
    sizes, encoded = _encoded_body(monkeypatch, body)
    assert len(sizes) > 1, f"one call for {n} bytes: {sizes}"
    assert max(sizes) <= _CHUNK, f"a call asked for {max(sizes)} bytes, over the {_CHUNK} chunk"
    assert sum(sizes) == n, "every byte must be encoded exactly once"
    assert encoded == base64.b64encode(body).decode("ascii")


def test_a_body_of_exactly_one_chunk_is_one_call(monkeypatch):
    """Boundary: the ceiling is inclusive and no trailing empty call is made."""
    assert _encoded_body(monkeypatch, b"y" * _CHUNK)[0] == [_CHUNK]


def test_a_body_one_byte_past_a_chunk_splits_into_two_calls(monkeypatch):
    """Boundary: one byte past the ceiling must open a second bounded call."""
    assert _encoded_body(monkeypatch, b"y" * (_CHUNK + 1))[0] == [_CHUNK, 1]


def test_an_empty_body_encodes_with_no_call(monkeypatch):
    """Adversarial input: an empty body must not fabricate an encode call."""
    sizes, encoded = _encoded_body(monkeypatch, b"")
    assert sizes == []
    assert encoded == ""


def test_b64_encode_peak_stays_under_a_coarse_ceiling():
    """Coarse regression guard: chunked measures ~1.56x, one-shot ~2.67x.

    The call census above is the mechanism pin; this ceiling cannot separate them.
    """
    n = 1024 * 1024
    body = b"x" * n  # allocated before the probe; encode-time allocations are traced
    # Pre-warm the URL's lazy policy graph OUTSIDE the traced window: the probe
    # measures the encode, not first-touch construction of the default factory.
    _warm = NormalizedUrl("http://example.com/final", policy=HostPolicy.unrestricted())
    del _warm
    gc.collect()
    tracemalloc.start()
    envelope = http_response.serialize_response(_Resp(body=body))
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert len(envelope["body_b64"]) == 4 * ((n + 2) // 3)
    assert envelope["body_b64"] == base64.b64encode(body).decode("ascii")
    assert peak < 3.0 * n, f"peak {peak} vs body {n}"
