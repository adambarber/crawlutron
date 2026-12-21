"""The extract-then-discover pipeline both strategies share, once spelled.
Shared text extraction, discovery envelope, and result fields for both paths;
wall-consumer: extraction_ms reads time.monotonic() for its extraction duration.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypedDict

from crawlutron.admission.policy import discovery_flags
from crawlutron.extraction.discovery import (
    PostFetchDiscovery,
    extract_post_fetch_discovery,
    normalized_extraction,
    page_metadata_from_extraction,
)
from crawlutron.models.classification_evidence import ClassificationEvidenceRecord
from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.models.page_metadata import PageMetadata
from crawlutron.safety.validation import filter_js_endpoints
from crawlutron.transport.extraction_offload import (
    extract_metadata_off_loop_sync,
    extract_off_loop,
    extract_off_loop_sync,
)
from crawlutron.vocabulary.limits import (
    DEFAULT_EXTRACTION_DOC_TIMEOUT,
    DEFAULT_EXTRACTION_MAX_MARKDOWN,
    DEFAULT_EXTRACTION_PDF_PAGE_CHARS,
    document_admission_ceiling,
)
from crawlutron_extract import Extraction, Selectors, is_html_content_type
from crawlutron_extract.limits import ExtractLimits

if TYPE_CHECKING:
    from crawlutron.models.crawl_diagnostics import CrawlDiagnostics
    from crawlutron.models.crawl_policy import CrawlPolicy
    from safe_url.host_policy import HostPolicy
    from safe_url.normalized_url import NormalizedUrl


@dataclass(frozen=True)
class ExtractedContent:
    """A settled fact about a finished extraction, not a scratch value.

    Frozen because the receiving strategy has already decided what to do with it.
    """

    text: str
    markdown: str | None
    extraction_method: str
    llm_metadata: PageMetadata | None = None
    extraction_ms: int = 0


def _extract_limits() -> ExtractLimits:
    """The package's extraction caps (engine sizing)."""
    return ExtractLimits(
        max_markdown_chars=DEFAULT_EXTRACTION_MAX_MARKDOWN,
        max_pdf_page_chars=DEFAULT_EXTRACTION_PDF_PAGE_CHARS,
    )


def _deadline() -> float:
    """The document deadline every crawl runs under (engine sizing)."""
    return DEFAULT_EXTRACTION_DOC_TIMEOUT


def _admission_ceiling() -> float:
    """The document slot-wait ceiling: a fixed fraction of the deadline."""
    return document_admission_ceiling(DEFAULT_EXTRACTION_DOC_TIMEOUT)


#: The content-type prefixes whose parse is the expensive document class.
_DOCUMENT_TYPE_PREFIXES = (
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.",
    "application/epub+zip",
)


def is_document_body(content_type: str | None) -> bool:
    """Whether this body is the document class the admission gate exists for.

    An HTML body must never queue behind a PDF, and a PDF must never skip the gate.
    """
    ctype = (content_type or "").lower()
    return any(ctype.startswith(prefix) for prefix in _DOCUMENT_TYPE_PREFIXES)


@dataclass(frozen=True)
class ExtractionJob:
    """One extraction's inputs: the raw body, its decoded text, and the output switches."""

    content: str | bytes
    content_type: str | None
    decoded: str
    final_url: NormalizedUrl | None
    default_method: str
    markdown: bool
    selectors: Selectors = field(default_factory=Selectors)


async def run_extraction(
    *,
    content: str | bytes,
    decoded: str,
    content_type: str | None,
    final_url: NormalizedUrl | None,
    default_method: str,
    markdown: bool,
    selectors: Selectors | None = None,
) -> ExtractedContent:
    """Run extraction once off the loop: a document awaits its slot, a body takes a thread."""
    job = ExtractionJob(
        content=content,
        content_type=content_type,
        decoded=decoded,
        final_url=final_url,
        default_method=default_method,
        markdown=markdown,
        selectors=Selectors() if selectors is None else selectors,
    )
    return await run_job(job)


async def run_job(job: ExtractionJob) -> ExtractedContent:
    """The async door for a job already built: a document awaits, everything else hops."""
    if is_document_body(job.content_type):
        return await _document_extraction(job)
    return await asyncio.to_thread(extract_sync, job)


async def _document_extraction(job: ExtractionJob) -> ExtractedContent:
    """The document class through the gated door: its admission wait parks no worker."""
    started = time.monotonic()
    result = await extract_off_loop(
        _payload(job),
        job.content_type or "",
        url=_raw_url(job),
        limits=_extract_limits(),
        deadline_seconds=_deadline(),
        admission_ceiling_seconds=_admission_ceiling(),
        selectors=job.selectors,
    )
    return _measured_assembled(result, job, started)


def _payload(job: ExtractionJob) -> bytes:
    """The job's body as bytes: a str body encodes, a byte body is taken as it is."""
    if isinstance(job.content, str):
        return job.content.encode("utf-8", "replace")
    return bytes(job.content)


def _raw_url(job: ExtractionJob) -> str | None:
    """The final URL the parse echoes for attribution, when the fetch resolved one."""
    return job.final_url.raw if job.final_url is not None else None


def _carried_metadata(result: Extraction, job: ExtractionJob) -> PageMetadata | None:
    """Page metadata carried from unselected markup HTML with a resolved final URL."""
    if job.final_url is None or job.selectors.active or not is_html_content_type(job.content_type):
        return None
    return page_metadata_from_extraction(result, job.final_url)


def _measured_assembled(result: Extraction, job: ExtractionJob, started: float) -> ExtractedContent:
    """Assemble the extraction with its observed millisecond duration."""
    return _assembled(result, job, extraction_ms=int((time.monotonic() - started) * 1000))


def _assembled(result: Extraction, job: ExtractionJob, *, extraction_ms: int = 0) -> ExtractedContent:
    """The result every strategy sees: the text, the retained markdown, the stamp."""
    text, extracted_markdown = normalized_extraction(result)
    if not text and not job.selectors.active:
        # Unparseable input degrades to the already-decoded body so nothing is
        # silently lost; a narrowed extraction is the exception, never widened.
        text = job.decoded.strip() or ""
        extracted_markdown = text
    metadata = _carried_metadata(result, job)
    if not job.markdown:
        # Not requested: carry nothing (no retention, no wire).
        return ExtractedContent(
            text=text,
            markdown=None,
            extraction_method=job.default_method,
            llm_metadata=metadata,
            extraction_ms=extraction_ms,
        )
    return ExtractedContent(
        text=text,
        markdown=extracted_markdown or text,
        extraction_method=job.default_method,
        llm_metadata=metadata,
        extraction_ms=extraction_ms,
    )


def extract_sync(job: ExtractionJob) -> ExtractedContent:
    """Extract one body to text and markdown without touching the event loop.

    ``job.default_method`` stamps the result and ``job.settings`` maps onto
    ``ExtractLimits``; ``job.markdown`` gates retention of the package's markdown.
    """
    started = time.monotonic()
    payload = _payload(job)
    url = _raw_url(job)
    limits = _extract_limits()
    if is_document_body(job.content_type):
        result = extract_off_loop_sync(
            payload,
            job.content_type or "",
            url=url,
            limits=limits,
            deadline_seconds=_deadline(),
            admission_ceiling_seconds=_admission_ceiling(),
            selectors=job.selectors,
        )
    else:
        # The document deadline governs documents; the hot path keeps its own pool.
        result = extract_metadata_off_loop_sync(
            payload,
            job.content_type or "",
            url=url,
            limits=limits,
            selectors=job.selectors,
        )
    return _measured_assembled(result, job, started)


async def discover_after_fetch(
    *,
    html: str | None,
    final_url: NormalizedUrl | None,
    js_base_url: NormalizedUrl | None,
    status: str,
    policy: CrawlPolicy,
    host_policy: HostPolicy,
    llm_metadata: PageMetadata | None = None,
) -> PostFetchDiscovery:
    """One post-fetch discovery parse shared by both strategies; switches are

    derived from the policy here, not passed in, so both paths cannot disagree
    on discovery for one page, and the metadata rides the same parse.
    """
    flags = discovery_flags(policy)
    discovery_block = any(flags)
    # channel on: a whole-site job is unbounded, and the links it follows are the whole
    # reason it exists.
    want_links = discovery_block or policy.limits.max_depth > 0
    return await asyncio.to_thread(
        extract_post_fetch_discovery,
        html,
        final_url,
        js_base_url=js_base_url,
        max_links=policy.limits.max_discovered_links,
        include_diagnostics=discovery_block,
        include_links=status == "success" and want_links,
        include_js_endpoints=discovery_block,
        llm_metadata=llm_metadata,
        host_policy=host_policy,
    )


class DiscoveryResultFields(TypedDict):
    """The result fields both strategies take from one envelope, spread into
    ``build_engine_result`` so the key-to-field mapping is one decision."""

    classification_evidence: list[ClassificationEvidenceRecord]
    discovered_link_count: int
    discovered_links_truncated: bool
    discovered_links: list[DiscoveredLink]
    llm_metadata: PageMetadata | None


def discovery_result_fields(
    post_fetch: PostFetchDiscovery,
    *,
    classification_evidence: list[ClassificationEvidenceRecord],
) -> DiscoveryResultFields:
    """The result fields both strategies take from one envelope. Spreads into

    ``build_engine_result`` so the key-to-field mapping is one decision; a
    cross-path divergence would otherwise be invisible.
    """
    return {
        "classification_evidence": classification_evidence,
        "discovered_link_count": post_fetch["discovered_link_count"],
        "discovered_links_truncated": post_fetch["discovered_links_truncated"],
        "discovered_links": post_fetch["discovered_links"],
        "llm_metadata": post_fetch["llm_metadata"] or None,
    }


def post_fetch_diagnostics(
    post_fetch: PostFetchDiscovery,
    final_url: NormalizedUrl | None,
    host_policy: HostPolicy,
) -> CrawlDiagnostics:
    """The per-strategy diagnostics taken from one envelope, spelled once: the
    pagination hint rides only when the envelope found one, and the scraped JS
    endpoints always leave through ``filter_js_endpoints``.
    """
    diagnostics: CrawlDiagnostics = {}
    if post_fetch["next_page_url"]:
        # The envelope holds the admitted value; the diagnostics dict is a JSON
        # payload, so the wire projection happens here and nowhere else.
        diagnostics["next_page_url"] = post_fetch["next_page_url"].raw
    diagnostics["js_endpoints"] = filter_js_endpoints(
        post_fetch["js_endpoints"],
        resolve_against=final_url,
        policy=host_policy,
    )
    return diagnostics


__all__ = [
    "ExtractedContent",
    "ExtractionJob",
    "PostFetchDiscovery",
    "discover_after_fetch",
    "discovery_result_fields",
    "extract_sync",
    "post_fetch_diagnostics",
    "run_extraction",
]
