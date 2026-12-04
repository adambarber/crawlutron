"""The shared pipeline parses through the one bounded offload door.

``extract_sync`` must take a document slot, the pool and the resolved caps.
"""

from __future__ import annotations

import threading

import crawlutron_extract
from crawlutron.config.settings import CrawlerSettings
from crawlutron.transport.content_pipeline import ExtractionJob, extract_sync
from crawlutron_extract import Extraction
from crawlutron_extract.limits import ExtractLimits
from tests._office_container_harnesses import DOCX_TYPE, _make_docx

#: Caps no default carries, so the assertion can only pass from the settings.
_CAPPED = CrawlerSettings(extraction_max_markdown=4_321, extraction_pdf_page_chars=987)


def _job(content: bytes, settings: CrawlerSettings | None = None) -> ExtractionJob:
    """One DOCX through the shared pipeline, in the shape both strategies build."""
    return ExtractionJob(
        content=content,
        content_type=DOCX_TYPE,
        decoded="",
        final_url=None,
        default_method="office",
        markdown=True,
        settings=settings,
    )


def test_a_real_docx_through_the_pipeline_keeps_its_text():
    """The door this pipeline now uses returns the same text the package returns."""
    extracted = extract_sync(_job(_make_docx()))

    assert "Hello World" in extracted.text
    assert extracted.markdown is not None and "Heading One" in extracted.markdown
    assert extracted.extraction_method == "office"


def test_extract_sync_hands_the_settings_caps_to_the_document_pool(monkeypatch):
    """The parse runs on the document pool with the caps this crawl resolved."""
    seen: list[tuple[str, object]] = []

    def parse(body: bytes, content_type: str, *, url: str | None = None, limits: object = None) -> Extraction:
        seen.append((threading.current_thread().name, limits))
        return Extraction(text="kept")

    monkeypatch.setattr(crawlutron_extract, "extract", parse)

    extract_sync(_job(_make_docx(), settings=_CAPPED))

    assert len(seen) == 1, "the pipeline parse did not run once"
    assert seen[0][0].startswith("doc-parse"), "the pipeline bypassed the document pool"
    assert seen[0][1] == ExtractLimits(max_markdown_chars=4_321, max_pdf_page_chars=987), (
        "the pipeline dropped the caps this crawl resolved"
    )
