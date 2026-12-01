"""Shared base class, budget binding, and response shaping for the SDK clients."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Never, TypedDict, TypeVar

import httpx
from pydantic import BaseModel

from ._client_support import json_body, retry_wait
from ._deadline import Budget, Timing
from .errors import CrawlutronTransportError, error_from_response

_DEFAULT_BASE_URL = "http://127.0.0.1:8765"
_DEFAULT_TIMEOUT = 300.0
_MAX_RETRIES = 3

_ModelT = TypeVar("_ModelT", bound=BaseModel)


class _ClientKwargs(TypedDict):
    base_url: str
    timeout: float | None
    headers: dict[str, str]


class _ClientBase:
    def __init__(
        self,
        *,
        base_url: str = _DEFAULT_BASE_URL,
        api_key: str | None = None,
        timeout: float | None = _DEFAULT_TIMEOUT,
        transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None,
        timing: Timing | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        self._transport = transport
        self._timing = timing if timing is not None else Timing()
        self._client: httpx.Client | httpx.AsyncClient | None = None

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self._api_key is not None:
            headers["X-API-Key"] = self._api_key
        return headers

    def _client_kwargs(self) -> _ClientKwargs:
        return {
            "base_url": self._base_url,
            "timeout": self._timeout,
            "headers": self._headers(),
        }

    def _raise_for_status(
        self,
        status_code: int,
        body: dict[str, object],
        *,
        accepted_if_pending: bool = False,
    ) -> None:
        """Raise typed errors; with ``accepted_if_pending`` also refuse a 202."""
        if accepted_if_pending and status_code == 202:
            raise error_from_response(status_code, body)
        if status_code < 400:
            return
        raise error_from_response(status_code, body)

    def _check(self, response: httpx.Response) -> None:
        """Raise typed errors for a response with no body to return."""
        self._raise_for_status(response.status_code, json_body(response))

    def _finish(
        self,
        response: httpx.Response,
        model: type[_ModelT],
        *,
        accepted_if_pending: bool = False,
    ) -> _ModelT:
        """Validate one response body against ``model`` after status checking."""
        body = json_body(response)
        self._raise_for_status(response.status_code, body, accepted_if_pending=accepted_if_pending)
        return model.model_validate(body)

    def _transport_error(self, error: httpx.HTTPError) -> CrawlutronTransportError:
        return CrawlutronTransportError(str(error), status_code=None)

    def _transport_failure(self, error: httpx.HTTPError) -> Never:
        raise self._transport_error(error) from error

    def _make_timeout(self, request_id: str, max_wait: float | None = None) -> CrawlutronTransportError:
        bound = f" within {max_wait}s" if max_wait is not None else ""
        return CrawlutronTransportError(
            f"crawl {request_id} did not reach a terminal state{bound}", status_code=None
        )

    def _budget(self, max_wait: float | None) -> Budget:
        """Bind ``max_wait`` to one deadline for the whole wait."""
        return Budget(max_wait, self._timing)

    def _request_timeout(self, remaining: float | None) -> float | None:
        """The per-request timeout: the remaining budget, else the client default."""
        if remaining is not None:
            return remaining
        return self._timeout

    def _retry(self, send: Callable[[], httpx.Response], sleep: Callable[[float], None]) -> httpx.Response:
        """Send once, retrying a 429/503 answer within the Retry-After window."""
        response = send()
        for _ in range(_MAX_RETRIES):
            if response.status_code not in (429, 503):
                return response
            sleep(retry_wait(response))
            response = send()
        return response

    async def _retry_async(self, send: Callable[[], Awaitable[httpx.Response]]) -> httpx.Response:
        """The async twin of :meth:`_retry`, waiting without blocking the loop."""
        response = await send()
        for _ in range(_MAX_RETRIES):
            if response.status_code not in (429, 503):
                return response
            await self._timing.async_sleep(retry_wait(response))
            response = await send()
        return response
