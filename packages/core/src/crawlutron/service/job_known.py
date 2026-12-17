"""Bounded occupied-set view for a whole-site runner tick."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from crawlutron.admission.admission import (
    JobAdmissionContext,
    admitted_page_identities,
)
from crawlutron.admission.admission_scope import LinkCandidate, frontier_identity
from crawlutron.storage.job_store import CrawlJobState, JobStore
from safe_url.normalized_url import NormalizedUrl

__all__ = ["KnownIdentities", "known_for_candidates"]


class KnownIdentities:
    """A bounded membership view plus the true occupied count from SQL."""

    def __init__(self, items: Iterable[NormalizedUrl], occupied: int) -> None:
        self._members = set(items)
        self._occupied = occupied

    def __contains__(self, identity: object) -> bool:
        return identity in self._members

    def __len__(self) -> int:
        return len(self._members)

    def __bool__(self) -> bool:
        return bool(self._members)

    def occupied_count(self) -> int:
        """Distinct occupied pages: visited, queued and in-flight."""
        return self._occupied

    def add(self, url: NormalizedUrl) -> None:
        if url not in self._members:
            self._members.add(url)
            self._occupied += 1

    def discard(self, url: object) -> None:
        if url in self._members:
            self._members.discard(url)
            self._occupied -= 1

    def update(self, urls: Iterable[NormalizedUrl]) -> None:
        for url in urls:
            self.add(url)


async def known_for_candidates(
    job_store: JobStore,
    job: CrawlJobState,
    candidates: Sequence[LinkCandidate],
    context: JobAdmissionContext,
) -> KnownIdentities:
    """Build this tick's bounded occupied set from state plus store matches."""
    base = admitted_page_identities(job, host_policy=context.host_policy)
    identities: dict[str, NormalizedUrl] = {}
    for link in candidates:
        admitted = frontier_identity(link, host_policy=context.host_policy)
        if admitted is not None:
            identities[admitted.raw] = admitted
    if identities:
        matched = await job_store.aknown_among(job.job_id, identities.keys())
        base.update(identities[raw] for raw in matched)
    extra = [entry.url.raw for entry in job.in_flight]
    extra.extend(url.raw for url in job.visited)
    extra.extend(entry.url.raw for entry in job.frontier)
    occupied = await job_store.aoccupied_count(job.job_id, extra)
    return KnownIdentities(base, occupied)
