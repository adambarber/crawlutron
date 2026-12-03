"""Tier-2 bounds its per-page character walk, so one hostile page cannot multiply work.

The page COUNT is already capped by max_pdf_pages; this is the second dimension: a
single page carrying a char bomb is stopped at max_pdf_page_chars and says so.
"""

from __future__ import annotations

import io

from pdfminer.high_level import extract_pages
from pdfminer.layout import LAParams, LTChar

import crawlutron_extract.pdf_pass as pdf_pass
from crawlutron_extract import ExtractLimits, extract

#: Tier-1 finds no text here, so the pdfminer tier-2 path is the one under test.
_PDF = "packages/extract/tests/fixtures/jo.pdf"
_CAPPED_FLAG = "pdf_page_chars_capped"
_WIDE = 10**6
_CAP = 5
#: One char past the cap is read, so "exactly at the ceiling" and "over it" differ.
_MAX_VISITS = _CAP + 1


def _tier2_pdf() -> bytes:
    with open(_PDF, "rb") as handle:
        return handle.read()


def _first_page():
    """The parsed page, materialised so pdfminer's own layout calls are already done."""
    return next(iter(extract_pages(io.BytesIO(_tier2_pdf()), laparams=LAParams())))


def test_the_tier2_walk_reads_at_most_one_char_past_the_cap(monkeypatch):
    """Kills the mutant passing the walk an unbounded cap: it then reads the whole
    page and this assert names the walk that stopped bounding itself."""
    page = _first_page()
    reads: list[int] = []
    real_get_text = LTChar.get_text

    def counting_get_text(self) -> str:
        reads.append(1)
        return real_get_text(self)

    monkeypatch.setattr(LTChar, "get_text", counting_get_text)
    text, _grids, _degraded, capped = pdf_pass._tier2_page(page, _CAP)

    assert capped is True
    assert text
    assert len(reads) <= _MAX_VISITS, f"the walk read {len(reads)} chars on a page capped at {_CAP}"


def test_a_tier2_page_past_the_char_cap_is_capped_and_flagged():
    """The operator cap reaches the public door: the result is capped and says so."""
    result = extract(_tier2_pdf(), "application/pdf", limits=ExtractLimits(max_pdf_page_chars=_CAP))

    assert _CAPPED_FLAG in result.flags
    assert result.truncated is True


def test_a_capped_page_emits_less_text_than_the_uncapped_parse():
    """The cap trims the page, it does not merely annotate the result."""
    capped = extract(_tier2_pdf(), "application/pdf", limits=ExtractLimits(max_pdf_page_chars=20))
    whole = extract(_tier2_pdf(), "application/pdf", limits=ExtractLimits(max_pdf_page_chars=_WIDE))

    assert 0 < len(capped.text) < len(whole.text)


def test_a_page_under_the_declared_cap_is_not_flagged():
    """The default ceiling leaves an ordinary page alone and its text intact."""
    result = extract(_tier2_pdf(), "application/pdf")

    assert _CAPPED_FLAG not in result.flags
    assert "み" in result.text
