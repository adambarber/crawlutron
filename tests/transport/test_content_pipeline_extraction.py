"""The shared pipeline parses through the one bounded offload door.

``extract_sync`` must take a document slot, the pool and the resolved caps.
"""

from __future__ import annotations

import threading
from dataclasses import replace

import crawlutron_extract
from crawlutron.transport.content_pipeline import ExtractionJob, extract_sync
from crawlutron_extract import Extraction
from crawlutron_extract.limits import ExtractLimits
from tests._office_container_harnesses import DOCX_TYPE, _make_docx

#: Sentinels no package default carries, so the assertion can only pass from the read.
_CAPPED_MARKDOWN = 4_321
_CAPPED_PDF_CHARS = 987


def _job(content: bytes) -> ExtractionJob:
    """One DOCX through the shared pipeline, in the shape both strategies build."""
    return ExtractionJob(
        content=content,
        content_type=DOCX_TYPE,
        decoded="",
        final_url=None,
        default_method="office",
        markdown=True,
    )


def test_a_real_docx_through_the_pipeline_keeps_its_text():
    """The door this pipeline now uses returns the same text the package returns."""
    extracted = extract_sync(_job(_make_docx()))

    assert "Hello World" in extracted.text
    assert extracted.markdown is not None and "Heading One" in extracted.markdown
    assert extracted.extraction_method == "office"


def test_extract_sync_hands_the_engine_caps_to_the_document_pool(monkeypatch):
    """The parse runs on the document pool with the engine's caps.

    Kills the mutant that passes ``ExtractLimits()`` instead of the constants:
    the sentinels below are read from the module, not from the package defaults.
    """
    seen: list[tuple[str, object]] = []

    def parse(
        body: bytes,
        content_type: str,
        *,
        url: str | None = None,
        limits: object = None,
        selectors: object | None = None,
    ) -> Extraction:
        seen.append((threading.current_thread().name, limits))
        return Extraction(text="kept")

    monkeypatch.setattr(crawlutron_extract, "extract", parse)
    from crawlutron.transport import content_pipeline

    monkeypatch.setattr(content_pipeline, "DEFAULT_EXTRACTION_MAX_MARKDOWN", _CAPPED_MARKDOWN)
    monkeypatch.setattr(content_pipeline, "DEFAULT_EXTRACTION_PDF_PAGE_CHARS", _CAPPED_PDF_CHARS)

    extract_sync(_job(_make_docx()))

    assert len(seen) == 1, "the pipeline parse did not run once"
    assert seen[0][0].startswith("doc-parse"), "the pipeline bypassed the document pool"
    limits = seen[0][1]
    assert isinstance(limits, ExtractLimits)
    # The door stamps its own deadline on top; the caps are what this row reads.
    assert replace(limits, deadline=None) == ExtractLimits(
        max_markdown_chars=_CAPPED_MARKDOWN, max_pdf_page_chars=_CAPPED_PDF_CHARS
    ), "the pipeline did not read the extraction caps"
