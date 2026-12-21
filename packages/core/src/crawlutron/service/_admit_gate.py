"""Shared admission gating for the pre-flight admit and explain doors (REST and MCP)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Protocol

    from crawlutron.config.settings import CrawlerSettings
    from crawlutron.models.admit_request import AdmitRequest
    from crawlutron.models.admit_response import AdmitResponse
    from crawlutron.models.caller_identity import CallerIdentity
    from crawlutron.models.explain_request import ExplainRequest
    from crawlutron.models.explain_response import ExplainResponse
    from crawlutron.service.caller_auth import CallerQuotaAdmission, Tracking

    class _ExplainEvaluator(Protocol):
        def __call__(
            self, payload: ExplainRequest, *, settings: CrawlerSettings | None
        ) -> Awaitable[ExplainResponse]: ...


async def _in_slot[T](
    payload: AdmitRequest | ExplainRequest,
    *,
    caller: CallerIdentity | None,
    admission: Callable[[], CallerQuotaAdmission],
    tracking: Callable[[], Tracking],
    run: Callable[[], Awaitable[T]],
) -> T:
    """Run the pure arm free; run the robots arm inside the caller's admission slot."""
    if not payload.check_robots:
        return await run()
    async with admission().admit(caller, 0, tracking=tracking()):
        return await run()


async def gated_admit_url(
    payload: AdmitRequest,
    *,
    settings: CrawlerSettings | None,
    caller: CallerIdentity | None,
    admission: Callable[[], CallerQuotaAdmission],
    tracking: Callable[[], Tracking],
) -> AdmitResponse:
    """Run admit pure when check_robots is false, else inside the caller's admission slot."""
    from crawlutron.service.admit_endpoint import admit_url

    return await _in_slot(
        payload,
        caller=caller,
        admission=admission,
        tracking=tracking,
        run=lambda: admit_url(payload, settings=settings),
    )


async def gated_explain_url(
    payload: ExplainRequest,
    *,
    caller: CallerIdentity | None,
    settings: CrawlerSettings | None,
    tracking: Callable[[], Tracking],
    admission: Callable[[], CallerQuotaAdmission],
    evaluate: _ExplainEvaluator | None = None,
) -> ExplainResponse:
    """Run explain pure when check_robots is false, else inside the admission slot."""
    if evaluate is None:
        from crawlutron.admission.explain_core import explain_url

        evaluate = explain_url
    return await _in_slot(
        payload,
        caller=caller,
        admission=admission,
        tracking=tracking,
        run=lambda: evaluate(payload, settings=settings),
    )
