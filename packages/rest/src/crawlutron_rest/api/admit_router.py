"""``POST /v1/admit`` router: the parity-covered pre-flight door.

Pure mapping: the handler lives in ``admit_endpoint`` and this binds it to the
path the MCP ``admit`` tool's ``rest_route`` names.
"""

from __future__ import annotations

from fastapi import Request

from crawlutron.models.admit_request import AdmitRequest
from crawlutron.models.admit_response import AdmitResponse
from crawlutron.service.admit_endpoint import admit_url
from crawlutron_rest.api._depends_singletons import settings_dep
from crawlutron_rest.api.caller_auth import quota_denials
from crawlutron_rest.api.dependencies import (
    CallerDep,
    get_caller_quota,
    get_concurrency_tracker,
    get_job_store,
    get_tracking,
)
from crawlutron_rest.api.route_layer import guarded_router

router = guarded_router(tags=["Crawler"])


@router.post(
    "/v1/admit",
    summary="Admit a URL pre-flight: verdict plus per-check reasons",
    description=(
        "Judge one URL against the same admission checks a fetch would run, without fetching: "
        "URL validity, scheme, host policy, and the private-target egress guard are pure; "
        "opt in to the robots.txt check with check_robots=true (TTL-cached, shared with the "
        "crawl path). Returns admitted plus the refusing classification from the crawl "
        "taxonomy, the canonical URL, and a per-check breakdown. The recommended pre-flight "
        "before the first POST /v1/crawl."
    ),
    responses={
        **quota_denials(),
        422: {"description": "Malformed request body."},
    },
    response_model=AdmitResponse,
)
async def admit(
    payload: AdmitRequest,
    caller: CallerDep,
    request: Request,
    settings=settings_dep,
) -> AdmitResponse:
    """The robots arm is outbound egress: a keyed caller spends one admission slot.

    The pure arm resolves no store, so an app that wires none still answers it;
    the metered arm resolves the strict seams on demand and fails closed.
    """
    if not (payload.check_robots and caller.authenticated):
        return await admit_url(payload, settings=settings)
    admission = get_caller_quota(request)
    tracking = get_tracking(request, get_job_store(request), get_concurrency_tracker(request))
    async with admission.admit(caller, 0, tracking=tracking):
        return await admit_url(payload, settings=settings)


__all__ = ["router"]
