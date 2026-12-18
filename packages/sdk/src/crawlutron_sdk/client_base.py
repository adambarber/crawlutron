"""Shared base class, budget binding, and response shaping for the SDK clients."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Never, TypedDict, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ._client_support import json_body, retry_gate, retry_wait
from ._deadline import Budget, Timing
from .errors import CrawlutronError, CrawlutronTransportError, error_from_response
from .wire import DEFAULT_BASE_URL, DEFAULT_TIMEOUT_SECONDS, Endpoint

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
        base_url: str = DEFAULT_BASE_URL,
        api_key: str | None = None,
        timeout: float | None = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None,
        timing: Timing | None = None,
    ) -> None:
        self._endpoint = Endpoint(base_url, api_key, timeout=timeout)
        self._transport = transport
        self._timing = timing if timing is not None else Timing()
        self._client: httpx.Client | httpx.AsyncClient | None = None

    def _headers(self) -> dict[str, str]:
        return self._endpoint.headers()

    def _client_kwargs(self) -> _ClientKwargs:
        return {
            "base_url": self._endpoint.base_url,
            "timeout": self._endpoint.timeout,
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

    def _invalid_response(self, response: httpx.Response, model_name: str) -> CrawlutronError:
        return CrawlutronError(
            f"invalid {model_name} response with status {response.status_code}",
            code="invalid_response",
            status_code=response.status_code,
        )

    def _success_body(self, response: httpx.Response, model_name: str) -> dict[str, object]:
        """Decode a 2xx body strictly: non-JSON or a non-object body is invalid."""
        try:
            payload = response.json()
        except ValueError:
            raise self._invalid_response(response, model_name) from None
        if not isinstance(payload, dict):
            raise self._invalid_response(response, model_name)
        return {str(key): value for key, value in payload.items()}

    def _finish(
        self,
        response: httpx.Response,
        model: type[_ModelT],
        *,
        accepted_if_pending: bool = False,
    ) -> _ModelT:
        """Validate one response body against ``model`` after status checking."""
        if response.status_code >= 400 or (accepted_if_pending and response.status_code == 202):
            self._raise_for_status(
                response.status_code, json_body(response), accepted_if_pending=accepted_if_pending
            )
        body = self._success_body(response, model.__name__)
        try:
            return model.model_validate(body)
        except ValidationError:
            raise self._invalid_response(response, model.__name__) from None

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
        return self._endpoint.timeout

    def _remaining(self, budget: Budget | None) -> float | None:
        """The timeout one send may spend, refusing an already spent budget."""
        if budget is None:
            return None
        if budget.exhausted():
            raise CrawlutronTransportError("retry budget exhausted", status_code=None)
        return budget.remaining()

    def _retry_delay(self, method: str, response: httpx.Response, budget: Budget | None) -> float | None:
        """The bounded wait before a retry, or None when the answer is final."""
        if not retry_gate(method, response):
            return None
        wait = retry_wait(response)
        if budget is None:
            return wait
        return budget.cap(wait)

    def _retry(
        self,
        send: Callable[[float | None], httpx.Response],
        sleep: Callable[[float], None],
        method: str,
        budget: Budget | None = None,
    ) -> httpx.Response:
        """Send once, re-sending a 429/503 answer only for an idempotent method."""
        response = send(self._remaining(budget))
        for _ in range(_MAX_RETRIES):
            delay = self._retry_delay(method, response, budget)
            if delay is None:
                return response
            sleep(delay)
            response = send(self._remaining(budget))
        return response

    async def _retry_async(
        self,
        send: Callable[[float | None], Awaitable[httpx.Response]],
        method: str,
        budget: Budget | None = None,
    ) -> httpx.Response:
        """The async twin of :meth:`_retry`, waiting without blocking the loop."""
        response = await send(self._remaining(budget))
        for _ in range(_MAX_RETRIES):
            wait = self._retry_delay(method, response, budget)
            if wait is None:
                return response
            await self._timing.async_sleep(wait)
            response = await send(self._remaining(budget))
        return response
