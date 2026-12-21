"""Typed async HTTP facade over a running crawlutron service."""

from __future__ import annotations

from typing import Literal
from urllib.parse import quote

import httpx

from ._client_support import explain_query, explain_run_path, job_list_query, payload_dict
from ._deadline import Budget
from ._polling import _poll_result
from .client_base import _ClientBase
from .errors import CrawlutronAcceptedError, CrawlutronTransportError
from .models import (
    AdmitRequest,
    AdmitResponse,
    AgentHintsResponse,
    CapabilitiesResponse,
    CrawlAccepted,
    CrawlRequest,
    CrawlResponse,
    ExplainResponse,
    ExplainRunResponse,
    HealthResponse,
    JobControlRequest,
    JobCreateRequest,
    JobCreateResponse,
    JobListResponse,
    JobStatusResponse,
    MapRequest,
    PolicySuggestionsResponse,
    ReadinessResponse,
    RenderRequest,
    SearchRequest,
    SearchResponse,
    SiteMapResponse,
    WatchCreateRequest,
    WatchListResponse,
    WatchState,
)


class CrawlutronClient(_ClientBase):
    _client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> CrawlutronClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def _get_client(self) -> httpx.AsyncClient:
        client = self._client
        if client is None or not isinstance(client, httpx.AsyncClient):
            transport = self._transport
            if transport is not None and not isinstance(transport, httpx.AsyncBaseTransport):
                raise CrawlutronTransportError(
                    "sync-only transport cannot drive an async client",
                    status_code=None,
                )
            self._client = httpx.AsyncClient(**self._client_kwargs(), transport=transport)
            client = self._client
        if not isinstance(client, httpx.AsyncClient):
            raise CrawlutronTransportError("unexpected http client type", status_code=None)
        return client

    async def aclose(self) -> None:
        client = self._client
        if client is None:
            return
        if not isinstance(client, httpx.AsyncClient):
            raise CrawlutronTransportError("unexpected http client type", status_code=None)
        await client.aclose()
        self._client = None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, object] | None = None,
    ) -> httpx.Response:
        client = await self._get_client()

        async def send(_remaining: float | None = None) -> httpx.Response:
            try:
                return await client.request(method, path, json=json)
            except httpx.HTTPError as error:
                raise self._transport_error(error) from error

        return await self._retry_async(send, method)

    async def _request_within(self, path: str, remaining: float) -> httpx.Response:
        """One GET bounded by the budget time still unspent."""
        client = await self._get_client()
        budget = Budget(remaining, self._timing)

        async def send(timeout: float | None = None) -> httpx.Response:
            try:
                return await client.get(path, timeout=timeout)
            except httpx.HTTPError as error:
                raise self._transport_error(error) from error

        return await self._retry_async(send, "GET", budget)

    async def crawl(self, payload: CrawlRequest) -> CrawlResponse:
        """Synchronous crawl door: returns the unified crawl response."""
        response = await self._request("POST", "/v1/crawl", json=payload_dict(payload))
        return self._finish(response, CrawlResponse, accepted_if_pending=True)

    async def crawl_async(self, payload: CrawlRequest) -> CrawlAccepted:
        """Async crawl door: returns the accepted handle (request_id, status_url)."""
        request = payload.model_copy(update={"async_mode": True})
        response = await self._request("POST", "/v1/crawl", json=payload_dict(request))
        return self._finish(response, CrawlAccepted)

    async def get_crawl_result(self, request_id: str) -> CrawlResponse:
        """Retrieve a completed crawl; raises if still accepted (202) or gone (404)."""
        return await self._result_within(request_id, None)

    async def _result_within(self, request_id: str, remaining: float | None) -> CrawlResponse:
        """Fetch one crawl result, bounded by the budget when one is bound."""
        path = f"/v1/crawl/{quote(request_id, safe='')}"
        response = (
            await self._request("GET", path)
            if remaining is None
            else await self._request_within(path, remaining)
        )
        return self._finish(response, CrawlResponse, accepted_if_pending=True)

    async def wait_for(
        self, request_id: str, *, poll_interval: float = 1.0, max_wait: float | None = 60.0
    ) -> CrawlResponse:
        """Poll ``get_crawl_result`` until the crawl reaches a terminal state."""
        return await _poll_result(
            request_id,
            lambda remaining: self._result_within(request_id, remaining),
            self._budget(max_wait),
            poll_interval,
            lambda rid: self._make_timeout(rid, max_wait),
            self._timing.async_sleep,
        )

    async def crawl_and_wait(self, payload: CrawlRequest) -> CrawlResponse:
        """Crawl asynchronously and wait for the unified response."""
        accepted = await self.crawl_async(payload)
        return await self.wait_for(accepted.request_id)

    async def admit(self, payload: AdmitRequest) -> AdmitResponse:
        """Pre-flight admission verdict for one URL."""
        response = await self._request("POST", "/v1/admit", json=payload_dict(payload))
        return self._finish(response, AdmitResponse)

    async def explain(
        self,
        url: str,
        check_robots: bool = False,
        *,
        scope: str | None = None,
        max_pages: int = 0,
        occupied_pages: int = 0,
    ) -> ExplainResponse:
        """Prospective explain for one URL (GET /v1/explain)."""
        query = explain_query(url, check_robots, scope, max_pages, occupied_pages)
        response = await self._request("GET", f"/v1/explain{query}")
        return self._finish(response, ExplainResponse)

    async def explain_run(
        self, request_id: str, *, limit: int | None = None, offset: int = 0
    ) -> ExplainRunResponse:
        """Retrospective explain for a stored crawl; 202 raises accepted, 404 not-found."""
        path = explain_run_path(request_id, limit, offset)
        response = await self._request("GET", path)
        return self._finish(response, ExplainRunResponse, accepted_if_pending=True)

    async def map_snapshot(self, payload: MapRequest) -> SiteMapResponse:
        """Discover the URL frontier for a root URL (POST /v1/map)."""
        response = await self._request("POST", "/v1/map", json=payload_dict(payload))
        return self._finish(response, SiteMapResponse)

    async def render(self, payload: RenderRequest) -> CrawlResponse:
        """Browser-render one or more pages (POST /v1/render)."""
        response = await self._request("POST", "/v1/render", json=payload_dict(payload))
        return self._finish(response, CrawlResponse)

    async def policy_suggestions(self) -> PolicySuggestionsResponse:
        """Propose candidate host policy rules (GET /v1/policy-suggestions)."""
        response = await self._request("GET", "/v1/policy-suggestions")
        return self._finish(response, PolicySuggestionsResponse)

    async def create_job(self, payload: JobCreateRequest) -> JobCreateResponse:
        """Create and start a resumable whole-site crawl job."""
        response = await self._request("POST", "/v1/jobs", json=payload_dict(payload))
        return self._finish(response, JobCreateResponse)

    async def list_jobs(self, limit: int | None = None, offset: int = 0) -> JobListResponse:
        """List the caller's crawl jobs; ``limit``/``offset`` page the result."""
        response = await self._request("GET", f"/v1/jobs{job_list_query(limit, offset)}")
        return self._finish(response, JobListResponse)

    async def get_job(self, job_id: str) -> JobStatusResponse:
        """Get one crawl job's state and results."""
        response = await self._request("GET", f"/v1/jobs/{quote(job_id, safe='')}")
        return self._finish(response, JobStatusResponse)

    async def control_job(
        self, job_id: str, action: Literal["pause", "resume", "cancel"]
    ) -> JobStatusResponse:
        """Pause/resume/cancel a crawl job."""
        payload = JobControlRequest(action=action)
        response = await self._request(
            "POST", f"/v1/jobs/{quote(job_id, safe='')}/control", json=payload_dict(payload)
        )
        return self._finish(response, JobStatusResponse)

    async def delete_job(self, job_id: str) -> None:
        """Cancel (if running) and delete a crawl job."""
        response = await self._request("DELETE", f"/v1/jobs/{quote(job_id, safe='')}")
        self._check(response)

    async def search(self, payload: SearchRequest) -> SearchResponse:
        """Run a web search against the configured provider."""
        response = await self._request("POST", "/v1/search", json=payload_dict(payload))
        return self._finish(response, SearchResponse)

    async def create_watch(self, payload: WatchCreateRequest) -> WatchState:
        """Register a URL revalidation watch."""
        response = await self._request("POST", "/v1/watches", json=payload_dict(payload))
        return self._finish(response, WatchState)

    async def list_watches(self) -> WatchListResponse:
        """List the caller's registered watches."""
        response = await self._request("GET", "/v1/watches")
        return self._finish(response, WatchListResponse)

    async def get_watch(self, watch_id: str) -> WatchState:
        """Get one watch's revalidation state."""
        response = await self._request("GET", f"/v1/watches/{quote(watch_id, safe='')}")
        return self._finish(response, WatchState)

    async def delete_watch(self, watch_id: str) -> None:
        """Stop checking a watch's URL."""
        response = await self._request("DELETE", f"/v1/watches/{quote(watch_id, safe='')}")
        self._check(response)

    async def capabilities(self) -> CapabilitiesResponse:
        """Service capabilities discovery (GET /v1/capabilities)."""
        response = await self._request("GET", "/v1/capabilities")
        return self._finish(response, CapabilitiesResponse)

    async def agent_hints(self) -> AgentHintsResponse:
        """Agent guidance (GET /v1/agent-hints)."""
        response = await self._request("GET", "/v1/agent-hints")
        return self._finish(response, AgentHintsResponse)

    async def health(self) -> HealthResponse:
        """Lightweight liveness (GET /health)."""
        response = await self._request("GET", "/health")
        return self._finish(response, HealthResponse)

    async def ready(self) -> ReadinessResponse:
        """Crawl capacity/readiness (GET /ready)."""
        response = await self._request("GET", "/ready")
        return self._finish(response, ReadinessResponse)

    def sync(self) -> CrawlutronClientSync:
        """A sync client sharing this client's configuration."""
        return CrawlutronClientSync(
            base_url=self._endpoint.base_url,
            api_key=self._endpoint.api_key,
            timeout=self._endpoint.timeout,
            transport=self._transport,
        )


class CrawlutronClientSync(_ClientBase):
    _client: httpx.Client | None = None

    def __enter__(self) -> CrawlutronClientSync:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _get_client(self) -> httpx.Client:
        client = self._client
        if not isinstance(client, httpx.Client):
            transport = self._transport
            if transport is not None and not isinstance(transport, httpx.BaseTransport):
                raise CrawlutronTransportError(
                    "async-only transport cannot drive a sync client; pass an httpx.BaseTransport",
                    status_code=None,
                )
            self._client = httpx.Client(**self._client_kwargs(), transport=transport)
            client = self._client
        return client

    def close(self) -> None:
        if self._client is None:
            return
        client = self._client
        if not isinstance(client, httpx.Client):
            raise CrawlutronTransportError("unexpected http client type", status_code=None)
        client.close()
        self._client = None

    def _request(self, method: str, path: str, *, json: dict[str, object] | None = None) -> httpx.Response:
        client = self._get_client()

        def send() -> httpx.Response:
            try:
                return client.request(method, path, json=json, timeout=self._endpoint.timeout)
            except httpx.HTTPError as error:
                self._transport_failure(error)

        def send_within(_remaining: float | None) -> httpx.Response:
            return send()

        return self._retry(send_within, self._timing.sleep, method)

    def _request_within(self, path: str, remaining: float) -> httpx.Response:
        """One GET bounded by the budget time still unspent."""
        client = self._get_client()
        budget = Budget(remaining, self._timing)

        def send(timeout: float | None) -> httpx.Response:
            try:
                return client.get(path, timeout=timeout)
            except httpx.HTTPError as error:
                self._transport_failure(error)

        return self._retry(send, self._timing.sleep, "GET", budget)

    def crawl(self, payload: CrawlRequest) -> CrawlResponse:
        response = self._request("POST", "/v1/crawl", json=payload_dict(payload))
        return self._finish(response, CrawlResponse, accepted_if_pending=True)

    def crawl_async(self, payload: CrawlRequest) -> CrawlAccepted:
        request = payload.model_copy(update={"async_mode": True})
        response = self._request("POST", "/v1/crawl", json=payload_dict(request))
        return self._finish(response, CrawlAccepted)

    def get_crawl_result(self, request_id: str) -> CrawlResponse:
        """Retrieve a completed crawl; raises if still accepted (202) or gone (404)."""
        return self._result_within(request_id, None)

    def _result_within(self, request_id: str, remaining: float | None) -> CrawlResponse:
        """Fetch one crawl result, bounded by the budget when one is bound."""
        path = f"/v1/crawl/{quote(request_id, safe='')}"
        response = self._request("GET", path) if remaining is None else self._request_within(path, remaining)
        return self._finish(response, CrawlResponse, accepted_if_pending=True)

    def wait_for(
        self, request_id: str, *, max_wait: float | None = 60.0, poll_interval: float = 1.0
    ) -> CrawlResponse:
        """Poll ``get_crawl_result`` until the crawl reaches a terminal state."""
        budget = self._budget(max_wait)
        while True:
            if budget.exhausted():
                raise self._make_timeout(request_id, max_wait)
            remaining = budget.remaining()
            try:
                return self._result_within(request_id, remaining)
            except CrawlutronAcceptedError:
                pass
            except CrawlutronTransportError:
                if not budget.exhausted():
                    raise
                raise self._make_timeout(request_id, max_wait) from None
            self._timing.sleep(budget.cap(poll_interval))

    def admit(self, payload: AdmitRequest) -> AdmitResponse:
        response = self._request("POST", "/v1/admit", json=payload_dict(payload))
        return self._finish(response, AdmitResponse)

    def explain(
        self,
        url: str,
        check_robots: bool = False,
        *,
        scope: str | None = None,
        occupied_pages: int = 0,
        max_pages: int = 0,
    ) -> ExplainResponse:
        query = explain_query(url, check_robots, scope, max_pages, occupied_pages)
        response = self._request("GET", f"/v1/explain{query}")
        return self._finish(response, ExplainResponse)

    def explain_run(
        self, request_id: str, *, offset: int = 0, limit: int | None = None
    ) -> ExplainRunResponse:
        """Retrospective explain for a stored crawl; raises CrawlutronAcceptedError on
        202 pending and CrawlutronNotFoundError on 404.
        """
        path = explain_run_path(request_id, limit, offset)
        response = self._request("GET", path)
        return self._finish(response, ExplainRunResponse, accepted_if_pending=True)

    def map_snapshot(self, payload: MapRequest) -> SiteMapResponse:
        response = self._request("POST", "/v1/map", json=payload_dict(payload))
        return self._finish(response, SiteMapResponse)

    def render(self, payload: RenderRequest) -> CrawlResponse:
        response = self._request("POST", "/v1/render", json=payload_dict(payload))
        return self._finish(response, CrawlResponse)

    def policy_suggestions(self) -> PolicySuggestionsResponse:
        response = self._request("GET", "/v1/policy-suggestions")
        return self._finish(response, PolicySuggestionsResponse)

    def create_job(self, payload: JobCreateRequest) -> JobCreateResponse:
        response = self._request("POST", "/v1/jobs", json=payload_dict(payload))
        return self._finish(response, JobCreateResponse)

    def list_jobs(self, limit: int | None = None, offset: int = 0) -> JobListResponse:
        response = self._request("GET", f"/v1/jobs{job_list_query(limit, offset)}")
        return self._finish(response, JobListResponse)

    def get_job(self, job_id: str) -> JobStatusResponse:
        response = self._request("GET", f"/v1/jobs/{quote(job_id, safe='')}")
        return self._finish(response, JobStatusResponse)

    def control_job(self, job_id: str, action: Literal["pause", "resume", "cancel"]) -> JobStatusResponse:
        payload = JobControlRequest(action=action)
        response = self._request(
            "POST", f"/v1/jobs/{quote(job_id, safe='')}/control", json=payload_dict(payload)
        )
        return self._finish(response, JobStatusResponse)

    def delete_job(self, job_id: str) -> None:
        response = self._request("DELETE", f"/v1/jobs/{quote(job_id, safe='')}")
        self._check(response)

    def search(self, payload: SearchRequest) -> SearchResponse:
        response = self._request("POST", "/v1/search", json=payload_dict(payload))
        return self._finish(response, SearchResponse)

    def create_watch(self, payload: WatchCreateRequest) -> WatchState:
        response = self._request("POST", "/v1/watches", json=payload_dict(payload))
        return self._finish(response, WatchState)

    def list_watches(self) -> WatchListResponse:
        response = self._request("GET", "/v1/watches")
        return self._finish(response, WatchListResponse)

    def get_watch(self, watch_id: str) -> WatchState:
        response = self._request("GET", f"/v1/watches/{quote(watch_id, safe='')}")
        return self._finish(response, WatchState)

    def delete_watch(self, watch_id: str) -> None:
        response = self._request("DELETE", f"/v1/watches/{quote(watch_id, safe='')}")
        self._check(response)

    def agent_hints(self) -> AgentHintsResponse:
        response = self._request("GET", "/v1/agent-hints")
        return self._finish(response, AgentHintsResponse)

    def capabilities(self) -> CapabilitiesResponse:
        response = self._request("GET", "/v1/capabilities")
        return self._finish(response, CapabilitiesResponse)

    def health(self) -> HealthResponse:
        response = self._request("GET", "/health")
        return self._finish(response, HealthResponse)

    def ready(self) -> ReadinessResponse:
        response = self._request("GET", "/ready")
        return self._finish(response, ReadinessResponse)


__all__ = [
    "CrawlutronClient",
    "CrawlutronClientSync",
]
