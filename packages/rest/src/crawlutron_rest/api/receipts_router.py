"""``/v1/receipts/{request_id}``: owner-scoped signed provenance receipt read."""

from __future__ import annotations

from fastapi import Depends

from crawlutron.models.crawl_pending import CrawlPendingError
from crawlutron.models.error_response import ErrorResponse
from crawlutron.models.receipt_response import ReceiptResponse
from crawlutron.service.receipts import receipts_for_request
from crawlutron_rest.api.crawl_endpoint import not_found_http_error, pending_http_error
from crawlutron_rest.api.dependencies import (
    CallerDep,
    get_job_store,
    get_result_store,
)
from crawlutron_rest.api.route_layer import caller_read_router

router = caller_read_router(tags=["Crawler"])

_RECEIPT_RESPONSES: dict[int | str, dict[str, object]] = {
    202: {"model": ErrorResponse, "description": "The single-shot crawl is still running."},
    404: {
        "model": ErrorResponse,
        "description": "The receipt is absent, expired, unsigned, foreign, or not a single-shot crawl.",
    },
}


@router.get(
    "/v1/receipts/{request_id}",
    response_model=ReceiptResponse,
    summary="Retrieve signed provenance receipts",
    description=(
        "Return the stored HMAC-SHA256 provenance receipts for a completed /v1/crawl "
        "request, in result submission order. Signing is configured by the operator's "
        "dedicated receipt keyring; verification is offline only. Owner-scoped like the "
        "replay doors: a keyed id answers 404 to another caller, whole-site /v1/jobs "
        "results and inline /v1/render results are not stored here, and unsigned or "
        "expired rows answer 404. A running single-shot crawl answers 202 pending."
    ),
    responses=_RECEIPT_RESPONSES,
)
async def get_receipts(
    request_id: str,
    caller: CallerDep,
    job_store=Depends(get_job_store),
    result_store=Depends(get_result_store),
) -> ReceiptResponse:
    """Project the stored receipts without re-signing; exact 404 on every miss."""
    try:
        response = await receipts_for_request(request_id, job_store, result_store, caller_id=caller.caller_id)
    except CrawlPendingError as error:
        raise pending_http_error(error) from error
    if response is None:
        raise not_found_http_error(request_id)
    return response


__all__ = ["get_receipts", "router"]
