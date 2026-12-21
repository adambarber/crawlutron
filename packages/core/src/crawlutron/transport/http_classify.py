"""HTTP extraction and classification of fetched content."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import TYPE_CHECKING

from crawlutron.admission.render_options import policy_wants_markdown
from crawlutron.extraction.classify import classify_page_with_evidence
from crawlutron.models.classification_evidence import ClassificationEvidenceRecord
from crawlutron.models.request_profile_diagnostics import RequestProfileDiagnostics
from crawlutron.models.taxonomy import Classification
from crawlutron.transport import body_decode
from crawlutron.transport.content_pipeline import ExtractionJob, extract_sync, is_document_body, run_job
from crawlutron.transport.decompression import (
    DecompressionError,
    undecodable_codings,
)
from crawlutron.transport.decompression import (
    decompress_body_off_loop as _decompress_body_off_loop,
)
from crawlutron.transport.http_response import ExtractedHttpContent, FetchedResponse, HttpStrategyContext
from crawlutron.vocabulary.extraction import EXTRACTION_METHOD_HTTP_BODY, EXTRACTION_METHOD_HTTP_HTML
from crawlutron_extract import Selectors

if TYPE_CHECKING:
    from crawlutron.models.content_metrics import ContentMetrics
    from crawlutron.transport.content_pipeline import ExtractedContent

__all__ = [
    "classify_extracted_content",
    "extract_http_phase",
    "request_profile_diagnostics",
]


def _is_html_body(content_type: str | None, body: str) -> bool:
    """Decide whether an already-decoded body is HTML: content-type says so, or
    the text itself opens like an HTML document. Mirrors the legacy content
    pipeline's sniff for a ``str`` body."""
    ct = (content_type or "").lower()
    if "html" in ct:
        return True
    return body.lstrip().lower().startswith(("<html", "<!doctype html>"))


def _html_body(content_type: str | None, body_text: str) -> str | None:
    """The decoded body when it is HTML, else ``None``: one sniff for both hops."""
    return body_text if _is_html_body(content_type, body_text) else None


def _markup_content_type(content_type: str | None, body_text: str) -> str | None:
    """The type the extractor must see: a sniffed HTML body never hides its markup.

    A page served without a Content-Type, or with a wrong one, is still HTML, and the
    job's type decides whether a caller's selection can scope it at all.
    """
    if _is_html_body(content_type, body_text) and "html" not in (content_type or "").lower():
        return "text/html"
    return content_type


def _extraction_job(
    *, content: bytes, body_text: str, ctx: HttpStrategyContext, resp: FetchedResponse
) -> ExtractionJob:
    """The job one decoded body becomes, so both hops build the same shape."""
    return ExtractionJob(
        content=content,
        content_type=_markup_content_type(resp.content_type, body_text),
        decoded=body_text,
        final_url=resp.final_url,
        default_method=(
            EXTRACTION_METHOD_HTTP_HTML
            if _is_html_body(resp.content_type, body_text)
            else EXTRACTION_METHOD_HTTP_BODY
        ),
        markdown=policy_wants_markdown(ctx.policy),
        selectors=Selectors(css_selector=ctx.policy.css_selector, xpath=ctx.policy.xpath),
    )


def _decode_extract_measure(
    *, content: bytes, ctx: HttpStrategyContext, resp: FetchedResponse
) -> tuple[str, str | None, ExtractedContent, ContentMetrics]:
    """Decode, extract, and measure one body in a single worker hop.

    All three are bounded CPU work over an attacker-controlled body; folding them
    into one hop leaves no step a future caller can run inline by accident.
    """
    body_text = body_decode.decode_body(content, resp.content_type)
    html = _html_body(resp.content_type, body_text)
    extracted = extract_sync(_extraction_job(content=content, body_text=body_text, ctx=ctx, resp=resp))
    return body_text, html, extracted, body_decode.content_metrics(extracted.text, html)


async def _measure_body(
    content: bytes, ctx: HttpStrategyContext, resp: FetchedResponse
) -> tuple[str, str | None, ExtractedContent, ContentMetrics]:
    """Decode, extract, and measure one body on the profile its content type owns.

    A document takes its decode hop and awaits its slot before the parse; anything
    else folds all three into one worker hop.
    """
    if is_document_body(resp.content_type):
        body_text = await asyncio.to_thread(body_decode.decode_body, content, resp.content_type)
        job = _extraction_job(content=content, body_text=body_text, ctx=ctx, resp=resp)
        extracted = await run_job(job)
        html = _html_body(resp.content_type, body_text)
        return body_text, html, extracted, body_decode.content_metrics(extracted.text, html)
    return await asyncio.to_thread(_decode_extract_measure, content=content, ctx=ctx, resp=resp)


async def extract_http_phase(ctx: HttpStrategyContext, resp: FetchedResponse) -> ExtractedHttpContent:
    """Decode the body, run the selected extractor, measure content.

    The decoder, the extractor and the measurement share one worker hop, so an
    attacker-controlled body never spends its CPU time on the event loop.
    """
    content_encoding = resp.headers.get("content-encoding", "")
    if undecodable_codings(content_encoding):
        # A coding this service cannot decode has no text to offer: refuse it
        # instead of letting compressed bytes read as a rendered page.
        raise DecompressionError("unsupported content-encoding")
    if content_encoding:
        decompressed = await _decompress_body_off_loop(
            resp.body, content_encoding, max_output_bytes=ctx.max_content_length
        )
        strategy_decompression_failed = False
    else:
        decompressed = resp.body
        strategy_decompression_failed = resp.decompression_failed

    body_decoded, html, extracted, metrics = await _measure_body(decompressed, ctx, resp)

    return ExtractedHttpContent(
        decompressed=decompressed,
        body_text=body_decoded,
        content_type=resp.content_type,
        html=html,
        text=extracted.text,
        markdown=extracted.markdown,
        extraction_method=extracted.extraction_method,
        strategy_decompression_failed=strategy_decompression_failed,
        content_metrics=metrics,
        llm_metadata=extracted.llm_metadata,
        extraction_ms=extracted.extraction_ms,
    )


def request_profile_diagnostics(profile: Mapping[str, object]) -> RequestProfileDiagnostics:
    """The request-profile frame a crawl result carries in its diagnostics."""
    return {
        "user_agent_family": str(profile.get("user_agent_family", "generic_crawler")),
        "cookie_jar": str(profile.get("cookie_jar", "none")),
    }


def _status_evidence(
    classification: Classification, signature: str, status_code: int
) -> list[ClassificationEvidenceRecord]:
    """The one http_status evidence shape every status override emits."""
    return [
        {
            "classification": classification,
            "signature": signature,
            "source": "http_status",
            "context": f"HTTP {status_code}",
        }
    ]


# The status overrides as one table: (status, classification, signature). 403
# only bites when the page classifier read the page as rendered.
_STATUS_OVERRIDES: tuple[tuple[int, Classification, str], ...] = (
    (403, Classification.access_denied, "403"),
    (404, Classification.not_found, "404"),
    (410, Classification.gone, "410"),
    (429, Classification.rate_limited, "429"),
    # A 413 is a size refusal, not a body verdict: both transports emit
    # the synthetic octet-stream shape, so it must not read as binary_no_text.
    (413, Classification.payload_too_large, "413"),
)


async def classify_extracted_content(
    ctx: HttpStrategyContext,
    resp: FetchedResponse,
    extracted: ExtractedHttpContent,
) -> tuple[Classification, list[ClassificationEvidenceRecord]]:
    """Apply status overrides to the page classifier's evidence."""
    classification, evidence = await asyncio.to_thread(
        classify_page_with_evidence, extracted.html, extracted.text
    )
    status = resp.status_code
    override: tuple[int, Classification, str] | None = next(
        (row for row in _STATUS_OVERRIDES if row[0] == status),
        (status, Classification.site_error, str(status)) if status >= 500 else None,
    )
    if override is not None and (status != 403 or classification == "rendered"):
        classification = override[1]
        evidence = _status_evidence(classification, override[2], status)
    return classification, evidence
