"""Link admission over the frontier: identity, scope, robots, capacity."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator, MutableSequence
from dataclasses import dataclass

from crawlutron.admission.admission_scope import (
    ROBOTS_ADMISSION_CHUNK_SIZE,
    ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS,
    CommitCrawlDelay,
    LinkCandidate,
    RobotsAllows,
    RobotsCrawlDelay,
    T,
    gather_robots_decisions,
    link_values,
)
from crawlutron.admission.occupied import OccupiedSet, occupied_size
from crawlutron.models.policy_manifest import PolicyDecisionLog, PolicyRule
from crawlutron.vocabulary.limits import MAX_FRONTIER_ENTRIES
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, admit_with_reason
from safe_url.scope_match import scope_allows

_logger = logging.getLogger(__name__)

__all__ = [
    "AdmissionOutcome",
    "AdmittedLink",
    "admit_discovered_links",
    "remaining_page_capacity",
]


@dataclass(frozen=True)
class AdmittedLink:
    original_url: str
    normalized_url: NormalizedUrl
    depth: int


@dataclass(frozen=True)
class AdmissionOutcome:
    accepted: int = 0
    # Whether the page cap REFUSED a candidate. The page is not admitted, and
    # the first refusal stops the loop, so this is a flag and never a count.
    cap_blocked: bool = False
    # Frontier-ceiling refusal: stops admission and reports cap_truncated so
    # callers distinguish "we stopped discovering" from "the site ended".
    cap_truncated: bool = False
    # Candidates admitted PAST the cap: nothing was refused. Only the requeue
    # path sets this, for pages already admitted (maybe fetched) before the cap.
    cap_overcommitted: int = 0
    robots_blocked: int = 0
    # Candidates whose robots check never answered before the chunk deadline: a
    # deadline artifact, not a refusal, so it stays out of robots_blocked and retryable.
    robots_timed_out: int = 0
    # Candidates dropped because their canonical identity was already admitted;
    # counted apart from cap_blocked so a cap report never hides a dedupe.
    duplicates_skipped: int = 0
    # Candidates dropped for failing URL admission itself (malformed, unsafe,
    # or off-policy) -- counted apart from the other refusals.
    invalid_skipped: int = 0
    # The identities this pass newly reserved: callers union the delta;
    # the old whole-set ``known_after`` is gone, its last consumer threads this.
    known_delta: frozenset[NormalizedUrl] = frozenset()


def _frontier_stop_reason(
    capacity: int | None, max_pages: int, frontier_depth: int
) -> tuple[bool, bool, bool]:
    """Why the chunk stops: (stop, cap_blocked, cap_truncated).

    ``frontier_depth`` is the queue's true size, never the loaded list: a windowed
    load carries the head only, and bounding on it retires the frontier ceiling.
    """
    if capacity is not None and capacity <= 0:
        return True, True, False
    if capacity is None and frontier_depth >= MAX_FRONTIER_ENTRIES:
        return True, False, True
    return False, False, False


@dataclass(frozen=True)
class _ChunkOutcome:
    accepted: int
    robots_blocked: int
    robots_timed_out: int
    duplicates_skipped: int
    cap_blocked: bool
    stopped: bool
    occupied_delta: int
    cap_truncated: bool = False


@dataclass
class _AdmissionPass[T]:
    """The policy, dedupe sets, and output frontier one admission run carries.

    ``known`` is the caller's occupied set, read-only; ``added`` is the run's own
    growth, so dedupe checks both and neither set is copied.
    """

    robots_allows: RobotsAllows
    respect_robots: bool
    robots_crawl_delay: RobotsCrawlDelay | None
    commit_crawl_delay: CommitCrawlDelay
    max_pages: int
    known: set[NormalizedUrl] | OccupiedSet
    added: set[NormalizedUrl]
    frontier: MutableSequence[T]
    make_entry: Callable[[AdmittedLink], T]
    # Per-check robots timeout feeding the chunk deadline. Required: every
    # caller knows its policy timeout, and the legacy unbounded gather is gone.
    robots_timeout_seconds: float
    # Slack past that timeout before the chunk deadline fires.
    robots_deadline_slack_seconds: float = ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS
    # Candidates dropped by the candidate stream for failing URL admission
    # (malformed, unsafe, off-policy) -- written by the stream, read at the end.
    invalid_skipped: int = 0
    # Queue rows the ``frontier`` list does not carry: non-zero only when the
    # caller loaded a head window, so the ceiling bounds the real queue.
    frontier_extra: int = 0
    # The crawl's decision accumulator; None when the caller records nothing.
    decisions: PolicyDecisionLog | None = None


def _collect_chunk(candidates: Iterator[AdmittedLink], chunk_limit: int) -> list[AdmittedLink]:
    """Pull up to ``chunk_limit`` candidates from the admission stream."""
    chunk: list[AdmittedLink] = []
    for _ in range(chunk_limit):
        try:
            chunk.append(next(candidates))
        except StopIteration:
            break
    return chunk


async def _robots_outcomes[T](
    pass_: _AdmissionPass[T], chunk: list[AdmittedLink]
) -> list[tuple[bool, float | None, bool]]:
    """The chunk's robots decisions, or allow-all when robots are not respected."""
    if not pass_.respect_robots:
        return [(True, None, False)] * len(chunk)
    # One fan-out law: chunked robots decisions never fan out past the chunk bound,
    # and the crawl-delay read rides the same bound instead of a second await.
    return await gather_robots_decisions(
        [c.normalized_url for c in chunk],
        pass_.robots_allows,
        pass_.robots_crawl_delay,
        timeout_seconds=pass_.robots_timeout_seconds,
        deadline_slack_seconds=pass_.robots_deadline_slack_seconds,
    )


async def _admit_chunk[T](
    pass_: _AdmissionPass[T],
    chunk: list[AdmittedLink],
    *,
    current_occupied: int,
) -> _ChunkOutcome:
    """Admit one chunk against robots, dedupe, and the page cap."""
    known, added = pass_.known, pass_.added
    accepted = robots_blocked = robots_timed_out = duplicates_skipped = occupied_delta = 0
    if known or added:
        before = len(chunk)
        chunk = [c for c in chunk if c.normalized_url not in known and c.normalized_url not in added]
        duplicates_skipped += before - len(chunk)
        if not chunk:
            return _ChunkOutcome(
                accepted, robots_blocked, robots_timed_out, duplicates_skipped, False, False, 0
            )
    decisions = await _robots_outcomes(pass_, chunk)
    for candidate, (allowed, delay, degraded) in zip(chunk, decisions, strict=True):
        if degraded:
            robots_timed_out += 1
            if pass_.decisions is not None:
                pass_.decisions.admission_stalled(candidate.normalized_url.raw)
            continue
        if not allowed:
            robots_blocked += 1
            if pass_.decisions is not None:
                pass_.decisions.robots_disallowed(candidate.normalized_url.raw)
            continue
        # ``added`` can grow inside the loop; two aliases within one chunk are caught here too.
        if candidate.normalized_url in known or candidate.normalized_url in added:
            duplicates_skipped += 1
            continue
        if pass_.respect_robots and delay is not None and delay > 0:
            pass_.commit_crawl_delay(candidate.normalized_url.site, delay)
        capacity = remaining_page_capacity(current_occupied + occupied_delta, pass_.max_pages)
        depth = len(pass_.frontier) + pass_.frontier_extra
        stop, cap_blocked, cap_truncated = _frontier_stop_reason(capacity, pass_.max_pages, depth)
        if stop:
            return _ChunkOutcome(
                accepted,
                robots_blocked,
                robots_timed_out,
                duplicates_skipped,
                cap_blocked,
                True,
                occupied_delta,
                cap_truncated=cap_truncated,
            )
        pass_.frontier.append(pass_.make_entry(candidate))
        accepted += 1
        added.add(candidate.normalized_url)
        occupied_delta += 1
    return _ChunkOutcome(
        accepted, robots_blocked, robots_timed_out, duplicates_skipped, False, False, occupied_delta
    )


async def _admission_loop[T](
    pass_: _AdmissionPass[T],
    candidates: Iterator[AdmittedLink],
) -> AdmissionOutcome:
    """Consume the candidate stream chunk by chunk; returns the run's outcome."""
    current_occupied = occupied_size(pass_.known) + len(pass_.added)
    accepted = 0
    cap_blocked = False
    cap_truncated = False
    robots_blocked = 0
    robots_timed_out = 0
    duplicates_skipped = 0
    stopped = False
    while not stopped:
        capacity = remaining_page_capacity(current_occupied, pass_.max_pages)
        chunk_limit = ROBOTS_ADMISSION_CHUNK_SIZE
        if capacity is not None:
            chunk_limit = min(chunk_limit, max(1, capacity + 1))
        chunk = _collect_chunk(candidates, chunk_limit)
        if not chunk:
            break
        outcome = await _admit_chunk(pass_, chunk, current_occupied=current_occupied)
        accepted += outcome.accepted
        robots_blocked += outcome.robots_blocked
        robots_timed_out += outcome.robots_timed_out
        duplicates_skipped += outcome.duplicates_skipped
        cap_blocked = cap_blocked or outcome.cap_blocked
        cap_truncated = cap_truncated or outcome.cap_truncated
        stopped = stopped or outcome.stopped
        current_occupied += outcome.occupied_delta
    return AdmissionOutcome(
        accepted=accepted,
        cap_blocked=cap_blocked,
        cap_truncated=cap_truncated,
        robots_blocked=robots_blocked,
        robots_timed_out=robots_timed_out,
        duplicates_skipped=duplicates_skipped,
        invalid_skipped=pass_.invalid_skipped,
        known_delta=frozenset(pass_.added),
    )


async def admit_discovered_links[T](
    links: Iterable[LinkCandidate],
    *,
    source_depth: int,
    max_depth: int,
    max_pages: int,
    known: set[NormalizedUrl] | OccupiedSet,
    frontier: MutableSequence[T],
    make_entry: Callable[[AdmittedLink], T],
    scope: NormalizedUrl | None,
    want_document_bodies: bool,
    respect_robots: bool,
    robots_allows: RobotsAllows,
    robots_crawl_delay: RobotsCrawlDelay | None,
    commit_crawl_delay: CommitCrawlDelay,
    host_policy: HostPolicy,
    robots_timeout_seconds: float,
    robots_deadline_slack_seconds: float = ROBOTS_CHUNK_DEADLINE_SLACK_SECONDS,
    frontier_extra: int = 0,
    decisions: PolicyDecisionLog | None = None,
) -> AdmissionOutcome:
    """Admit ``links`` against occupied set ``known``; returns the DELTA callers union into their own set."""
    if source_depth >= max_depth:
        return AdmissionOutcome()
    added: set[NormalizedUrl] = set()
    admission_pass = _AdmissionPass(
        robots_allows=robots_allows,
        respect_robots=respect_robots,
        robots_crawl_delay=robots_crawl_delay,
        commit_crawl_delay=commit_crawl_delay,
        max_pages=max_pages,
        known=known,
        added=added,
        frontier=frontier,
        make_entry=make_entry,
        robots_timeout_seconds=robots_timeout_seconds,
        robots_deadline_slack_seconds=robots_deadline_slack_seconds,
        frontier_extra=frontier_extra,
        decisions=decisions,
    )
    candidates = iter(
        _candidate_stream(
            links,
            next_depth=source_depth + 1,
            known=known,
            scope=scope,
            want_document_bodies=want_document_bodies,
            host_policy=host_policy,
            pass_=admission_pass,
        )
    )
    outcome = await _admission_loop(admission_pass, candidates)
    if outcome.robots_timed_out:
        _logger.warning("robots_admission_degraded", extra={"count": outcome.robots_timed_out})
    return outcome


def remaining_page_capacity(admitted_count: int, max_pages: int) -> int | None:
    """Pages still admissible, or None when the cap is unbounded (``max_pages <= 0``).

    ``None`` is the single no-cap sentinel; 0 means "no cap", not "zero pages" --
    an unlimited whole-site job stores 0, and only the API edge substitutes a real budget.
    """
    if max_pages <= 0:
        return None
    return max(0, max_pages - max(0, admitted_count))


def _candidate_stream[T](
    links: Iterable[LinkCandidate],
    *,
    next_depth: int,
    known: set[NormalizedUrl] | OccupiedSet,
    scope: NormalizedUrl | None,
    want_document_bodies: bool,
    host_policy: HostPolicy,
    pass_: _AdmissionPass[T],
) -> Iterable[AdmittedLink]:
    for link in links:
        values = link_values(link)
        if values is None:
            continue
        normalized_raw, original = values
        normalized, reason = admit_with_reason(normalized_raw, policy=host_policy)
        if normalized is None:
            pass_.invalid_skipped += 1
            if pass_.decisions is not None:
                pass_.decisions.denial(normalized_raw, classification=reason)
            continue
        # No stream-level known check here: _admit_chunk is the single dedupe
        # site, so a pre-known duplicate is counted, never silently dropped.
        if normalized.is_analytics_host:
            continue
        if not want_document_bodies and normalized.is_document_url:
            continue
        if not scope_allows(scope, normalized):
            if pass_.decisions is not None:
                pass_.decisions.record(normalized.raw, PolicyRule.SCOPE)
            continue
        yield AdmittedLink(
            original_url=original,
            normalized_url=normalized,
            depth=next_depth,
        )
