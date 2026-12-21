"""Stored-crawl fixtures shared by prospective and retrospective explain tests."""

from __future__ import annotations

from contextlib import asynccontextmanager

from crawlutron.storage.job_store import JobStatus
from crawlutron.vocabulary.robots import RobotsSource
from crawlutron_rest.api.explain_router import router as explain_router
from crawlutron_rest.api.keys_router import router as keys_router
from crawlutron_rest.api.mcp_router import router as mcp_router
from tests._api_harnesses import isolated_client

ADMITTED_URL = "https://example.com/a"
EXPLAIN_SERVICE_ROUTERS = {"explain": explain_router, "keys": keys_router, "mcp": mcp_router}


@asynccontextmanager
async def _explain_isolated(tmp_path):
    """Serve an isolated explain router with job/result stores and keys."""
    async with isolated_client(tmp_path, routers={"explain": explain_router}) as (
        client,
        job_store,
        result_store,
        _keys,
    ):
        yield client, job_store, result_store


async def get_json(client, path: str, params: dict[str, object] | None = None):
    """GET a 200 JSON body from a test client."""
    response = await client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def explain_and_admit(client, url: str):
    """Fetch the prospective explain JSON and the matching admit verdict together."""
    response = await client.get("/v1/explain", params={"url": url})
    admitted = (await client.post("/v1/admit", json={"url": url})).json()
    return response, admitted


def install_robots_loader(
    monkeypatch,
    fetched: list[tuple[str, int, object]],
    rules: tuple[tuple[bool, str], ...] = (),
) -> None:
    """Install one recording robots loader returning the supplied rules and recording exact loader args."""
    from crawlutron.admission import explain_core
    from crawlutron.transport import robots as robots_transport

    async def _rules_loader(target, fetcher, timeout_seconds, *, fetch_and_decode=None, policy=None):
        fetched.append((target.raw, timeout_seconds, policy))
        return robots_transport.RobotsRules(list(rules), [], None, RobotsSource.policy)

    monkeypatch.setattr(explain_core, "load_robots_rules", _rules_loader)


def page_record(
    url: str,
    *,
    classification: str = "rendered",
    status: str = "success",
    extraction_ms: int = 12,
    pinned_ip: str = "203.0.113.7",
) -> dict[str, object]:
    """One stored result page with attempt timing and a pinned-IP leak marker."""
    return {
        "original_url": url,
        "normalized_url": url,
        "final_url": url,
        "status": status,
        "classification": classification,
        "selected_strategy": "HTTP_DECLARED_CRAWLER",
        "attempted_strategies": [
            {
                "strategy": "HTTP_DECLARED_CRAWLER",
                "status": status,
                "classification": classification,
                "http_status": 200 if status == "success" else None,
                "content_type": "text/html",
                "elapsed_ms": 9,
                "error": None,
            }
        ],
        "diagnostics": {"extraction_ms": extraction_ms, "pinned_ip": pinned_ip},
        "error": None,
    }


async def seed_job(
    job_store,
    request_id: str,
    pages: list[dict[str, object]],
    *,
    owner: str = "",
    status: JobStatus = JobStatus.COMPLETED,
    manifest: dict[str, object] | None = None,
    stats: dict[str, int] | None = None,
    whole_site: bool = False,
) -> None:
    """Persist one crawl row with its stored response envelope and requested state."""
    policy = {"limits": {"max_pages": 7, "max_depth": 3, "max_discovered_links": 11}}
    if whole_site:
        await job_store.acreate(ADMITTED_URL, policy, owner=owner, job_id=request_id)
    else:
        await job_store.acreate_single_shot(request_id, ADMITTED_URL, policy, owner=owner)
    job = await job_store.aload(request_id)
    envelope: dict[str, object] = {
        "request_id": request_id,
        "submitted_count": len(pages),
        "policy_schema_version": "",
        "success": True,
        "results": pages,
        "policy_manifest": manifest,
    }
    job.results = [envelope]
    if stats:
        if whole_site:
            job.stats.update(stats)
        else:
            job.stats = dict(stats)
    await job_store.asave(job)
    if status is not JobStatus.PENDING:
        await job_store.aset_status(request_id, status, expected=JobStatus.PENDING)


__all__ = [
    "ADMITTED_URL",
    "EXPLAIN_SERVICE_ROUTERS",
    "explain_and_admit",
    "explain_router",
    "get_json",
    "install_robots_loader",
    "page_record",
    "seed_job",
]
