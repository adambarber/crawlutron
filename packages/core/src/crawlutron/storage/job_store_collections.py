"""Persisted job collections: entries, status vocabulary, normalization.
A row is ``json.loads`` of TEXT, so every read path admits what it finds and
drops what does not survive; identity is derived on read, never from a stored flag.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from itertools import count
from typing import Any, NotRequired, Self, SupportsIndex, TypedDict, overload

from crawlutron.admission.policy import PolicyTier, read_policy
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.json_value import JsonValue as JsonValue
from crawlutron.runtime import process_state
from safe_url.host_policy import HostPolicy, allow_private_targets
from safe_url.normalized_url import NormalizedUrl, admit_or_none
from safe_url.url_redaction import redact_urls_in_text


class OrderedUrlSet(dict[NormalizedUrl, None]):
    """A set of admitted URLs that remembers insertion order.

    The persist delta slices the collection by a high-water position,
    which only a stable order makes sound; reads behave like the set replaced.
    """

    def __init__(self, urls: Iterable[NormalizedUrl] = ()) -> None:
        super().__init__()
        for url in urls:
            self[url] = None

    def add(self, url: NormalizedUrl) -> None:
        """Admit one URL at the end of the order (a repeat keeps its position)."""
        self[url] = None

    def discard(self, url: NormalizedUrl) -> None:
        """Drop one URL; the remaining members keep their relative order."""
        self.pop(url, None)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (set, frozenset)):
            return set(self) == other
        if isinstance(other, OrderedUrlSet):
            return dict.__eq__(self, other)
        return NotImplemented

    def __repr__(self) -> str:
        return f"OrderedUrlSet({list(self)!r})"


class JobKind(StrEnum):
    """Kind of crawl job."""

    WHOLE_SITE = "whole_site"
    SINGLE_SHOT = "single_shot"


class JobStatus(StrEnum):
    """Lifecycle status of a crawl job."""

    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


#: The states a compare-and-set accepts: one status, or the set a transition is
#: legal from. Named once so the sync method and its twin cannot diverge.
type Expected = JobStatus | frozenset[JobStatus]

#: The states a job never leaves. PAUSED is absent: stopped is not finished.
TERMINAL_STATUSES = frozenset({JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED})


@dataclass(frozen=True)
class FrontierEntry:
    """One canonical URL, its admitted crawl depth, and its focus priority."""

    url: NormalizedUrl
    depth: int
    priority: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "priority", _finite_priority(self.priority))

    def to_dict(self) -> FrontierEntryDict:
        return _frontier_item(self.url, self.depth, self.priority)


class FrontierEntryDict(TypedDict):
    """The stored wire form of :class:`FrontierEntry`; a zero priority is absent."""

    url: str
    depth: int
    priority: NotRequired[float]


# One process-wide counter: a version names one queue lineage, never a count two
# fresh queues could share.
_versions = count(1)


class FrontierQueue(list[FrontierEntry]):
    """The live frontier list, carrying an explicit content identity.

    ``version`` moves on every mutation but ``+=``, which only grows; ``order``
    moves on every deletion or reorder, except through ``discard_logged``.
    """

    version: int
    order: int

    def __init__(self, entries: Iterable[FrontierEntry] = ()) -> None:
        super().__init__(entries)
        self.version = next(_versions)
        self.order = self.version

    def assign(self, entries: Iterable[FrontierEntry]) -> None:
        """Replace the whole content; assigning an equal list is not a change."""
        replacement = list(entries)
        if replacement != self:
            self[:] = replacement

    def _bump(self, *, order: bool = False) -> None:
        self.version = next(_versions)
        if order:
            self.order = self.version

    def append(self, entry: FrontierEntry, /) -> None:
        super().append(entry)
        self._bump()

    def extend(self, entries: Iterable[FrontierEntry], /) -> None:
        super().extend(entries)
        self._bump()

    def insert(self, index: SupportsIndex, entry: FrontierEntry, /) -> None:
        super().insert(index, entry)
        self._bump(order=True)

    def pop(self, index: SupportsIndex = -1, /) -> FrontierEntry:
        entry = super().pop(index)
        self._bump(order=True)
        return entry

    def remove(self, entry: FrontierEntry, /) -> None:
        super().remove(entry)
        self._bump(order=True)

    def clear(self) -> None:
        super().clear()
        self._bump(order=True)

    def __delitem__(self, index: SupportsIndex | slice, /) -> None:
        super().__delitem__(index)
        self._bump(order=True)

    def discard_logged(
        self, entries: Iterable[FrontierEntry], /, *, removed: Iterable[FrontierEntry]
    ) -> None:
        """Remove entries the persist deletes anyway: the one order-free deletion.

        ``removed`` is the logged batch, equal to ``entries`` and each present; the
        identity doors move ``order``, so the log is this deletion's proof.
        """
        doomed = Counter(entries)
        if doomed != Counter(removed):
            raise ValueError("the discarded batch and the logged removals disagree")
        missing = [entry for entry in doomed if entry not in self]
        if missing:
            raise ValueError(f"a logged removal is not in the queue: {missing[0]!r}")
        kept: list[FrontierEntry] = []
        for entry in self:
            if doomed[entry]:
                doomed[entry] -= 1
            else:
                kept.append(entry)
        list.__setitem__(self, slice(None), kept)
        self._bump()

    def __imul__(self, count: SupportsIndex, /) -> Self:
        super().__imul__(count)
        self._bump(order=True)
        return self

    @overload
    def __setitem__(self, index: SupportsIndex, value: FrontierEntry, /) -> None: ...

    @overload
    def __setitem__(self, index: slice, value: Iterable[FrontierEntry], /) -> None: ...

    def __setitem__(
        self, index: SupportsIndex | slice, value: FrontierEntry | Iterable[FrontierEntry], /
    ) -> None:
        if isinstance(index, slice):
            if not isinstance(value, Iterable):
                raise TypeError("a slice takes an iterable of frontier entries")
            super().__setitem__(index, value)
        elif isinstance(value, Iterable):
            raise TypeError("an index takes one frontier entry")
        else:
            super().__setitem__(index, value)
        self._bump(order=True)

    def sort(self, *, key: Callable[[FrontierEntry], Any] | None = None, reverse: bool = False) -> None:
        if key is None:
            raise TypeError("a frontier queue has no natural order; pass a key")
        super().sort(key=key, reverse=reverse)
        self._bump(order=True)

    def reverse(self) -> None:
        super().reverse()
        self._bump(order=True)


class _FrontierPriorityRefused(ValueError):
    """A frontier priority that is not a finite number: nan sorts nowhere."""


def _priority_refused(value: object) -> _FrontierPriorityRefused:
    return _FrontierPriorityRefused(f"frontier priority must be a finite number, got {value!r}")


def _finite_priority(value: object) -> float:
    """``value`` as a finite float, or a named refusal (a bool is not a score)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _priority_refused(value)
    try:
        number = float(value)
    except OverflowError:
        raise _priority_refused(value) from None
    if not math.isfinite(number):
        raise _priority_refused(value)
    return number


def _frontier_item(url: NormalizedUrl, depth: int, priority: float) -> FrontierEntryDict:
    """The ONE spelling of a persisted frontier item: digest, JSON column, table row.

    A zero priority is omitted, so no-focus entries keep their historical bytes
    and an upgraded job's first save stays a no-op.
    """
    item: FrontierEntryDict = {"url": url.raw, "depth": depth}
    if priority:
        item["priority"] = priority
    return item


def _entry_priority(value: Mapping[str, object]) -> float:
    """A persisted item's priority: absent is 0.0; malformed is refused, never coerced."""
    if "priority" not in value:
        return 0.0
    return _finite_priority(value["priority"])


#: The historical bare-text entry a pre-entry-shape row carried. The reader no
#: longer forgives it (the write side cannot emit it); it names what was lost.
type _PersistedJSON = object

_logger = logging.getLogger(__name__)


class _FrontierDepthRefused(ValueError):
    """A persisted frontier depth no int represents: infinity, not a bad spelling."""


def job_max_pages(policy: CrawlPolicy | dict[str, JsonValue] | None, tier: PolicyTier | None = None) -> int:
    return read_policy(policy, tier).limits.max_pages


#: The private-target decision is a key input: it flips at runtime and a refusal is
#: memoized too, so a newer decision reaches a new entry, never the stale answer.
@lru_cache(maxsize=4096)
def _admit_cached(raw: str, policy: HostPolicy, _private_targets: bool) -> NormalizedUrl | None:
    """Admit ``raw`` once per (raw, policy, private-target decision); repeats read the memo."""
    return admit_or_none(raw, policy=policy)


def _reset() -> None:
    """Drop the memoized URL admissions (test isolation)."""
    _admit_cached.cache_clear()


def _has() -> bool:
    """Whether the URL-admission memo holds any entry right now."""
    return _admit_cached.cache_info().currsize > 0


process_state.register(__name__, _reset, _has)


class _PersistedNumericRefused(ValueError):
    """A persisted value that is not a count: a bool, infinity or NaN -- not a bad spelling."""


def _is_finite_number(value: float | str) -> bool:
    """Whether ``value``'s numeric reading is finite; a non-number spelling is int()'s to report."""
    try:
        return math.isfinite(float(value))
    except ValueError:
        return True


def _finite_int(value: object) -> int:
    """A persisted number as a non-negative int; a bool or non-finite one is a named refusal."""
    if isinstance(value, bool):
        raise _PersistedNumericRefused(f"a bool is not a persisted number: {value!r}")
    if not isinstance(value, int | float | str):
        raise TypeError(f"not a persisted number: {type(value).__name__}")
    if isinstance(value, float | str) and not _is_finite_number(value):
        raise _PersistedNumericRefused(f"persisted number must be finite, got {value!r}")
    return max(0, int(value))


def read_transient_retries(retries: dict[str, int], *, host_policy: HostPolicy) -> dict[NormalizedUrl, int]:
    """The retry column's text keys re-admitted against the live policy."""
    admitted_retries: dict[NormalizedUrl, int] = {}
    for url, attempts in retries.items():
        try:
            key = _admit_cached(url, host_policy, allow_private_targets())
            if key is not None:
                admitted_retries[key] = _finite_int(attempts)
        except _PersistedNumericRefused:
            _logger.warning(
                "persisted_numeric_corrupt",
                extra={"field": "transient_retries", "url": redact_urls_in_text(url)},
            )
        except (TypeError, ValueError):
            continue
    return admitted_retries


def _entry_depth(value: object, fallback: int) -> int:
    """``value`` as a non-negative int; an infinite one is a named refusal."""
    if isinstance(value, bool):
        return fallback
    if not isinstance(value, int | float | str):
        return fallback
    try:
        return max(0, int(value))
    except OverflowError:
        raise _FrontierDepthRefused(f"frontier depth must be finite, got {value!r}") from None
    except (TypeError, ValueError):
        return fallback


def _entry_payload(entry: FrontierEntry) -> FrontierEntryDict:
    """The write edge: one record to its declared wire form. A non-entry in the
    frontier is a writer bug and dies here (AttributeError), never lands as a
    row the reader has to forgive."""
    return entry.to_dict()


def normalize_frontier(
    values: object,
    *,
    root_url: str | NormalizedUrl | None,
    policy: CrawlPolicy,
    host_policy: HostPolicy,
) -> tuple[list[FrontierEntry], list[str]]:
    """Coerce a persisted frontier's entry records into ``FrontierEntry``s.

    Canonicalize: coerce shape, keep the shallowest depth, drop the unusable.
    Returns the dropped records' raw urls too, so rows can be deleted."""
    if not isinstance(values, list):
        return [], []
    canonical_root = admit_or_none(root_url, policy=host_policy)
    legacy_depth = policy.limits.max_depth
    entries: dict[NormalizedUrl, FrontierEntry] = {}
    order: list[NormalizedUrl] = []
    dropped: list[str] = []

    def _keep_shallowest(url: NormalizedUrl, entry_depth: int, raw_url: str, priority: float) -> None:
        """First sighting keeps its slot; a later shallower one replaces it."""
        previous = entries.get(url)
        if previous is None:
            entries[url] = FrontierEntry(url=url, depth=entry_depth, priority=priority)
            order.append(url)
        elif entry_depth < previous.depth:
            entries[url] = FrontierEntry(url=url, depth=entry_depth, priority=priority)
        else:
            dropped.append(raw_url)

    for value in values:
        if not isinstance(value, dict):
            continue
        raw_url = value.get("url")
        depth = value.get("depth", legacy_depth)
        if not isinstance(raw_url, str) or not raw_url:
            continue
        url = _admit_cached(raw_url, host_policy, allow_private_targets())
        if url is None:
            continue
        try:
            entry_depth = 0 if url == canonical_root else _entry_depth(depth, legacy_depth)
        except _FrontierDepthRefused:
            _logger.warning(
                "frontier_entry_corrupt",
                extra={"url": redact_urls_in_text(raw_url), "depth": repr(depth)},
            )
            dropped.append(raw_url)
            continue
        _keep_shallowest(url, entry_depth, raw_url, _entry_priority(value))
    return [entries[url] for url in order], dropped


def normalize_visited(visited: list[str], *, host_policy: HostPolicy) -> OrderedUrlSet:
    """Coerce a persisted visited column to admitted values, keeping only what
    admits: text must pass admission, an admitted value keeps its identity.
    The collection is the insertion-ordered set; the load lands in one order.
    """
    normalized = OrderedUrlSet()
    for url in visited:
        if isinstance(url, str) and url:
            admitted = _admit_cached(url, host_policy, allow_private_targets())
            if admitted is not None:
                normalized.add(admitted)
    return normalized


__all__ = [
    "TERMINAL_STATUSES",
    "FrontierEntry",
    "FrontierQueue",
    "JobKind",
    "JobStatus",
    "OrderedUrlSet",
    "job_max_pages",
    "normalize_frontier",
    "normalize_visited",
    "read_transient_retries",
]
