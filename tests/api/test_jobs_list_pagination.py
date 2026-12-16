"""GET /v1/jobs pagination: a bounded page, exact slices, and the caller total.

The list route returns a caller's jobs newest-first (created_at DESC). Pagination
must not re-materialize the whole per-caller set per request; the page size is capped.
"""

from __future__ import annotations

import pytest

from crawlutron.vocabulary.limits import DEFAULT_JOB_LIST_LIMIT, MAX_JOB_LIST_LIMIT
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical


def _seed_jobs(job_store, count: int, owner: str = "") -> list[str]:
    """Create ``count`` jobs for ``owner`` and return their job_ids, oldest first."""
    out: list[str] = []
    for i in range(count):
        job = job_store.create(f"https://example.test/job-{i}", UNRESTRICTED_HOST_POLICY, owner=owner)
        out.append(job.job_id)
    return out


async def test_page_2_returns_the_exact_slice(keyed_client, job_store):
    job_ids = _seed_jobs(job_store, 12, owner="key_a")

    resp = await keyed_client.get("/v1/jobs", params={"limit": 5, "offset": 5})
    assert resp.status_code == 200
    body = resp.json()
    # Newest-first: the seed order is oldest->newest, so offset 5 skips the 5 newest.
    assert body["total"] == 12
    assert [row["job_id"] for row in body["jobs"]] == list(reversed(job_ids))[5:10]


async def test_a_listed_row_carries_the_counts_the_single_read_reports(keyed_client, job_store):
    """GET /v1/jobs and GET /v1/jobs/{id} must not disagree about a job's counts (#1194)."""
    job = job_store.create("https://example.test/counted", UNRESTRICTED_HOST_POLICY, owner="key_a")
    loaded = await job_store.aload(job.job_id)
    assert loaded is not None
    loaded.visited.add(canonical("https://example.test/page"))
    loaded.results = [{"url": "https://example.test/page", "status": "success"}]
    assert await job_store.asave(loaded)

    listed = (await keyed_client.get("/v1/jobs")).json()["jobs"][0]
    single = (await keyed_client.get(f"/v1/jobs/{job.job_id}")).json()

    assert (listed["visited_size"], listed["results_count"]) == (1, 1)
    assert (listed["visited_size"], listed["results_count"]) == (
        single["visited_size"],
        single["results_count"],
    )


async def test_offset_past_the_end_returns_an_empty_page(keyed_client, job_store):
    _seed_jobs(job_store, 3, owner="key_a")

    resp = await keyed_client.get("/v1/jobs", params={"limit": 5, "offset": 10})
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 3
    assert body["jobs"] == []


async def test_a_keyed_caller_never_sees_another_callers_jobs(keyed_client, job_store):
    """A keyed caller never sees another caller's jobs, paged or not."""
    job_store.create("https://example.test/foreign", UNRESTRICTED_HOST_POLICY, owner="other")
    job_ids = _seed_jobs(job_store, 2, owner="key_a")

    resp = await keyed_client.get("/v1/jobs", params={"limit": 10, "offset": 0})
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 2
    assert [row["job_id"] for row in body["jobs"]] == list(reversed(job_ids))


@pytest.mark.parametrize("limit", [MAX_JOB_LIST_LIMIT + 1, 0], ids=["above-the-cap", "below-one"])
async def test_out_of_range_limits_are_rejected(keyed_client, job_store, limit):
    resp = await keyed_client.get("/v1/jobs", params={"limit": limit})
    assert resp.status_code == 422


async def test_default_limit_caps_the_page(keyed_client, job_store):
    _seed_jobs(job_store, DEFAULT_JOB_LIST_LIMIT + 5, owner="key_a")

    resp = await keyed_client.get("/v1/jobs")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["jobs"]) == DEFAULT_JOB_LIST_LIMIT
    assert body["total"] == DEFAULT_JOB_LIST_LIMIT + 5
