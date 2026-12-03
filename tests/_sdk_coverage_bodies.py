"""Shared request/response bodies for the SDK client coverage tests."""

from __future__ import annotations

import httpx

_ERROR_BODY = {"code": "busy", "message": "busy", "details": {}}

_READY = {
    "status": "ready",
    "active_requests": 0,
    "max_active_requests": 8,
    "saturated": False,
}

_JOB_STATUS = {
    "job_id": "j1",
    "status": "running",
    "root_url": "https://example.com/",
    "kind": "resumable",
    "created_at": 1.0,
    "updated_at": 1.0,
    "frontier_size": 1,
    "visited_size": 1,
    "results_count": 1,
}

_WATCH_STATE = {
    "watch_id": "w1",
    "owner": "u",
    "url": "https://example.com/",
    "interval_seconds": 60,
    "status": "active",
    "next_check_at": 1.0,
    "last_checked_at": None,
    "created_at": 1.0,
    "updated_at": 1.0,
}

_SEARCH_BODY = {
    "success": True,
    "query": "hello",
    "provider": "x",
    "limit": 2,
    "data": [],
}


def _scripted(statuses, seen, ok_body):
    """Replay ``statuses`` per request, returning ``ok_body`` on 200."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        index = min(len(seen) - 1, len(statuses) - 1)
        status = statuses[index]
        if status == 200:
            return httpx.Response(200, json=ok_body)
        return httpx.Response(status, json=_ERROR_BODY, headers={"Retry-After": "2"})

    return handler
