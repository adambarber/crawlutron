"""Declared SDK public-method call matrix: real clients over httpx.MockTransport.

One literal table per client class; every public method derived via dir()/inspect must
appear here, and every step asserts the exact request and exact response projection.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol, cast

import httpx

from crawlutron_sdk import (
    AdmitRequest,
    CrawlRequest,
    CrawlutronClient,
    CrawlutronClientSync,
    JobCreateRequest,
    MapRequest,
    RenderRequest,
    SearchRequest,
    WatchCreateRequest,
)
from tests._sdk_coverage_bodies import _CAPABILITIES_BODY

EXPLAIN_BODY = {
    "url": "https://example.com/a",
    "canonical_url": "https://example.com/a",
    "would_fetch": True,
    "refusal": None,
    "checks": [],
    "strategy_forecast": {},
}
RUN_BODY = {
    "request_id": "a/b",
    "total_pages": 2,
    "offset": 1,
    "limit": 2,
    "next_offset": None,
    "pages": [],
    "caps": {"recorded": False},
    "policy_manifest": None,
}


class _Dumpable(Protocol):
    def model_dump(self, *, mode: str) -> object: ...


@dataclass(frozen=True)
class _Step:
    method: str
    target: str
    body: Mapping[str, object] | None = None
    status: int = 200
    payload: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class _CallSpec:
    args: tuple[object, ...] = ()
    kwargs: Mapping[str, object] = field(default_factory=dict)
    steps: tuple[_Step, ...] = ()
    returns_none: bool = False
    expected_type: type | None = None


_CRAWL_URL = "https://example.com/a"
_JOB_STATUS = {
    "job_id": "job1",
    "root_url": _CRAWL_URL,
    "owner": "",
    "status": "pending",
    "kind": "single_shot",
    "created_at": 1.0,
    "updated_at": 1.0,
    "frontier_size": 0,
    "visited_size": 0,
    "results_count": 0,
    "cap_truncated": False,
    "stats": {},
    "error": None,
    "policy_manifest": None,
}
_WATCH_STATE: dict[str, object] = {
    "watch_id": "w1",
    "owner": "",
    "url": _CRAWL_URL,
    "webhook_url": None,
    "interval_seconds": 5,
    "status": "active",
    "validators": {},
    "next_check_at": 1.0,
    "last_checked_at": None,
    "last_outcome": None,
    "last_changed_at": None,
    "consecutive_failures": 0,
    "webhook_refusals": 0,
    "created_at": 1.0,
    "updated_at": 1.0,
}
_CRAWL_BODY = {
    "request_id": "abc",
    "submitted_count": 1,
    "policy_schema_version": "1",
    "success": True,
    "results": [],
    "delta_summary": None,
    "policy_manifest": None,
    "delivery_failures": [],
}
_ACCEPTED_BODY = {
    "status": "accepted",
    "request_id": "abc",
    "status_url": "/v1/crawl/abc",
    "webhook_url": None,
}
_AGENT_HINTS_BODY = {
    "service": "crawlutron",
    "strategies": {},
    "extractions": {},
    "guidance": [],
    "example_policies": {},
}


def _crawl_async_step() -> _Step:
    return _Step(
        "POST",
        "/v1/crawl",
        _crawl_body(async_mode=True),
        status=202,
        payload=_ACCEPTED_BODY,
    )


def _crawl_body(*, async_mode: bool) -> dict[str, object]:
    return {
        "url": _CRAWL_URL,
        "urls": None,
        "policy": {},
        "validators": {},
        "async_mode": async_mode,
        "webhook_url": None,
        "output_format": None,
        "changed_since": None,
        "baseline_request_id": None,
    }


_COMMON_CALLS: dict[str, _CallSpec] = {
    "admit": _CallSpec(
        args=(AdmitRequest(url=_CRAWL_URL),),
        steps=(
            _Step(
                "POST",
                "/v1/admit",
                {"url": _CRAWL_URL, "check_robots": False},
                payload={
                    "admitted": True,
                    "classification": None,
                    "canonical_url": _CRAWL_URL,
                    "checks": {"url": None},
                    "check_states": {"url": "pass"},
                    "robots_truncated": None,
                },
            ),
        ),
    ),
    "agent_hints": _CallSpec(
        steps=(_Step("GET", "/v1/agent-hints", payload=_AGENT_HINTS_BODY),),
    ),
    "capabilities": _CallSpec(
        steps=(_Step("GET", "/v1/capabilities", payload=_CAPABILITIES_BODY),),
    ),
    "control_job": _CallSpec(
        args=("job/1", "cancel"),
        steps=(
            _Step(
                "POST",
                "/v1/jobs/job%2F1/control",
                {"action": "cancel"},
                payload=_JOB_STATUS,
            ),
        ),
    ),
    "crawl": _CallSpec(
        args=(CrawlRequest(url=_CRAWL_URL),),
        steps=(_Step("POST", "/v1/crawl", _crawl_body(async_mode=False), payload=_CRAWL_BODY),),
    ),
    "crawl_async": _CallSpec(
        args=(CrawlRequest(url=_CRAWL_URL),),
        steps=(_crawl_async_step(),),
    ),
    "create_job": _CallSpec(
        args=(JobCreateRequest(root_url=_CRAWL_URL),),
        steps=(
            _Step(
                "POST",
                "/v1/jobs",
                {"root_url": _CRAWL_URL, "policy": {}},
                payload={
                    "job_id": "job1",
                    "status": "pending",
                    "root_url": _CRAWL_URL,
                    "created_at": 1.0,
                },
            ),
        ),
    ),
    "create_watch": _CallSpec(
        args=(WatchCreateRequest(url=_CRAWL_URL, interval_seconds=5),),
        steps=(
            _Step(
                "POST",
                "/v1/watches",
                {"url": _CRAWL_URL, "interval_seconds": 5, "webhook_url": None},
                payload=_WATCH_STATE,
            ),
        ),
    ),
    "delete_job": _CallSpec(
        args=("job/1",),
        steps=(_Step("DELETE", "/v1/jobs/job%2F1"),),
        returns_none=True,
    ),
    "delete_watch": _CallSpec(
        args=("w/1",),
        steps=(_Step("DELETE", "/v1/watches/w%2F1"),),
        returns_none=True,
    ),
    "explain": _CallSpec(
        args=(_CRAWL_URL,),
        steps=(
            _Step(
                "GET",
                "/v1/explain?url=https%3A%2F%2Fexample.com%2Fa&check_robots=false",
                payload=EXPLAIN_BODY,
            ),
        ),
    ),
    "explain_run": _CallSpec(
        args=("a/b",),
        kwargs={"limit": 2, "offset": 1},
        steps=(
            _Step(
                "GET",
                "/v1/explain/a%2Fb?limit=2&offset=1",
                payload=RUN_BODY,
            ),
        ),
    ),
    "get_crawl_result": _CallSpec(
        args=("abc",),
        steps=(_Step("GET", "/v1/crawl/abc", payload=_CRAWL_BODY),),
    ),
    "get_job": _CallSpec(
        args=("job/1",),
        steps=(_Step("GET", "/v1/jobs/job%2F1", payload=_JOB_STATUS),),
    ),
    "get_watch": _CallSpec(
        args=("w/1",),
        steps=(_Step("GET", "/v1/watches/w%2F1", payload=_WATCH_STATE),),
    ),
    "health": _CallSpec(
        steps=(_Step("GET", "/health", payload={"status": "ok"}),),
    ),
    "list_jobs": _CallSpec(
        kwargs={"limit": 2, "offset": 1},
        steps=(
            _Step(
                "GET",
                "/v1/jobs?limit=2&offset=1",
                payload={"jobs": [_JOB_STATUS], "total": 1},
            ),
        ),
    ),
    "list_watches": _CallSpec(
        steps=(_Step("GET", "/v1/watches", payload={"watches": [_WATCH_STATE]}),),
    ),
    "map_snapshot": _CallSpec(
        args=(MapRequest(url=_CRAWL_URL),),
        steps=(
            _Step(
                "POST",
                "/v1/map",
                {"url": _CRAWL_URL, "policy": {}},
                payload={
                    "url": _CRAWL_URL,
                    "links": [],
                    "sitemaps": [],
                    "feeds": [],
                    "all_urls": [],
                    "policy_manifest": None,
                },
            ),
        ),
    ),
    "policy_suggestions": _CallSpec(
        steps=(
            _Step(
                "GET",
                "/v1/policy-suggestions",
                payload={"records_examined": 0, "records_skipped": 0, "suggestions": []},
            ),
        ),
    ),
    "ready": _CallSpec(
        steps=(
            _Step(
                "GET",
                "/ready",
                payload={
                    "status": "ready",
                    "active_requests": 0,
                    "max_active_requests": 1,
                    "saturated": False,
                },
            ),
        ),
    ),
    "render": _CallSpec(
        args=(RenderRequest(url=_CRAWL_URL),),
        steps=(
            _Step(
                "POST",
                "/v1/render",
                {"url": _CRAWL_URL, "urls": None, "options": None},
                payload=_CRAWL_BODY,
            ),
        ),
    ),
    "search": _CallSpec(
        args=(SearchRequest(query="q"),),
        steps=(
            _Step(
                "POST",
                "/v1/search",
                {"query": "q", "limit": None},
                payload={
                    "success": True,
                    "query": "q",
                    "provider": "p",
                    "limit": 1,
                    "data": [],
                },
            ),
        ),
    ),
    "wait_for": _CallSpec(
        args=("abc",),
        kwargs={"max_wait": None, "poll_interval": 0.0},
        steps=(_Step("GET", "/v1/crawl/abc", payload=_CRAWL_BODY),),
    ),
}

ASYNC_CALLS: dict[str, _CallSpec] = {
    **_COMMON_CALLS,
    "aclose": _CallSpec(returns_none=True),
    "crawl_and_wait": _CallSpec(
        args=(CrawlRequest(url=_CRAWL_URL),),
        steps=(
            _crawl_async_step(),
            _Step("GET", "/v1/crawl/abc", payload=_CRAWL_BODY),
        ),
    ),
    "sync": _CallSpec(expected_type=CrawlutronClientSync),
}
SYNC_CALLS: dict[str, _CallSpec] = {
    **_COMMON_CALLS,
    "close": _CallSpec(returns_none=True),
}


def public_methods(cls: type[object]) -> frozenset[str]:
    """Every public method derived from dir()/inspect so a new method cannot escape."""
    return frozenset(
        name
        for name, member in inspect.getmembers(cls)
        if not name.startswith("_") and inspect.isfunction(member)
    )


def _handler_for(method: str, steps: tuple[_Step, ...], seen: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        assert len(seen) < len(steps), f"{method}: unexpected extra request {request.url}"
        step = steps[len(seen)]
        seen.append(request)
        assert request.method == step.method, method
        assert request.url.raw_path.decode("ascii") == step.target, method
        if step.body is None:
            assert request.content == b"", f"{method}: unexpected request body {request.content!r}"
        else:
            assert json.loads(request.content) == step.body, method
        return httpx.Response(step.status, json=step.payload)

    return handler


def _assert_result(method: str, spec: _CallSpec, result: object) -> None:
    if spec.expected_type is not None:
        assert type(result) is spec.expected_type, method
    elif spec.returns_none:
        assert result is None, method
    else:
        assert cast(_Dumpable, result).model_dump(mode="json") == spec.steps[-1].payload, method


async def run_async_case(method: str, spec: _CallSpec) -> None:
    seen: list[httpx.Request] = []
    client = CrawlutronClient(
        transport=httpx.MockTransport(_handler_for(method, spec.steps, seen)),
        base_url="http://test",
    )
    try:
        outcome = getattr(client, method)(*spec.args, **spec.kwargs)
        result = await outcome if inspect.isawaitable(outcome) else outcome
    finally:
        await client.aclose()
    assert len(seen) == len(spec.steps), method
    if isinstance(result, CrawlutronClientSync):
        try:
            _assert_result(method, spec, result)
        finally:
            result.close()
    else:
        _assert_result(method, spec, result)


def run_sync_case(method: str, spec: _CallSpec) -> None:
    seen: list[httpx.Request] = []
    client = CrawlutronClientSync(
        transport=httpx.MockTransport(_handler_for(method, spec.steps, seen)),
        base_url="http://test",
    )
    try:
        result = getattr(client, method)(*spec.args, **spec.kwargs)
    finally:
        client.close()
    assert len(seen) == len(spec.steps), method
    _assert_result(method, spec, result)


__all__ = [
    "ASYNC_CALLS",
    "EXPLAIN_BODY",
    "RUN_BODY",
    "SYNC_CALLS",
    "public_methods",
    "run_async_case",
    "run_sync_case",
]
