"""Shared hermetic httpx handlers for the CLI behavior suites."""

from __future__ import annotations

import json

import httpx


def _transport(handler):
    return httpx.MockTransport(handler)


def _json_handler(status_code: int, payload: object, capture: list[httpx.Request] | None = None):
    """Return a MockTransport handler that answers ``status_code`` with ``payload``."""

    def handle(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            capture.append(request)
        body = json.dumps(payload).encode("utf-8") if not isinstance(payload, bytes) else payload
        return httpx.Response(status_code, content=body, headers={"content-type": "application/json"})

    return handle


def _failing_handler(exc: BaseException):
    def handle(request: httpx.Request) -> httpx.Response:
        raise exc

    return handle


def _trace_handler(crawl_body: bytes, trace_body: bytes, requested: list[str] | None = None):
    """A 200 handler answering /trace from ``trace_body`` and the crawl from ``crawl_body``."""

    def handle(request: httpx.Request) -> httpx.Response:
        if requested is not None:
            requested.append(str(request.url))
        body = trace_body if "/trace" in request.url.path else crawl_body
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    return handle


def _accept_then_complete(first_body: bytes, completed: bytes):
    state = {"first": True}

    def handle(request: httpx.Request) -> httpx.Response:
        if state["first"]:
            state["first"] = False
            return httpx.Response(202, content=first_body, headers={"content-type": "application/json"})
        return httpx.Response(200, content=completed, headers={"content-type": "application/json"})

    return handle
