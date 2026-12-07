"""HTTP client for the crawl service: a thin transport facade.

No SSRF, policy, or URL validation happens here; the service decides what is
crawlable. Every dialed route is derived from the service's discovery record.
"""

from __future__ import annotations

import httpx

from crawlutron_cli.contract import ServiceContract, prove_contract
from crawlutron_sdk import wire
from crawlutron_sdk.errors import CrawlutronTransportError

__all__ = ["CrawlClient", "CrawlClientError", "TransportError"]


class CrawlClientError(Exception):
    """Raised when the CLI cannot complete a request to the service."""


class TransportError(CrawlClientError, CrawlutronTransportError):
    """Network-level failure: refused connection, DNS, or timeout."""


class CrawlClient:
    def __init__(
        self,
        base_url: str,
        api_key: str | None,
        timeout: float,
        client: httpx.Client | None = None,
        contract: ServiceContract | None = None,
    ) -> None:
        self._base_url = wire.normalized_base_url(base_url)
        self._contract = contract
        if client is not None:
            self._client = client
            client.headers.update(wire.api_key_headers(api_key or None))
        else:
            self._client = wire.sync_client(self._base_url, api_key or None, timeout)

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()

    def __enter__(self) -> CrawlClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def prove_contract(self) -> ServiceContract:
        """The service contract, fetched from discovery once and then cached."""
        if self._contract is None:
            try:
                self._contract = prove_contract(self._client, self._base_url)
            except httpx.TransportError as exc:
                raise TransportError(f"cannot reach crawl service at {self._base_url}: {exc}") from exc
        return self._contract

    def _get(self, path: str) -> httpx.Response:
        """GET a derived path, mapping a network failure to ``TransportError``."""
        try:
            return self._client.get(f"{self._base_url}{path}")
        except httpx.TransportError as exc:
            raise TransportError(f"cannot reach crawl service at {self._base_url}: {exc}") from exc

    def crawl(self, payload: dict[str, object]) -> httpx.Response:
        """POST one crawl request to the service door its contract advertises."""
        path = self.prove_contract().crawl_path
        try:
            return self._client.post(f"{self._base_url}{path}", json=payload)
        except httpx.TransportError as exc:
            raise TransportError(f"cannot reach crawl service at {self._base_url}: {exc}") from exc

    def result(self, request_id: str) -> httpx.Response:
        """Poll the stored result for ``request_id`` at the advertised door."""
        template = self.prove_contract().result_template
        return self._get(template.format(request_id=request_id))

    def trace(self, request_id: str) -> httpx.Response:
        """Fetch the strategy trace for ``request_id`` at the advertised door."""
        template = self.prove_contract().trace_template
        return self._get(template.format(request_id=request_id))

    def health(self) -> httpx.Response:
        """GET the liveness door the service advertises."""
        return self._get(self.prove_contract().health_path)
