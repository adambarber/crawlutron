"""Robots decision gathering for link admission."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.models.json_value import JsonValue as JsonValue
from crawlutron.storage.job_store import FrontierEntry
from crawlutron.vocabulary.limits import (
    SYNC_CRAWL_EFFECT_FLOOR_SECONDS,
    SYNC_CRAWL_EFFECT_MIN_SECONDS,
)
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_or_none
from safe_url.url_redaction import redact_url

_logger = logging.getLogger(__name__)

T = TypeVar("T")
RobotsAllows = Callable[[NormalizedUrl], Awaitable[bool]]
RobotsCrawlDelay = Callable[[NormalizedUrl], Awaitable[float | None]]
CommitCrawlDelay = Callable[[str, float], None]

#: The candidate shapes link admission accepts: the extraction record itself, a
#: wire mapping, or raw text -- the three forms the stream flattens to one type.
LinkCandidate = DiscoveredLink | dict[str, JsonValue] | str


# One chunk carries a whole default batch: the chunk is a fan-out bound,
# not politeness -- same-origin fetches coalesce in the robots cache below.
ROBOTS_ADMISSION_CHUNK_SIZE = 50
# Chunk groups gathered concurrently: 4 x 50 = up to 200 origins in flight.
_ROBOTS_CHUNKS_IN_FLIGHT = 4
# How long a chunk gathers past the per-check timeout before its still-pending
# checks fail closed; completed checks keep their answers.
ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS = 5.0
# Finishing margin kept between the chunk deadline and the sync crawl's effect
# reaper, so the chunk returns while the crawl still owns budget to act on it.
_ROBOTS_CHUNK_DEADLINE_MARGIN_SECONDS = 1.0


def effect_deadline_seconds(timeout_seconds: float) -> float:
    """The sync crawl's effect reaper bound for one caller timeout."""
    return max(timeout_seconds + SYNC_CRAWL_EFFECT_FLOOR_SECONDS, SYNC_CRAWL_EFFECT_MIN_SECONDS)


def chunk_deadline_seconds(
    timeout_seconds: float,
    slack_seconds: float = ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS,
) -> float:
    """The bound one robots chunk gathers under.

    The per-check timeout plus slack, capped strictly inside the sync crawl's
    effect reaper (``max(caller + floor, min)``) less a finishing margin.
    """
    return min(
        timeout_seconds + slack_seconds,
        effect_deadline_seconds(timeout_seconds) - _ROBOTS_CHUNK_DEADLINE_MARGIN_SECONDS,
    )


def is_url_text(value: JsonValue) -> bool:
    """True for raw text or an admitted URL: the two shapes a frontier holds."""
    return isinstance(value, (str, NormalizedUrl)) and bool(value)


def link_values(link: LinkCandidate) -> tuple[str, str] | None:
    """The ``(normalized text, original text)`` an extraction record carries.

    The host is deliberately not read: ``DiscoveredLink.host`` is the extractor's
    own answer and disagreed with the admitted URL whenever produced differently.
    """
    if isinstance(link, str):
        return link, link
    if isinstance(link, dict):
        normalized = link.get("normalized_url")
        original = link.get("url")
    else:
        normalized = getattr(link, "normalized_url", None)
        original = getattr(link, "url", None)
    if not is_url_text(normalized):
        return None
    normalized_text = normalized.raw if isinstance(normalized, NormalizedUrl) else str(normalized)
    if is_url_text(original):
        original_text = original.raw if isinstance(original, NormalizedUrl) else str(original)
    else:
        original_text = normalized_text
    return (normalized_text, original_text)


def frontier_identity(
    value: LinkCandidate | FrontierEntry, *, host_policy: HostPolicy
) -> NormalizedUrl | None:
    raw_url: JsonValue
    if isinstance(value, FrontierEntry):
        return value.url
    if isinstance(value, dict):
        raw_url = value.get("url")
    elif isinstance(value, str):
        raw_url = value
    else:
        raw_url = getattr(value, "normalized_url", None)
    if not is_url_text(raw_url):
        return None
    if isinstance(raw_url, NormalizedUrl):
        return raw_url
    raw_url = str(raw_url)
    # A refused target gets no identity: the raw string is the very value the
    # policy rejected, so falling back to it re-admits by another name.
    identity = admit_or_none(raw_url, policy=host_policy)
    return identity


async def gather_deadline_bounded[T](
    urls: list[NormalizedUrl],
    check: Callable[[NormalizedUrl], Awaitable[T]],
    fail_closed: T,
    *,
    timeout_seconds: float,
    deadline_slack_seconds: float = ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS,
    remaining_budget_seconds: float | None = None,
) -> tuple[list[T], list[bool]]:
    """Run one chunk's checks under the chunk deadline, keeping finished answers.

    Only a check still pending at the deadline is failed closed, and it is reported
    degraded, so a deadline artifact never reads as a real refusal.
    """
    if not urls:
        return [], []
    bound = chunk_deadline_seconds(timeout_seconds, deadline_slack_seconds)
    if remaining_budget_seconds is not None:
        bound = min(bound, max(0.0, remaining_budget_seconds))

    async def bounded(url: NormalizedUrl) -> tuple[T, bool]:
        try:
            async with asyncio.timeout(bound) as clock:
                return await check(url), False
        except TimeoutError:
            # Only this deadline is a deadline artifact; a check's own timeout is its failure.
            if clock.expired():
                return fail_closed, True
            raise

    outcomes = await asyncio.gather(*(bounded(url) for url in urls))
    degraded = [was_degraded for _, was_degraded in outcomes]
    if any(degraded):
        _logger.warning(
            "robots_chunk_deadline_exceeded",
            extra={"chunk_size": len(urls), "pending": sum(degraded)},
        )
    return [value for value, _ in outcomes], degraded


async def _gather_chunk(
    check: Callable[[NormalizedUrl], Awaitable[tuple[bool, float | None]]],
    chunk: list[NormalizedUrl],
    fail_closed: tuple[bool, float | None],
    timeout_seconds: float,
    deadline_slack_seconds: float,
    remaining_budget_seconds: float | None,
) -> tuple[list[tuple[bool, float | None]], list[bool]]:
    """One chunk's deadline gather with T fixed to the decision shape (mypy)."""
    return await gather_deadline_bounded(
        chunk,
        check,
        fail_closed,
        timeout_seconds=timeout_seconds,
        deadline_slack_seconds=deadline_slack_seconds,
        remaining_budget_seconds=remaining_budget_seconds,
    )


async def gather_robots_decisions(
    urls: list[NormalizedUrl],
    robots_allows: RobotsAllows,
    robots_crawl_delay: RobotsCrawlDelay | None = None,
    *,
    timeout_seconds: float,
    deadline_slack_seconds: float = ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS,
) -> list[tuple[bool, float | None, bool]]:
    """One triple per URL: ``(allowed, crawl delay, degraded)``.

    ``degraded`` is a deadline artifact -- the check never answered -- so a caller
    retries it instead of recording a robots denial it never observed.
    """

    async def check(url: NormalizedUrl) -> tuple[bool, float | None]:
        try:
            allowed = await robots_allows(url)
            delay = await robots_crawl_delay(url) if allowed and robots_crawl_delay is not None else None
            return allowed, delay
        except Exception:
            # One URL's robots fetch must not abort the whole batch: fail that URL
            # closed and let the rest of the decision set complete.
            _logger.warning("robots_check_failed", extra={"url": redact_url(url.raw)})
            return False, None

    decisions: list[tuple[bool, float | None, bool]] = []
    chunks = [
        urls[o : o + ROBOTS_ADMISSION_CHUNK_SIZE] for o in range(0, len(urls), ROBOTS_ADMISSION_CHUNK_SIZE)
    ]
    loop = asyncio.get_running_loop()
    # One admit is groups of chunks, so the pass carries the reaper's bound: at the
    # default 30s timeout 35s lands inside the 60s stall bound; a raised timeout widens both.
    pass_budget = effect_deadline_seconds(timeout_seconds)
    deadline = loop.time() + pass_budget
    # Bounded-concurrent chunks: each is independently deadline-bounded, so a
    # 200-cold-origin page costs ceil(chunks/4) deadlines, not chunks.
    for group in (
        chunks[i : i + _ROBOTS_CHUNKS_IN_FLIGHT] for i in range(0, len(chunks), _ROBOTS_CHUNKS_IN_FLIGHT)
    ):
        budget = max(0.0, deadline - loop.time())
        group_results = await asyncio.gather(
            *(
                _gather_chunk(check, chunk, (False, None), timeout_seconds, deadline_slack_seconds, budget)
                for chunk in group
            )
        )
        for values, degraded in group_results:
            decisions.extend(
                (allowed, delay, was_degraded)
                for (allowed, delay), was_degraded in zip(values, degraded, strict=True)
            )
    return decisions
