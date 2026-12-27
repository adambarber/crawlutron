"""Browser strategy result composition."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from crawlutron.admission.render_options import policy_wants_markdown, resolve_render_options
from crawlutron.models.crawl_diagnostics import CrawlDiagnostics
from crawlutron.models.crawl_job import CrawlJob
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt
from crawlutron.models.result_factory import build_engine_result
from crawlutron.models.taxonomy import CrawlStrategyName
from crawlutron.runtime.worker_dispatch import call_worker
from crawlutron.transport.body_decode import quality_score
from crawlutron.transport.content_pipeline import (
    ExtractedContent,
    PostFetchDiscovery,
    discover_after_fetch,
    discovery_result_fields,
    post_fetch_diagnostics,
    run_extraction,
)
from crawlutron.transport.strategy_request import StrategyRequest
from crawlutron.vocabulary.extraction import EXTRACTION_METHOD_DOM_TEXT
from crawlutron_extract import Selectors

#: The render's content is markup, so a selector over it parses as an HTML body.
_RENDER_HTML_TYPE = "text/html; charset=utf-8"

if TYPE_CHECKING:
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron.models.crawl_result import CrawlResult, EngineCrawlResult
    from crawlutron.models.crawl_worker import CrawlWorker
    from crawlutron.models.intercepted_xhr_record import InterceptedXhrRecord
    from crawlutron.models.json_value import JsonValue
    from crawlutron.models.page_metadata import PageMetadata
    from crawlutron.models.render_options import RenderOptions
    from crawlutron.models.screenshot_diagnostics import ScreenshotDiagnostics
    from safe_url.host_policy import HostPolicy
    from safe_url.normalized_url import NormalizedUrl


def _browser_options(policy: CrawlPolicy) -> RenderOptions:
    return resolve_render_options(
        None,
        {
            "timeout_seconds": policy.limits.timeout_seconds,
            "max_retries": policy.limits.max_retries,
            "respect_robots": True,
            "include_html": True,
            "include_text": True,
            # The policy side holds the record; the resolver's wire edge takes
            # the JsonValue mapping view of it (record values are JsonValue).
            "browser_profile": cast("dict[str, JsonValue]", dict(policy.browser_profile)),
        },
    )


def _browser_job(url: NormalizedUrl, options: RenderOptions, host_policy: HostPolicy) -> CrawlJob:
    return CrawlJob(
        index=0,
        url=url,
        options=options,
        host_policy=host_policy,
    )


def _render_extraction_method(result: CrawlResult) -> str:
    """The method the render's own worker reported; the pipeline cannot label this branch."""
    raw = result.metadata.get("extraction_method")
    return raw if isinstance(raw, str) else EXTRACTION_METHOD_DOM_TEXT


async def _extract_browser_content(
    content: str | None,
    result: CrawlResult,
    policy: CrawlPolicy,
    *,
    markup: bool,
) -> ExtractedContent:
    """The render's content, extracted as the caller's selection asks for it."""
    if not content:
        return ExtractedContent(
            text="",
            markdown=None,
            extraction_method=_render_extraction_method(result),
        )
    return await run_extraction(
        content=content,
        decoded=content,
        content_type=_RENDER_HTML_TYPE if markup else None,
        final_url=result.final_url,
        default_method=_render_extraction_method(result),
        markdown=policy_wants_markdown(policy),
        selectors=Selectors(css_selector=policy.css_selector, xpath=policy.xpath),
    )


async def _discover_browser_content(
    result: CrawlResult,
    policy: CrawlPolicy,
    host_policy: HostPolicy,
    *,
    llm_metadata: PageMetadata | None = None,
) -> PostFetchDiscovery:
    return await discover_after_fetch(
        html=result.html,
        final_url=result.final_url,
        js_base_url=result.final_url,
        status=result.status,
        policy=policy,
        host_policy=host_policy,
        llm_metadata=llm_metadata,
    )


def _browser_diagnostics(
    result: CrawlResult,
    content: ExtractedContent,
    policy: CrawlPolicy,
    host_policy: HostPolicy,
    post_fetch: PostFetchDiscovery,
) -> CrawlDiagnostics:
    diagnostics: CrawlDiagnostics = {
        "browser_profile": policy.browser_profile,
        "runtime": {
            "elapsed_ms": result.elapsed_ms,
            "final_url": result.final_url.raw if result.final_url else "",
        },
        "content_metrics": {
            "visible_text_length": len(content.text.strip()),
            "html_length": len((result.html or "").strip()),
        },
        "extraction_ms": content.extraction_ms,
    }
    # Two disclosure bags by design (parse's, result's); the fold is the
    # boundary. TypedDict.update refuses the cross-bag shape, so cast names it.
    diagnostics.update(cast(CrawlDiagnostics, post_fetch["diagnostics"]))
    # The render worker built these lists as the records named; the metadata bag
    # holds them as JsonValue, so the record view is a producer-boundary cast.
    xhr = result.metadata.get("intercepted_xhr")
    if isinstance(xhr, list):
        diagnostics["intercepted_xhr"] = cast("list[InterceptedXhrRecord]", xhr)
    shots = result.metadata.get("screenshot")
    if isinstance(shots, list):
        diagnostics["screenshot"] = cast("list[ScreenshotDiagnostics]", shots)
    diagnostics.update(post_fetch_diagnostics(post_fetch, result.final_url, host_policy))
    return diagnostics


def _build_browser_result(
    *,
    original_url: str,
    normalized_url: NormalizedUrl,
    strategy: CrawlStrategyName,
    result: CrawlResult,
    content: ExtractedContent,
    diagnostics: CrawlDiagnostics,
    post_fetch: PostFetchDiscovery,
    contracts: dict[str, object] | None = None,
    override_contract_unsatisfied: bool = False,
) -> EngineCrawlResult:
    from crawlutron.models.taxonomy import Classification
    from crawlutron.vocabulary.taxonomy import status_for_classification

    classification = result.classification
    status = result.status
    if override_contract_unsatisfied and classification == Classification.rendered:
        classification = Classification.contract_unsatisfied
        status = status_for_classification(classification)
    attempt = CrawlStrategyAttempt(
        strategy=strategy,
        status=status,
        classification=classification,
        http_status=None,
        content_type=None,
        elapsed_ms=result.elapsed_ms,
        error=result.error,
    )
    return build_engine_result(
        original_url=original_url,
        normalized_url=normalized_url,
        final_url=result.final_url,
        selected_strategy=strategy if status == "success" else None,
        attempt=attempt,
        http_status=None,
        headers={},
        content_type=None,
        html=result.html,
        text=content.text,
        markdown=content.markdown,
        extraction_method=content.extraction_method,
        quality_score=quality_score(result.status, result.classification, content.text, result.html, None),
        diagnostics=diagnostics,
        contracts=contracts,
        **discovery_result_fields(
            post_fetch,
            classification_evidence=[],
        ),
        next_page_url=post_fetch["next_page_url"],
        validators={},
    )


async def browser_strategy_result(
    *,
    request: StrategyRequest,
    browser_worker: CrawlWorker,
    settings: CrawlerSettings | None = None,
) -> EngineCrawlResult:
    result = await call_worker(
        browser_worker,
        _browser_job(request.normalized_url, _browser_options(request.policy), request.host_policy),
    )
    content = result.html if result.html else result.text
    extracted = await _extract_browser_content(content, result, request.policy, markup=bool(result.html))
    post_fetch = await _discover_browser_content(
        result, request.policy, request.host_policy, llm_metadata=extracted.llm_metadata
    )
    diagnostics = _browser_diagnostics(result, extracted, request.policy, request.host_policy, post_fetch)
    # Schema-first extraction contracts (F3): evaluate once, before HTML stripping.
    contracts_blocks: dict[str, object] | None = None
    contracts = getattr(request.policy, "extraction_contracts", None)
    if contracts and result.html is not None:
        from crawlutron.extraction.contracts import evaluate_contracts

        raw_blocks = evaluate_contracts(result.html, list(contracts))
        contracts_blocks = {
            name: {
                "data": block.data,
                "citations": block.citations,
                "validation": block.validation,
            }
            for name, block in raw_blocks.items()
        }
        unsatisfied = any(
            not bool(block.get("validation", {}).get("schema_valid", True))
            or bool(block.get("validation", {}).get("violations"))
            for block in contracts_blocks.values()
            if isinstance(block, dict)
        )
        # unsatisfied already computed above
    return _build_browser_result(
        original_url=request.original_url,
        normalized_url=request.normalized_url,
        strategy=request.strategy,
        result=result,
        content=extracted,
        diagnostics=diagnostics,
        post_fetch=post_fetch,
        contracts=contracts_blocks,
        override_contract_unsatisfied=unsatisfied,
    )


__all__ = ["browser_strategy_result"]
