"""Shared admission gating for the pre-flight admit door (REST and MCP)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron.models.admit_request import AdmitRequest
    from crawlutron.models.admit_response import AdmitResponse
    from crawlutron.models.caller_identity import CallerIdentity
    from crawlutron.service.caller_auth import CallerQuotaAdmission, Tracking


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

    if not payload.check_robots:
        return await admit_url(payload, settings=settings)
    async with admission().admit(caller, 0, tracking=tracking()):
        return await admit_url(payload, settings=settings)
