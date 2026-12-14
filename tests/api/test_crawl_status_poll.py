"""The status-poll door answers a running job without deserializing it (#1149).

``stored_response_payload`` backs GET /v1/crawl/{id}, which a client polls while a
crawl runs, so the accumulator and frontier load belongs after the terminality check.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from crawlutron.models.crawl_pending import CrawlPendingError
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.json_value import JsonValue
from crawlutron.service.crawl_endpoint_cores import stored_response_payload
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.job_store_accumulators import JobAccumulators
from tests._job_harnesses import make_job_store

if TYPE_CHECKING:
    from collections.abc import Iterator

    from crawlutron.storage.job_store import JobStore


#: Derived from the declaring class: a new deserializing door cannot slip past the guard.
_LOAD_DOORS = tuple(
    sorted(name for name in vars(JobAccumulators) if name.startswith("read_") and not name.startswith("_"))
)


@pytest.fixture
def store(tmp_path) -> Iterator[JobStore]:
    """One real store over a temp database, closed at teardown for the leak gate."""
    opened = make_job_store(str(tmp_path))
    try:
        yield opened
    finally:
        opened.close()


def _page(index: int) -> dict[str, JsonValue]:
    return {"url": f"http://example.com/{index}", "status": "success"}


async def _single_shot(store: JobStore, results: list[dict[str, JsonValue]] | None = None) -> None:
    """Create one single-shot job, optionally with a saved results batch."""
    await store.acreate_single_shot("job-1", "http://example.com/", CrawlPolicy())
    if results is None:
        return
    job = await store.aload_for_caller("job-1", "")
    assert job is not None
    job.results = results
    assert await store.asave(job) is True


def _record_loads(monkeypatch, calls: list[str]) -> None:
    """Keep every accumulator door working but note which ones ran."""
    for door in _LOAD_DOORS:
        original = getattr(JobAccumulators, door)

        def recorded(self, job_id, *args, _door=door, _original=original, **kwargs):
            calls.append(_door)
            return _original(self, job_id, *args, **kwargs)

        monkeypatch.setattr(JobAccumulators, door, recorded)


async def test_a_pending_poll_never_deserializes_the_accumulators(store, monkeypatch):
    """The running-job answer comes from the status row alone."""
    await _single_shot(store)
    calls: list[str] = []
    _record_loads(monkeypatch, calls)

    with pytest.raises(CrawlPendingError):
        await stored_response_payload("job-1", store, None)

    assert calls == [], "a pending poll deserialized the accumulators before the status check"


async def test_a_completed_poll_still_answers_from_the_job_rows(store, monkeypatch):
    """The terminal path keeps its durable copy: the save's results, not a cache."""
    await _single_shot(store, [_page(7)])
    await store.aset_status("job-1", JobStatus.COMPLETED, expected=JobStatus.PENDING)
    calls: list[str] = []
    _record_loads(monkeypatch, calls)

    assert await stored_response_payload("job-1", store, None) == _page(7)
    assert "read_results" in calls, "the recorder never fired, so the pending row proves nothing"
    assert set(calls) == set(_LOAD_DOORS)


async def test_a_poll_of_a_tombstoned_job_answers_nothing(store):
    """A delete that still serves the old body would be worse than one that fails."""
    await _single_shot(store, [_page(1)])
    assert await store.adelete("job-1") is True

    assert await stored_response_payload("job-1", store, None) is None
