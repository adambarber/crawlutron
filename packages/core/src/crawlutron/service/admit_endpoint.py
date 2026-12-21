"""``POST /v1/admit`` — the pre-flight admission contract.

The verdict logic lives in ``crawlutron.admission.explain_core``; this door binds
the opt-in robots loader seam and re-exports the public vocabulary.
"""

from __future__ import annotations

from crawlutron.admission.explain_core import admit_url as _admit_url
from crawlutron.admission.explain_core import known_reasons
from crawlutron.models.admit_request import AdmitRequest
from crawlutron.models.admit_response import AdmitResponse
from crawlutron.transport.robots import load_robots_rules


async def admit_url(payload: AdmitRequest, *, settings) -> AdmitResponse:
    """Judge one URL through the shared admission-verdict seam."""
    return await _admit_url(payload, settings=settings, load_robots=load_robots_rules)


__all__ = ["admit_url", "known_reasons"]
