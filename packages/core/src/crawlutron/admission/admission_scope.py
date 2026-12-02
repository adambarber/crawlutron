"""Scope-pattern compilation and robots decision gathering for link admission."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from crawlutron.models.discovered_link import DiscoveredLink
from crawlutron.models.json_value import JsonValue as JsonValue
from crawlutron.safety.safe_regex import BoundedPattern, UnsafePattern, compile_untrusted
from crawlutron.storage.job_store import FrontierEntry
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

#: Max length of the raw scope pattern string before the anchor prefix is added.
_MAX_SCOPE_PATTERN_LEN = 256
#: The optional ``scheme://`` prefix; an unanchored scope pattern anchored at the
#: host start ties to the host, never the raw string, query, or a sibling host.
_SCOPE_ANCHOR_PREFIX = r"(?:[a-zA-Z][a-zA-Z0-9+.-]*://)?"


def _scope_pattern_max_len(overhead: int = 0) -> int:
    """Effective ``max_len`` for a scope pattern: the shared bound plus anchoring
    headroom. One bound, one derivation, used by both admission and the model
    validator so a boundary pattern is admitted or refused identically on both sides.
    """
    return _MAX_SCOPE_PATTERN_LEN + overhead


def _is_position_anchored(pattern: str) -> bool:
    """True when the caller wrote a real position anchor (leading ``^`` or
    trailing ``$``); a ``^`` inside a character class ([^/]) is negation, not.
    """
    return pattern.startswith("^") or pattern.endswith("$")


def compile_scope_pattern(scope_regex: str | JsonValue | None) -> BoundedPattern | None:
    """Compile a user-supplied scope regex; ``None`` means no restriction declared.

    Matches ``scheme://host/path`` (query stripped); unanchored patterns are anchored
    at the host start, an explicit position anchor keeps raw semantics.
    """
    if not isinstance(scope_regex, str) or not scope_regex:
        return None
    pattern = scope_regex
    overhead = 0
    if not _is_position_anchored(pattern):
        # Anchor unanchored patterns to the host start (after any scheme://) so
        # ``example\.com`` refuses ``evil-example.com`` and never matches a query.
        pattern = rf"^{_SCOPE_ANCHOR_PREFIX}(?:{pattern})"
        overhead = len(pattern) - len(scope_regex)
    try:
        return compile_untrusted(pattern, max_len=_scope_pattern_max_len(overhead))
    except UnsafePattern as exc:
        raise ValueError(f"scope_regex does not compile: {exc}") from exc


# One chunk carries a whole default batch: the chunk is a fan-out bound,
# not politeness -- same-origin fetches coalesce in the robots cache below.
ROBOTS_ADMISSION_CHUNK_SIZE = 50
# Chunk groups gathered concurrently: 4 x 50 = up to 200 origins in flight.
_ROBOTS_CHUNKS_IN_FLIGHT = 4
# How long a chunk may gather robots decisions past the per-check timeout before
# the whole chunk fails closed: a slow origin must not cost chunks × timeout.
ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS = 5.0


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
    return (str(normalized), str(original) if is_url_text(original) else str(normalized))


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
    timeout_seconds: float | None,
    deadline_slack_seconds: float = ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS,
) -> list[T]:
    """Run one chunk's robots checks under the wall-clock deadline.

    No timeout is the legacy unbounded gather; past the deadline the chunk
    fails closed so a stalled origin costs the slack, not chunks × timeout.
    """
    aws = [check(url) for url in urls]
    if timeout_seconds is None:
        return list(await asyncio.gather(*aws))
    try:
        return list(
            await asyncio.wait_for(
                asyncio.gather(*aws),
                timeout=timeout_seconds + deadline_slack_seconds,
            )
        )
    except TimeoutError:
        _logger.warning("robots_chunk_deadline_exceeded", extra={"chunk_size": len(urls)})
        return [fail_closed] * len(urls)


async def _gather_chunk(
    check: Callable[[NormalizedUrl], Awaitable[tuple[bool, float | None]]],
    chunk: list[NormalizedUrl],
    fail_closed: tuple[bool, float | None],
    timeout_seconds: float | None,
    deadline_slack_seconds: float,
) -> list[tuple[bool, float | None]]:
    """One chunk's deadline gather with T fixed to the decision shape (mypy)."""
    return await gather_deadline_bounded(
        chunk,
        check,
        fail_closed,
        timeout_seconds=timeout_seconds,
        deadline_slack_seconds=deadline_slack_seconds,
    )


async def gather_robots_decisions(
    urls: list[NormalizedUrl],
    robots_allows: RobotsAllows,
    robots_crawl_delay: RobotsCrawlDelay | None = None,
    *,
    timeout_seconds: float | None = None,
    deadline_slack_seconds: float = ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS,
) -> list[tuple[bool, float | None]]:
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

    decisions: list[tuple[bool, float | None]] = []
    chunks = [
        urls[o : o + ROBOTS_ADMISSION_CHUNK_SIZE] for o in range(0, len(urls), ROBOTS_ADMISSION_CHUNK_SIZE)
    ]
    # Bounded-concurrent chunks: each is independently deadline-bounded, so a
    # 200-cold-origin page costs ceil(chunks/4) deadlines, not chunks.
    for group in (
        chunks[i : i + _ROBOTS_CHUNKS_IN_FLIGHT] for i in range(0, len(chunks), _ROBOTS_CHUNKS_IN_FLIGHT)
    ):
        group_results = await asyncio.gather(
            *(
                _gather_chunk(check, chunk, (False, None), timeout_seconds, deadline_slack_seconds)
                for chunk in group
            )
        )
        for chunk_decisions in group_results:
            decisions.extend(chunk_decisions)
    return decisions
