"""The capped body reader's boundary matrix: declared, streamed, and absent lengths.

A declaration is a claim the reader checks, never a promise it trusts: exactly at
the cap is admitted, over it refuses, and the stream is bounded either way.
"""

from __future__ import annotations

import httpx
import pytest

from crawlutron_cli import body
from crawlutron_cli.body import BodyTooLarge, read_body

CAP = 4


def _response(payload: bytes, declared: str | None) -> httpx.Response:
    if declared is None:
        return httpx.Response(200, stream=httpx.ByteStream(payload))
    return httpx.Response(200, stream=httpx.ByteStream(payload), headers={"content-length": declared})


def test_a_declared_length_exactly_at_the_cap_is_admitted():
    """Mutant killed: ``declared >= limit``, refusing a body that fits exactly."""
    assert read_body(_response(b"abcd", "4"), CAP) == b"abcd"


def test_a_declared_length_one_over_the_cap_refuses_with_the_numbers():
    """Mutant killed: dropping the declared-length pre-check (the stream would buffer)."""
    with pytest.raises(BodyTooLarge, match="declares 5 bytes, over the 4-byte cap"):
        read_body(_response(b"x", "5"), CAP)


def test_a_declared_length_at_the_cap_still_refuses_a_stream_that_overruns():
    """Mutant killed: trusting the declaration and skipping the streamed cap."""
    with pytest.raises(BodyTooLarge, match="exceeds the 4-byte cap"):
        read_body(_response(b"abcde", "4"), CAP)


def test_a_negative_declared_length_admits_an_in_cap_body():
    """Mutant killed: refusing a body because its declaration is malformed."""
    assert read_body(_response(b"abc", "-1"), CAP) == b"abc"


def test_a_negative_declared_length_never_widens_the_streamed_cap():
    """Mutant killed: reading ``-1`` as an allowance instead of as no declaration."""
    with pytest.raises(BodyTooLarge, match="exceeds the 4-byte cap"):
        read_body(_response(b"abcde", "-1"), CAP)


def test_no_declared_length_still_refuses_a_stream_overrun():
    """Mutant killed: checking only a declared length and never the bytes read."""
    with pytest.raises(BodyTooLarge, match="exceeds the 4-byte cap"):
        read_body(_response(b"abcde", None), CAP)


def test_the_default_cap_is_the_module_constant(monkeypatch):
    """Mutant killed: a hardcoded limit at the call site ignoring ``BODY_CAP``."""
    monkeypatch.setattr(body, "BODY_CAP", 3)
    with pytest.raises(BodyTooLarge, match="exceeds the 3-byte cap"):
        read_body(_response(b"abcd", None))
