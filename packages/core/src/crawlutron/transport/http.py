"""HTTP strategy entry: fetch, cache, extract and construct the result.

reads time.monotonic() for fetch timing

wall-consumer
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import NamedTuple, cast

from crawlutron.admission.policy import discovery_flags
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.classification_evidence import ClassificationEvidenceRecord
from crawlutron.models.crawl_diagnostics import CrawlDiagnostics
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt
from crawlutron.models.discovery_diagnostics import DiscoveryDiagnostics
from crawlutron.models.fetch_envelope import RetryDiagnostics
from crawlutron.models.http_fetch_result import HttpFetchResult
from crawlutron.models.http_fetcher import HttpFetcher
from crawlutron.models.result_factory import binary_no_text_result, build_engine_result
from crawlutron.models.taxonomy import Classification
from crawlutron.transport import body_decode, fetch_policy
from crawlutron.transport.cache import HttpCache
from crawlutron.transport.content_cache import ContentCache
from crawlutron.transport.content_pipeline import (
    PostFetchDiscovery,
    discover_after_fetch,
    discovery_result_fields,
    post_fetch_diagnostics,
)
from crawlutron.transport.http_cache import (
    not_modified_result,
    resolve_http_limits,
    revalidate_content_cache,
    store_http_caches,
)
from crawlutron.transport.http_classify import (
    classify_extracted_content,
    extract_http_phase,
    request_profile_diagnostics,
)
from crawlutron.transport.http_response import (
    ExtractedHttpContent,
    FetchedResponse,
    HttpStrategyContext,
    response_result_fields,
)
from crawlutron.transport.results import engine_result_from_exception
from crawlutron.transport.strategy_request import StrategyRequest
from crawlutron.vocabulary.extraction import EXTRACTION_DOCUMENT
from crawlutron.vocabulary.taxonomy import ResultStatus, status_for_classification


class _FetchedWithRetries(NamedTuple):
    """The fetch phase's response and its retry accounting, declared once."""

    response: HttpFetchResult
    retry_diagnostics: RetryDiagnostics


async def _fetch_http_phase(ctx: HttpStrategyContext) -> _FetchedWithRetries:
    """Fetch a response with the strategy retry policy."""
    response, retry_diagnostics = await fetch_policy.fetch_with_retries(
        ctx.http_fetcher,
        ctx.normalized_url,
        ctx.request_headers,
        ctx.timeout_seconds,
        ctx.max_retries,
        ctx.max_content_length,
    )
    return _FetchedWithRetries(response, retry_diagnostics)


def _binary_result_if_needed(
    ctx: HttpStrategyContext,
    resp: FetchedResponse,
    contracts: list[object] | None = None,
) -> EngineCrawlResult | None:
    """Return the terminal no-text result for a binary response."""
    if ctx.extraction == EXTRACTION_DOCUMENT or resp.status_code == 413:
        return None
    if not fetch_policy.looks_like_binary_body(resp.body, resp.content_type, resp.final_url):
        return None
    contracts_blocks: dict[str, object] | None = None
    if contracts:
        from crawlutron.extraction.contracts import evaluate_contracts_blocks

        contracts_blocks, _unsatisfied = evaluate_contracts_blocks(None, list(contracts))
    result = binary_no_text_result(
        original_url=ctx.original_url,
        normalized_url=ctx.normalized_url,
        final_url=resp.final_url,
        strategy=ctx.strategy,
        http_status=resp.status_code,
        headers=resp.headers,
        content_type=resp.content_type,
        elapsed_ms=resp.elapsed_ms,
        contracts=contracts_blocks,
    )
    # ``replace``, not an ``asdict`` round-trip: asdict converts the frozen
    # CrawlStrategyAttempt list into plain dicts, which then fails on first read.
    return replace(result, diagnostics={"retry": ctx.retry_diagnostics})


def _http_diagnostics(
    ctx: HttpStrategyContext, resp: FetchedResponse, extracted: ExtractedHttpContent
) -> CrawlDiagnostics:
    """Build the HTTP result diagnostics bag before discovery merges."""
    return {
        "decompression_failed": extracted.strategy_decompression_failed or resp.decompression_failed,
        "request_profile": request_profile_diagnostics(ctx.profile),
        "retry": ctx.retry_diagnostics,
        "runtime": {"elapsed_ms": resp.elapsed_ms, "final_url": resp.final_url.raw},
        "content_metrics": extracted.content_metrics,
        "extraction_ms": extracted.extraction_ms,
    }


def _evaluate_http_contracts(
    extracted: ExtractedHttpContent,
    ctx: HttpStrategyContext,
    classification: Classification,
    status: ResultStatus,
) -> tuple[dict[str, object] | None, Classification, ResultStatus]:
    """Evaluate declared extraction contracts; override classification on miss."""
    contracts_blocks: dict[str, object] | None = None
    contracts = getattr(ctx.policy, "extraction_contracts", None)
    if contracts:
        from crawlutron.extraction.contracts import evaluate_contracts_blocks

        contracts_blocks, unsatisfied = evaluate_contracts_blocks(extracted.html, list(contracts))
        if unsatisfied and classification == Classification.rendered:
            classification = Classification.contract_unsatisfied
            status = status_for_classification(classification)
    return contracts_blocks, classification, status


async def _construct_http_result(
    ctx: HttpStrategyContext,
    resp: FetchedResponse,
    extracted: ExtractedHttpContent,
) -> EngineCrawlResult:
    """Run discovery shaping and construct the successful strategy result."""
    classification, classification_evidence, revalidated_304 = await _classify_http_content(
        ctx, resp, extracted
    )
    status = status_for_classification(classification)
    diagnostics = _http_diagnostics(ctx, resp, extracted)
    post_fetch = await discover_after_fetch(
        html=extracted.html,
        final_url=resp.final_url,
        js_base_url=ctx.normalized_url,
        status=status,
        policy=ctx.policy,
        host_policy=ctx.host_policy,
        llm_metadata=extracted.llm_metadata,
    )
    await _merge_discovery_diagnostics(ctx, resp, extracted, diagnostics, post_fetch)
    next_page_url = post_fetch["next_page_url"]
    diagnostics.update(post_fetch_diagnostics(post_fetch, resp.final_url, ctx.host_policy))
    quality = _http_quality_score(status, classification, resp, extracted)
    contracts_blocks, classification, status = _evaluate_http_contracts(
        extracted, ctx, classification, status
    )
    error_classification: Classification | None = None if status == "success" else classification
    result_http_status = 304 if revalidated_304 else resp.status_code
    attempt = CrawlStrategyAttempt(
        strategy=ctx.strategy,
        status=status,
        classification=classification,
        http_status=result_http_status,
        content_type=resp.content_type,
        elapsed_ms=resp.elapsed_ms,
        error=error_classification,
    )
    html = extracted.html if ctx.include_html else None
    return build_engine_result(
        **response_result_fields(ctx, resp, attempt),
        selected_strategy=ctx.strategy if status == "success" else None,
        http_status=result_http_status,
        content_type=resp.content_type,
        html=html,
        text=extracted.text,
        markdown=extracted.markdown,
        extraction_method=extracted.extraction_method,
        contracts=contracts_blocks,
        quality_score=quality,
        diagnostics=diagnostics,
        **discovery_result_fields(
            post_fetch,
            classification_evidence=classification_evidence,
        ),
        next_page_url=next_page_url,
        validators=resp.validators(),
    )


async def _classify_http_content(
    ctx: HttpStrategyContext,
    resp: FetchedResponse,
    extracted: ExtractedHttpContent,
) -> tuple[Classification, list[ClassificationEvidenceRecord], bool]:
    """Classify the extracted body; a revalidated 304 reports not_modified.

    The 304 re-serves the cached body, so it is not a fresh render: kept
    content lets WatchSweeper diff, not fire a webhook.
    """
    classification, classification_evidence = await classify_extracted_content(ctx, resp, extracted)
    if ctx.revalidated_304:
        return Classification.not_modified, [], True
    return classification, classification_evidence, False


async def _merge_discovery_diagnostics(
    ctx: HttpStrategyContext,
    resp: FetchedResponse,
    extracted: ExtractedHttpContent,
    diagnostics: CrawlDiagnostics,
    post_fetch: PostFetchDiscovery,
) -> None:
    """Fold the fetch-policy discovery block and retry-after into diagnostics.

    "Any channel on", not "the block exists": with channels off by default, an
    all-off block is the empty mapping that ``is not None`` now distinguishes.
    """
    discovery_block = any(discovery_flags(ctx.policy))
    if discovery_block:
        # Same cross-bag merge boundary as browser_result._browser_diagnostics.
        diagnostics.update(cast(CrawlDiagnostics, post_fetch["diagnostics"]))
    retry_after = fetch_policy.retry_after_seconds(resp.headers)
    if retry_after is not None:
        diagnostics["cooldown"] = {"retry_after_seconds": retry_after, "scope": "domain"}
    if discovery_block:
        diagnostics.update(
            await fetch_policy.discovery_diagnostics(
                normalized_url=ctx.normalized_url,
                engine_robots_sitemaps=ctx.robots_sitemaps,
                robots_evaluated=ctx.robots_evaluated,
                html=extracted.html,
                policy=ctx.policy,
                host_policy=ctx.host_policy,
                headers=ctx.base_headers,
                http_fetcher=ctx.http_fetcher,
            )
        )
    if ctx.policy.limits.max_depth > 0:
        discovery_diag = diagnostics.get("discovery")
        if discovery_diag:
            # The bulk sitemap/feeds lists stop at the crawl edge: stripping here
            # keeps them out of every response built over these diagnostics.
            diagnostics["discovery"] = cast(
                DiscoveryDiagnostics,
                {key: value for key, value in discovery_diag.items() if key not in ("sitemap_urls", "feeds")},
            )


def _http_quality_score(
    status: str,
    classification: Classification,
    resp: FetchedResponse,
    extracted: ExtractedHttpContent,
) -> float:
    """Base quality score, floored for decompression failures, raised for rich text."""
    quality = body_decode.quality_score(
        status,
        classification,
        extracted.text,
        extracted.html,
        resp.status_code,
        content_metrics=extracted.content_metrics,
    )
    if extracted.strategy_decompression_failed or resp.decompression_failed:
        quality = min(quality, 0.25)
    if (
        status == "success"
        and not extracted.strategy_decompression_failed
        and extracted.content_metrics.get("visible_text_length", 0) >= 40
    ):
        quality = max(quality, 0.95)
    return quality


def _http_error_result(
    ctx: HttpStrategyContext, error: Exception, contracts: list[object] | None = None
) -> EngineCrawlResult:
    """Build the redacted terminal result for a strategy exception."""
    elapsed_ms = int((time.monotonic() - ctx.started) * 1000)
    extra_diagnostics: CrawlDiagnostics = {
        "retry": ctx.retry_diagnostics,
        "runtime": {"elapsed_ms": elapsed_ms},
        "request_profile": request_profile_diagnostics(ctx.profile),
    }
    result = engine_result_from_exception(
        error=error,
        original_url=ctx.original_url,
        normalized_url=ctx.normalized_url,
        strategy=ctx.strategy,
        elapsed_ms=elapsed_ms,
        extra_diagnostics=extra_diagnostics,
    )
    if contracts:
        from crawlutron.extraction.contracts import evaluate_contracts_blocks

        contracts_blocks, _unsatisfied = evaluate_contracts_blocks(None, list(contracts))
        return replace(result, contracts=contracts_blocks)
    return result


async def http_strategy_result(
    *,
    request: StrategyRequest,
    http_fetcher: HttpFetcher,
    cache: HttpCache | None = None,
    content_cache: ContentCache | None = None,
    caller_validators: dict[str, str] | None = None,
    robots_sitemaps: list[str] | None = None,
    global_concurrency: int | None = None,
    settings: CrawlerSettings | None = None,
) -> EngineCrawlResult:
    """Coordinate the named HTTP fetch phases and return one crawl result."""
    ctx = HttpStrategyContext(
        original_url=request.original_url,
        normalized_url=request.normalized_url,
        strategy=request.strategy,
        policy=request.policy,
        host_policy=request.host_policy,
        http_fetcher=http_fetcher,
        cache=cache,
        content_cache=content_cache,
        caller_validators=caller_validators,
        robots_sitemaps=robots_sitemaps,
        global_concurrency=global_concurrency,
        started=time.monotonic(),
        settings=settings,
    )
    # The resolver's jar read is SQLite when persistence is on: awaited, off-loop.
    await resolve_http_limits(ctx)
    await revalidate_content_cache(ctx)
    try:
        if ctx.response is None:
            ctx.response, ctx.retry_diagnostics = await _fetch_http_phase(ctx)
        fetched = ctx.response
        resp = FetchedResponse.of(fetched)
        contracts = getattr(ctx.policy, "extraction_contracts", None)
        not_modified = not_modified_result(ctx, resp, contracts=contracts)
        if not_modified is not None:
            return not_modified
        await store_http_caches(ctx, resp)
        binary_result = _binary_result_if_needed(ctx, resp, contracts=contracts)
        if binary_result is not None:
            return binary_result
        extracted = await extract_http_phase(ctx, resp)
        return await _construct_http_result(ctx, resp, extracted)
    except Exception as error:
        return _http_error_result(ctx, error, contracts=getattr(ctx.policy, "extraction_contracts", None))
