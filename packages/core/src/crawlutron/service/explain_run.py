"""Retrospective explain: owner-scoped projection of the stored crawl record."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, cast, get_args
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from crawlutron.models.admit_response import AdmitReason
from crawlutron.models.crawl_status import CrawlStatus
from crawlutron.models.explain_run_request import ExplainRunRequest
from crawlutron.models.explain_run_response import (
    ExplainAttempt,
    ExplainCaps,
    ExplainPage,
    ExplainPageAdmission,
    ExplainRunResponse,
)
from crawlutron.models.json_value import JsonValue
from crawlutron.models.policy_manifest import PolicyManifest, PolicyRule, rule_for_refusal
from crawlutron.models.strategy_attempt import StrategyAttempt
from crawlutron.service.crawl_endpoint_cores import read_crawl_result_record
from crawlutron.vocabulary.taxonomy import CrawlClassification
from crawlutron_admit import IdleReason
from safe_url.address_class import AddressClass, classify

if TYPE_CHECKING:
    from crawlutron.storage.job_store import JobStore
    from crawlutron.storage.result_store import CrawlResultStore

#: The closed AdmitReason literal values, mapped as a typed lookup table.
_ADMIT_REASON_TABLE: dict[str, AdmitReason] = {
    value: cast("AdmitReason", value) for value in get_args(AdmitReason)
}


class _StoredPage(BaseModel):
    """Lenient view of one stored UnifiedCrawlResult for projection."""

    model_config = ConfigDict(extra="ignore")

    original_url: str = ""
    normalized_url: str | None = None
    final_url: str | None = None
    status: CrawlStatus
    classification: CrawlClassification
    attempted_strategies: list[StrategyAttempt] = Field(default_factory=list)
    diagnostics: dict[str, JsonValue] = Field(default_factory=dict)


class _StoredEnvelope(BaseModel):
    """Lenient view of one stored crawl response envelope."""

    model_config = ConfigDict(extra="ignore")

    request_id: str = ""
    results: list[_StoredPage] = Field(default_factory=list)
    policy_manifest: PolicyManifest | None = None


def _address_class(url: str | None) -> AddressClass:
    if not url:
        return AddressClass.NOT_AN_ADDRESS
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return AddressClass.NOT_AN_ADDRESS
    return classify(host)


def _classification(code: str | None) -> AdmitReason | IdleReason | None:
    if code is None:
        return None
    if code in _ADMIT_REASON_TABLE:
        return _ADMIT_REASON_TABLE[code]
    try:
        return IdleReason(code)
    except ValueError:
        return None


def _admission_for(page: _StoredPage, manifest: PolicyManifest | None) -> ExplainPageAdmission:
    refusal = page.diagnostics.get("admission_refusal")
    if isinstance(refusal, str):
        return ExplainPageAdmission(
            admitted=False,
            classification=_classification(refusal),
            rule=PolicyRule.ADMISSION_STALLED,
        )
    if manifest is not None:
        identities = {page.original_url, page.normalized_url}
        for decision in manifest.decisions:
            if decision.url in identities:
                return ExplainPageAdmission(
                    admitted=False,
                    classification=_classification(decision.classification),
                    rule=decision.rule,
                )
    if page.classification.value in _ADMIT_REASON_TABLE:
        rule = (
            PolicyRule.ROBOTS_DISALLOW
            if page.classification is CrawlClassification.robots_disallowed
            else rule_for_refusal(page.classification.value)
        )
        return ExplainPageAdmission(
            admitted=False,
            classification=_ADMIT_REASON_TABLE[page.classification.value],
            rule=rule,
        )
    return ExplainPageAdmission(admitted=True, classification=None, rule=None)


def _extraction_ms(diagnostics: dict[str, JsonValue]) -> int | None:
    value = diagnostics.get("extraction_ms")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value):
        return None
    return int(value)


def _page_projection(page: _StoredPage, manifest: PolicyManifest | None) -> ExplainPage:
    target = page.final_url or page.normalized_url or page.original_url
    pin_class = _address_class(target)
    attempts = [
        ExplainAttempt(
            strategy=attempt.strategy,
            status=attempt.status,
            classification=attempt.classification,
            http_status=attempt.http_status,
            content_type=attempt.content_type,
            elapsed_ms=attempt.elapsed_ms,
            error=attempt.error,
            address_class=pin_class,
        )
        for attempt in page.attempted_strategies
    ]
    return ExplainPage(
        original_url=page.original_url,
        normalized_url=page.normalized_url,
        final_url=page.final_url,
        status=page.status,
        classification=page.classification,
        address_class=pin_class,
        admission=_admission_for(page, manifest),
        attempts=attempts,
        extraction_ms=_extraction_ms(page.diagnostics),
    )


def _caps_for(job: object | None) -> ExplainCaps:
    if job is None:
        return ExplainCaps(recorded=False)
    policy = getattr(job, "policy", None)
    limits = getattr(policy, "limits", None)
    stats = cast("dict[str, int]", getattr(job, "stats", {}) or {})
    return ExplainCaps(
        recorded=True,
        max_pages=getattr(limits, "max_pages", None),
        max_depth=getattr(limits, "max_depth", None),
        max_discovered_links=getattr(limits, "max_discovered_links", None),
        total_discovered=int(stats.get("total_discovered", 0)),
        total_crawled=int(stats.get("total_crawled", 0)),
        total_failed=int(stats.get("total_failed", 0)),
        cap_truncated=bool(stats.get("cap_truncated", 0)),
        cap_frontier=bool(stats.get("cap_frontier", 0)),
        cap_overcommitted=int(stats.get("cap_overcommitted", 0)),
    )


async def explain_run_record(
    payload: ExplainRunRequest,
    job_store: JobStore,
    result_store: CrawlResultStore | None,
    *,
    caller_id: str = "",
) -> ExplainRunResponse:
    """Project one owner-scoped stored crawl into a bounded explain page."""
    stored = await read_crawl_result_record(payload.request_id, job_store, result_store, caller_id)
    envelope = _StoredEnvelope.model_validate(stored)
    job = await job_store.aload_for_caller(payload.request_id, caller_id)
    manifest = envelope.policy_manifest
    if manifest is None and job is not None:
        manifest = job.policy_manifest
    projected = [_page_projection(page, manifest) for page in envelope.results]
    total = len(projected)
    start = payload.offset
    page_slice = projected[start : start + payload.limit]
    end = start + len(page_slice)
    next_offset = end if end < total else None
    return ExplainRunResponse(
        request_id=payload.request_id,
        total_pages=total,
        offset=start,
        limit=payload.limit,
        next_offset=next_offset,
        pages=page_slice,
        caps=_caps_for(job),
        policy_manifest=manifest,
    )


__all__ = ["explain_run_record"]
