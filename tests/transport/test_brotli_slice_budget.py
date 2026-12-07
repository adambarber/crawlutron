"""The brotli streaming budget census: every process() slice is asked for only the budget still left."""

import brotli
import pytest

from crawlutron.transport.decompression import DecompressionTooLargeError, decompress_body


def _slice_budgets(monkeypatch: pytest.MonkeyPatch, body: bytes, cap: int) -> list[int]:
    """The ``size`` argument of every ``process`` call for one bounded ``brotli`` decode."""
    sizes: list[int] = []

    class SliceRecorder:
        def process(self, data, size, /):
            sizes.append(size)
            return b"Z" * 4_000

        def is_finished(self):
            return False

    monkeypatch.setattr(brotli, "Decompressor", SliceRecorder)
    with pytest.raises(DecompressionTooLargeError):
        decompress_body(body, "br", max_output_bytes=cap)
    return sizes


def _assert_the_budget_shrank(sizes: list[int], cap: int) -> None:
    """Each ``process`` call is asked for only the budget still left, so the sizes fall."""
    assert len(sizes) > 1, f"one slice for the whole budget: {sizes}"
    assert max(sizes) <= cap + 1, f"a slice asked for {max(sizes)} of a {cap + 1} budget"
    assert sizes == sorted(sizes, reverse=True), f"a slice asked for more than an earlier slice: {sizes}"
    assert sizes[-1] < sizes[0], f"every slice asked for the whole budget, never the remainder: {sizes}"


def test_the_brotli_stream_consults_the_cap_on_every_slice(monkeypatch):
    # Structural pin for the streaming API: a body spanning several step-sized slices must shrink the size
    # argument as output accumulates. A constant size asks for no bound at all on every call.
    cap = 10_000
    _assert_the_budget_shrank(_slice_budgets(monkeypatch, b"\x00" * 40_000, cap), cap)


def test_the_brotli_drain_loop_consults_the_cap_too(monkeypatch):
    # A body shorter than one step never fills the budget, so the drain loop runs instead; its size
    # argument has to shrink the same way, or a bound held back by process() is released all at once.
    cap = 10_000
    _assert_the_budget_shrank(_slice_budgets(monkeypatch, b"\x00" * 64, cap), cap)
