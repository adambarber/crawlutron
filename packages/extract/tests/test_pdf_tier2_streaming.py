"""Tier-2 streams page layouts one at a time and bounds retained resources."""

from __future__ import annotations

import tracemalloc

import crawlutron_extract.pdf_pass as pdf_pass
from crawlutron_extract import ExtractLimits
from tests._clocks import advance_clock, arrange_clock


def _run_tier2(monkeypatch, layouts, process, limits):
    """Extract through substituted tier-2 seams, returning text, flags, truncated."""
    monkeypatch.setattr(pdf_pass, "_page_layouts", layouts)
    monkeypatch.setattr(pdf_pass, "_tier2_page", process)
    text, _quality, flags, _tables, _degraded, truncated = pdf_pass._tier2_extract(b"%PDF-1.4", limits)
    return text, flags, truncated


def test_tier2_interleaves_each_layout_with_its_processing(monkeypatch):
    """Cap 2 over 3 pages: yield0 process0 yield1 process1 yield2, never drained first."""
    events: list[str] = []
    yields: list[int] = []
    processed: list[int] = []
    breaches: list[str] = []

    def layouts(*_args: object, **_kwargs: object):
        for index in range(3):
            yields.append(index)
            events.append(f"yield{index}")
            if len(yields) > len(processed) + 2:
                breaches.append(f"yield{len(yields)} after process{len(processed)}")
            yield object()

    def process(page: object, cap: int):
        index = len(processed)
        processed.append(index)
        events.append(f"process{index}")
        return f"__page {index}__", [], False, False

    text, flags, truncated = _run_tier2(monkeypatch, layouts, process, ExtractLimits(max_pdf_pages=2))
    assert events == ["yield0", "process0", "yield1", "process1", "yield2"]
    assert breaches == []
    assert len(yields) <= len(processed) + 2
    assert text == "__page 0__\n__page 1__"
    assert truncated is True
    assert "pdf_pages_capped" in flags


def test_tier2_peak_memory_is_bounded_across_many_large_layouts(monkeypatch):
    """Ten 512 KiB fake layouts never coexist: peak stays near one payload."""
    payload_size = 512 * 1024
    page_count = 10

    def layouts(*_args: object, **_kwargs: object):
        return (bytearray(payload_size) for _ in range(page_count))

    def process(page: bytearray, cap: int):
        assert len(page) == payload_size
        return "page text", [], False, False

    tracemalloc.start()
    try:
        text = _run_tier2(monkeypatch, layouts, process, ExtractLimits(max_pdf_pages=page_count))[0]
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert text == "\n".join(["page text"] * page_count)
    assert peak <= payload_size + 64 * 1024, peak


def test_tier2_disables_caching_for_document_and_resource_manager(monkeypatch):
    """Both pdfminer caches stay off so a large document cannot retain objects."""
    rm_caching: list[bool] = []
    page_caching: list[bool] = []
    real_manager = pdf_pass.PDFResourceManager

    def manager(caching: bool = True):
        rm_caching.append(bool(caching))
        return real_manager(caching=caching)

    def get_pages(*args: object, **kwargs: object):
        page_caching.append(bool(kwargs.get("caching", True)))
        return iter(())

    monkeypatch.setattr(pdf_pass, "PDFResourceManager", manager)
    monkeypatch.setattr(pdf_pass.PDFPage, "get_pages", get_pages)
    assert list(pdf_pass._page_layouts(b"%PDF-1.4", ExtractLimits())) == []
    assert rm_caching == [False]
    assert page_caching == [False]


def test_tier2_keeps_recovered_text_when_a_later_page_fails(monkeypatch):
    """A pull failure after good pages marks partial and keeps the recovered text."""

    def layouts(*_args: object, **_kwargs: object):
        yield object()
        raise RuntimeError("broken later page")

    def process(page: object, cap: int):
        return "recovered page text", [], False, False

    text, flags, truncated = _run_tier2(monkeypatch, layouts, process, ExtractLimits())
    assert text == "recovered page text"
    assert truncated is True
    assert "pdf_encoding_partial" in flags


def test_tier2_stops_between_pull_and_process_when_pull_spends_deadline(monkeypatch):
    """The pull's own work can spend the deadline before its layout is processed."""
    state, clock = arrange_clock()
    monkeypatch.setattr(pdf_pass, "_now", clock)
    processed: list[object] = []

    def layouts(*_args: object, **_kwargs: object):
        yield object()
        advance_clock(state, 100.0)
        yield object()

    def process(page: object, cap: int):
        processed.append(page)
        return "first page text", [], False, False

    text, flags, truncated = _run_tier2(
        monkeypatch, layouts, process, ExtractLimits(deadline=state["now"] + 50.0)
    )
    assert len(processed) == 1
    assert text == "first page text"
    assert "pdf_deadline_exceeded" in flags
    assert truncated is True
