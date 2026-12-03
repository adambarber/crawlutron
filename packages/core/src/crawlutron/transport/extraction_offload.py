"""The one offloop door for crawlutron_extract.extract(): a bounded thread hop.

Every transport path that parses a document body comes through here, so a new
caller inherits the deadline instead of adding a fourth unbounded site.
"""

from __future__ import annotations

import asyncio
import logging

import crawlutron_extract
from crawlutron.config.settings_cache import get_cached_settings
from crawlutron_extract import DEFAULT_LIMITS, Extraction, Quality
from crawlutron_extract.limits import ExtractLimits

__all__ = ["EXTRACTION_DEADLINE_FLAG", "extract_off_loop"]

_logger = logging.getLogger(__name__)

#: Flag on the refusal a breached document deadline produces.
EXTRACTION_DEADLINE_FLAG = "extraction_deadline_exceeded"


def _deadline_seconds(explicit: float | None) -> float:
    """The caller's deadline, else the operator knob the process was started with."""
    return float(explicit if explicit is not None else get_cached_settings().extraction_doc_timeout)


def _deadline_refusal() -> Extraction:
    """The refusal a breached deadline yields: empty, failed, and named."""
    return Extraction(
        quality=Quality.FAILED,
        flags=[EXTRACTION_DEADLINE_FLAG],
        metadata={"refusal": EXTRACTION_DEADLINE_FLAG},
    )


async def extract_off_loop(
    payload: bytes,
    content_type: str,
    *,
    url: str | None = None,
    limits: ExtractLimits = DEFAULT_LIMITS,
    deadline_seconds: float | None = None,
) -> Extraction:
    """Parse one body off the loop under the document deadline.

    A parse that runs past the deadline is abandoned and reported as the flagged
    refusal: Python cannot reclaim a running thread, so the disclosure is the flag.
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(crawlutron_extract.extract, payload, content_type, url=url, limits=limits),
            timeout=_deadline_seconds(deadline_seconds),
        )
    except TimeoutError:
        _logger.warning("document extraction breached its deadline; refusing the parse")
        return _deadline_refusal()
