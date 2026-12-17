"""KnownIdentities carries the true occupied count through admission and retry."""

from __future__ import annotations

import pytest

from crawlutron.admission.admission import JobAdmissionContext
from crawlutron.admission.occupied import occupied_size
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_policy_limits import CrawlPolicyLimits
from crawlutron.service.job_batch import absorb_batch
from crawlutron.service.job_known import known_for_candidates
from crawlutron.storage.job_store import FrontierEntry, OrderedUrlSet
from crawlutron.storage.safe_db import allow_on_loop
from tests._policy_factories import canonical, deployment_tier
from tests._result_builders import engine_result

_ROOT = "https://occupied.test/"


def _policy() -> CrawlPolicy:
    return CrawlPolicy(limits=CrawlPolicyLimits(max_depth=2, max_pages=100, respect_robots=False))


def _context(policy: CrawlPolicy) -> JobAdmissionContext:
    return JobAdmissionContext.create(policy, deployment_tier(), CrawlerSettings.from_mapping({}))


def _seed_job(job_store, root, *, extra=(), visited=()):
    with allow_on_loop():
        job = job_store.create(root.raw, _policy())
        job.frontier = [FrontierEntry(root, 0), *extra]
        job.visited = OrderedUrlSet(visited)
        assert job_store.save(job) is True
    return job


async def _loaded_entry(job_store, job_id: str):
    state = await job_store.areload_state(job_id)
    assert state is not None
    entry = state.frontier.pop(0)
    state.in_flight = [entry]
    return state, entry


def _extra(state) -> list[str]:
    extra = [entry.url.raw for entry in state.in_flight]
    extra.extend(url.raw for url in state.visited)
    extra.extend(entry.url.raw for entry in state.frontier)
    return extra


async def _assert_matches_sql(job_store, job_id: str, state, known) -> int:
    count = known.occupied_count()
    assert count == await job_store.aoccupied_count(job_id, _extra(state))
    return count


@pytest.mark.asyncio
async def test_known_occupied_count_equals_sql_union_and_counts_admissions(job_store):
    root = canonical(f"{_ROOT}root")
    queued = canonical(f"{_ROOT}queued")
    seen = canonical(f"{_ROOT}seen")
    fresh = f"{_ROOT}fresh"
    policy = _policy()
    job = _seed_job(job_store, root, visited=[seen])
    state, entry = await _loaded_entry(job_store, job.job_id)
    state.frontier = [FrontierEntry(queued, 1)]
    context = _context(policy)

    known = await known_for_candidates(job_store, state, [], context)
    assert await _assert_matches_sql(job_store, job.job_id, state, known) == 3
    known.discard(canonical(f"{_ROOT}absent"))
    known.add(queued)
    assert known.occupied_count() == 3
    assert occupied_size(known) == 3
    assert occupied_size({root, queued, seen}) == 3

    resolved = {entry.url: engine_result(entry.url.raw, "rendered", links=[fresh])}
    failed = await absorb_batch(state, [entry], resolved, context, known)
    assert failed == 0
    assert canonical(fresh) in known
    assert await _assert_matches_sql(job_store, job.job_id, state, known) == 4


@pytest.mark.asyncio
async def test_transient_retry_discard_then_requeue_keeps_occupied_count(job_store):
    root = canonical(f"{_ROOT}retry-root")
    other = canonical(f"{_ROOT}other")
    policy = _policy()
    job = _seed_job(job_store, root, extra=[FrontierEntry(other, 1)])
    state, entry = await _loaded_entry(job_store, job.job_id)
    context = _context(policy)
    known = await known_for_candidates(job_store, state, [], context)
    before = await _assert_matches_sql(job_store, job.job_id, state, known)
    assert before == 2

    failed = await absorb_batch(state, [entry], {}, context, known)

    assert failed == 0
    assert await _assert_matches_sql(job_store, job.job_id, state, known) == before
    assert sum(1 for queued_entry in state.frontier if queued_entry.url == entry.url) == 1
    assert state.transient_retries[entry.url] == 1
