"""Crash recovery for staged result rows left behind by terminal publication."""

from __future__ import annotations

from crawlutron.storage.job_store import TERMINAL_STATUSES, JobStatus, JobStore
from crawlutron.storage.result_store import CrawlResultStore

__all__ = ["recover_staged_results"]

_TERMINAL_VALUES = frozenset(status.value for status in TERMINAL_STATUSES)


def recover_staged_results(job_store: JobStore, result_store: CrawlResultStore) -> int:
    """Promote a completed job's staged payload; discard stages of failed or gone jobs."""
    resolved = 0
    for key, owner in result_store.staged_entries():
        row = job_store.status_row(key.request_id)
        if row is None:
            result_store.discard_staged(key.request_id, claim_token=key.claim_token)
            resolved += 1
            continue
        status = row["status"]
        if status == JobStatus.COMPLETED.value:
            if result_store.has_live_result(key.request_id):
                result_store.discard_staged(key.request_id, claim_token=key.claim_token)
            else:
                result_store.promote_staged(key.request_id, owner=owner, claim_token=key.claim_token)
            resolved += 1
        elif status in _TERMINAL_VALUES:
            result_store.discard_staged(key.request_id, claim_token=key.claim_token)
            resolved += 1
    return resolved
