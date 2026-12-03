"""Decompression bounded edges: the flush bound, bomb rejection, and the streaming drain loop.

An attacker-facing surface: malformed input and output that exceeds the configured bound
must refuse with typed errors, never expand unbounded.
"""

from __future__ import annotations

import zlib

import brotli
import pytest

from crawlutron.transport.decompression import (
    DecompressionError,
    DecompressionTooLargeError,
    decompress_body,
    decompress_bounded,
)

_CAP = 10_000


def test_flush_exceeds_cap_raises_too_large():
    """A decompressor whose flush() pushes output past the cap raises at the flush bound."""

    class FlushBomb:
        unconsumed_tail = b""
        eof = True
        unused_data = b""

        def decompress(self, data, max_length):
            return b""

        def flush(self):
            return b"X" * (_CAP + 1)

    with pytest.raises(DecompressionTooLargeError):
        decompress_bounded(FlushBomb, b"payload", _CAP, allow_concatenated=False)


def test_decompressor_raising_mid_stream_is_a_typed_error():
    """A decompressor that raises mid-stream becomes DecompressionError, never a codec
    exception leaking through to the caller."""

    class Breaking:
        unconsumed_tail = b""
        eof = False
        unused_data = b""

        def decompress(self, data, max_length):
            raise zlib.error("broken stream")

        def flush(self):
            return b""

    with pytest.raises(DecompressionError):
        decompress_bounded(Breaking, b"payload", _CAP, allow_concatenated=False)


def test_truncated_gzip_is_a_typed_error():
    """A truncated gzip stream is a typed DecompressionError at the caller door."""
    import gzip

    body = gzip.compress(b"hello")[:-2]
    with pytest.raises(DecompressionError):
        decompress_body(body, "gzip", max_output_bytes=_CAP)


def test_brotli_drain_loop_produces_tail_data(monkeypatch):
    """A streaming brotli decoder that is not finished after the input is exhausted is
    drained with empty process() slices, exercising the drain loop."""

    class DrainStream:
        def __init__(self):
            self.calls = 0

        def process(self, data, size, /):
            self.calls += 1
            if data == b"":
                return b"drained-tail"
            return b"head"

        def is_finished(self):
            return self.calls > 1

    monkeypatch.setattr(brotli, "Decompressor", DrainStream)
    assert decompress_body(b"x", "br", max_output_bytes=_CAP) == b"head" + b"drained-tail"


def test_brotli_drain_yields_empty_stops_loop(monkeypatch):
    """A streaming decoder whose drain slice returns empty stops the drain loop."""

    class EmptyDrain:
        def __init__(self):
            self.calls = 0

        def process(self, data, size, /):
            self.calls += 1
            return b""

        def is_finished(self):
            return False

    monkeypatch.setattr(brotli, "Decompressor", EmptyDrain)
    assert decompress_body(b"x", "br", max_output_bytes=_CAP) == b""
