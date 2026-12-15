"""Durable sync-crawl slot rows shared by every worker process.

At ``CRAWLUTRON_WORKERS > 1`` one coordination table enforces the per-caller bound; the
SQL lives in ``crawlutron.storage.sync_slots`` so the crawl-job store counts the same rows.
"""

from __future__ import annotations

from crawlutron.storage import sync_slots
from crawlutron.storage.coordination_store import CoordinationStore, atwin
from crawlutron.storage.migrations.manifest import StoreSchema

__all__ = ["CoordinationSyncSlotsStore"]


class CoordinationSyncSlotsStore(CoordinationStore):
    """Sync-crawl slot rows shared across all worker processes."""

    schema = StoreSchema.COORDINATION_SYNC_SLOTS

    def reserve(
        self,
        caller_id: str,
        max_concurrency: int,
        already_active: int = 0,
        now: float | None = None,
    ) -> str | None:
        """Reserve one slot atomically; ``None`` refuses an over-quota admit."""
        return sync_slots.reserve(
            self._conn,
            self._lock,
            caller_id,
            max_concurrency=max_concurrency,
            already_active=already_active,
            now=now,
        )

    def release(self, caller_id: str, slot_id: str) -> None:
        """Delete one reserved sync slot; the unbounded sentinel reserves nothing."""
        sync_slots.release(self._conn, self._lock, caller_id, slot_id)

    def count_active(self, caller_id: str, now: float | None = None) -> int:
        """Non-stale reserved slots for ``caller_id`` at ``now``."""
        return sync_slots.count_active(self._conn, self._lock, caller_id, now)

    def stale(self, cutoff: float) -> int:
        """Delete slots older than ``cutoff``; return the count deleted."""
        return sync_slots.purge_stale(self._conn, self._lock, cutoff)

    areserve = atwin(reserve)
    arelease = atwin(release)
    acount_active = atwin(count_active)
    astale = atwin(stale)
