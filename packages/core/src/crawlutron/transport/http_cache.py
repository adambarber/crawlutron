"""HTTP cache behavior: limits, revalidation and 304 answers.

reads time.monotonic() and time.time() for cache expiry

wall-consumer
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import cast

from crawlutron.admission.render_options import policy_wants_html
from crawlutron.models.crawl_diagnostics import CrawlDiagnostics
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt
from crawlutron.models.fetch_envelope import SerializedResponse, as_serialized_response
from crawlutron.models.json_value import JsonValue
from crawlutron.models.result_factory import build_engine_result
from crawlutron.models.taxonomy import Classification
from crawlutron.transport import content_cache_key, fetch_policy, request_profile
from crawlutron.transport.cache_control import (
    expires_seconds,
    forbids_shared_store,
    max_age_seconds,
    requires_revalidation,
)
from crawlutron.transport.content_cache import ContentCache
from crawlutron.transport.http_response import (
    FetchedResponse,
    HttpStrategyContext,
    rebuild_response,
    response_result_fields,
    serialize_response,
    serialized_body_bytes,
)
from crawlutron.transport.request_profile import cookie_namespace_for
from crawlutron.vocabulary.taxonomy import status_for_classification
from safe_url.normalized_url import NormalizedUrl

__all__ = [
    "not_modified_result",
    "resolve_http_limits",
    "revalidate_content_cache",
    "store_http_caches",
]


async def resolve_http_limits(ctx: HttpStrategyContext) -> None:
    """Resolve request validators, limits, headers, and extraction settings.

    The header build reads the persistent jar (SQLite when persistence is on),
    so the async strategy frame awaits this and the jar runs off the loop.
    """
    validators = ctx.caller_validators or {}
    for source, header in (
        ("if_none_match", "If-None-Match"),
        ("if_modified_since", "If-Modified-Since"),
    ):
        value = validators.get(source)
        if value:
            ctx.caller_conditional[header] = value

    ctx.profile = ctx.policy.request_profile
    ctx.limits = ctx.policy.limits
    ctx.robots_evaluated = ctx.limits.respect_robots
    ctx.timeout_seconds = ctx.limits.timeout_seconds
    ctx.max_retries = ctx.limits.max_retries
    ctx.max_content_length = content_cache_key.effective_max_content_length(
        ctx.limits, ctx.global_concurrency
    )
    ctx.base_headers = await asyncio.to_thread(
        request_profile.headers_for_strategy,
        ctx.strategy,
        ctx.policy,
        ctx.normalized_url,
        profile=ctx.profile,
        settings=ctx.settings,
    )
    ctx.request_headers = dict(ctx.base_headers)
    # A stored validator is replayed only where a cached body can answer the 304
    # (revalidate_content_cache); sending it bodyless would report an empty page.
    ctx.request_headers.update(ctx.caller_conditional)
    ctx.extraction = ctx.policy.extraction
    ctx.include_html = policy_wants_html(ctx.policy)


def _stored_body_fits_cap(envelope: SerializedResponse, cap: int) -> bool:
    """Whether the stored body honours ``cap``; its own length is the measurement."""
    return serialized_body_bytes(envelope) <= cap


async def revalidate_content_cache(ctx: HttpStrategyContext) -> None:
    """Serve or revalidate a disk content-cache entry when one is available."""
    if ctx.content_cache is None:
        return
    ckey = content_cache_key.build_content_cache_key(
        ctx.normalized_url,
        ctx.strategy,
        ctx.base_headers,
        ctx.extraction,
        ctx.policy.css_selector,
        ctx.policy.xpath,
        cookie_namespace=cookie_namespace_for(ctx.policy.request_profile),
    )
    ctx.ckey = ckey
    # The one place stored JSON becomes the typed envelope: a corrupt entry is a
    # miss here, never a KeyError at the replay that would crash the whole crawl.
    cached = as_serialized_response(await ctx.content_cache.aget(ckey))
    if cached is None:
        return
    cached_headers = cached["headers"]
    try:
        # Re-admit under THIS caller's policy before the replay trusts the text: an
        # entry no longer admitted is absent for this caller, never a raise later.
        NormalizedUrl(cached["final_url"], policy=ctx.host_policy)
    except ValueError:
        return
    if ctx.max_content_length and not _stored_body_fits_cap(cached, ctx.max_content_length):
        # A body above THIS caller's cap is unusable: the uncached path refuses
        # it, so the entry is absent for this caller rather than served anyway.
        return

    must_revalidate = requires_revalidation(cached_headers)
    # The validator must describe the body it will answer for: read it under the
    # SAME identity the body entry is keyed by, never a looser URL-only key.
    validator = ctx.cache.conditional_headers(ckey) if ctx.cache is not None else {}
    if not validator and ctx.caller_conditional:
        validator = dict(ctx.caller_conditional)
    if must_revalidate and not validator:
        # no-cache/must-revalidate may be stored but never replayed stale: source a
        # validator from the stored body, else re-fetch below rather than serve it.
        lowered = {key.lower(): value for key, value in cached_headers.items()}
        if lowered.get("etag"):
            validator["If-None-Match"] = lowered["etag"]
        if lowered.get("last-modified"):
            validator["If-Modified-Since"] = lowered["last-modified"]
    if not validator:
        if must_revalidate:
            return  # no validator to revalidate with: never serve stale, re-fetch.
        await _replay_cached_body(ctx, ckey, cached)
        return
    await _revalidate_with_validator(ctx, ckey, validator, cached)


async def _replay_cached_body(ctx: HttpStrategyContext, ckey: str, cached: SerializedResponse) -> None:
    """Serve the cached body outright; the envelope re-admits as written."""
    ctx.response = rebuild_response(cached, ctx)
    ctx.content_hit = True
    ctx.retry_diagnostics = {"attempts": 0, "transient_errors": [], "content_cache": "hit"}


async def _revalidate_with_validator(
    ctx: HttpStrategyContext, ckey: str, validator: dict[str, str], cached: SerializedResponse
) -> None:
    """Conditional re-fetch against the origin; a 304 replays the cached body."""
    revalidation_headers = dict(ctx.base_headers)
    revalidation_headers.update(validator)
    revalidation_headers.update(ctx.caller_conditional)
    ctx.response, ctx.retry_diagnostics = await fetch_policy.fetch_with_retries(
        ctx.http_fetcher,
        ctx.normalized_url,
        revalidation_headers,
        ctx.timeout_seconds,
        ctx.max_retries,
        ctx.max_content_length,
    )
    if ctx.response.status_code == 304:
        ctx.response = rebuild_response(cached, ctx)
        ctx.retry_diagnostics = {**ctx.retry_diagnostics, "content_cache": "hit_revalidated"}
        ctx.revalidated_304 = True
    else:
        # The revalidation answered fresh (a non-304); the stored body is not
        # replayed, and ``store_http_caches`` persists the fresh answer later.
        ctx.retry_diagnostics = {**ctx.retry_diagnostics, "content_cache": "revalidated_fresh"}


def not_modified_result(
    ctx: HttpStrategyContext,
    resp: FetchedResponse,
    contracts: list[object] | None = None,
) -> EngineCrawlResult | None:
    """Build the terminal result for a negotiated HTTP 304 response."""
    echoed_validators = resp.validators(ctx.caller_conditional)
    sent_conditional = any(key in ctx.request_headers for key in ("If-None-Match", "If-Modified-Since"))
    # The content-cache revalidated path is handled in ``_construct_http_result``, which keeps the
    # cached body; here (a caller-validator 304 with no body) both sents must line up.
    if resp.status_code != 304 or ctx.revalidated_304 or not sent_conditional:
        return None

    elapsed_ms = int((time.monotonic() - ctx.started) * 1000)
    # The label is spelled once and the status is asked for, so the attempt and
    # the result cannot disagree about it the day the taxonomy moves a default.
    classification: Classification = Classification.not_modified
    status = status_for_classification(classification)
    contracts_blocks: dict[str, object] | None = None
    if contracts:
        from crawlutron.extraction.contracts import evaluate_contracts_blocks

        contracts_blocks, unsatisfied = evaluate_contracts_blocks(None, list(contracts))
        if unsatisfied:
            classification = Classification.contract_unsatisfied
            status = status_for_classification(classification)
    attempt = CrawlStrategyAttempt(
        strategy=ctx.strategy,
        status=status,
        classification=classification,
        http_status=304,
        content_type=None,
        elapsed_ms=elapsed_ms,
        error=classification if status == "failed" else None,
    )
    diagnostics: CrawlDiagnostics = {"retry": ctx.retry_diagnostics}
    if ctx.cache is not None:
        diagnostics["cache"] = "not_modified"
    if ctx.caller_conditional:
        diagnostics["conditional"] = dict(ctx.caller_conditional)
    return build_engine_result(
        **response_result_fields(ctx, resp, attempt),
        selected_strategy=ctx.strategy,
        http_status=304,
        diagnostics=diagnostics,
        validators=echoed_validators,
        contracts=contracts_blocks,
    )


async def store_http_caches(ctx: HttpStrategyContext, resp: FetchedResponse) -> None:
    """Store a fresh body and the validator that describes it -- together or not at all.

    A validator is replayable only beside the body it answers a 304 for, so a fresh 200
    the cache refuses cannot advance it: a later 304 would replay the older body.
    """
    if forbids_shared_store(resp.headers):
        # no-store bans every cache; private bans the shared one (RFC 9111 5.2.2.6)
        # -- a single-user body must never persist for another caller's replay.
        return
    # A replayed body is already the entry this answer serves, so its validator may
    # be refreshed beside it; otherwise the body must land for the validator to count.
    stored = ctx.content_hit
    content_cache = ctx.content_cache
    if not stored and content_cache is not None and ctx.ckey is not None and resp.status_code < 300:
        # The origin's freshness lifetime wins over the local default (RFC 9111
        # 5.2.2.1), and max-age beats a conflicting Expires (5.3).
        ttl = _origin_capped_ttl(content_cache, resp)
        if ttl is None or ttl > 0:
            with contextlib.suppress(Exception):
                # The full-body base64 is part of the offloaded write, never argument
                # construction: encoding a multi-MB body on the loop stalls it.
                payload = await asyncio.to_thread(serialize_response, resp.raw)
                # Validated boundary: serialize_response is the only writer here, so
                # the envelope is the JsonValue its TypedDict spellings carry.
                await content_cache.aset(ctx.ckey, cast("JsonValue", payload), ttl=ttl)
                stored = True
    if (
        stored
        and ctx.cache is not None
        and ctx.ckey is not None
        and (resp.headers.get("etag") or resp.headers.get("last-modified"))
    ):
        # Same identity as the body entry: a validator stored for a response no
        # body can be replayed for is an entry no reader could ever match.
        ctx.cache.store(ctx.ckey, dict(resp.headers))


def _origin_capped_ttl(content_cache: ContentCache, resp: FetchedResponse) -> int | None:
    """The origin's freshness lifetime capped by the local default, or ``None`` for it."""
    origin_ttl = max_age_seconds(resp.headers)
    if origin_ttl is None:
        # wall: HTTP-date Expires is a wall instant by RFC 7234.
        origin_ttl = expires_seconds(resp.headers, now=time.time())
    if origin_ttl is None:
        return None
    return int(min(content_cache.default_ttl, origin_ttl))
