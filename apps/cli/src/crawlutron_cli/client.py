"""HTTP client for the crawl service: a thin transport facade.

No SSRF, policy, or URL validation happens here; the service decides what is
crawlable. Every dialed route is derived from the service's discovery record.
"""

from __future__ import annotations

from urllib.parse import quote

import httpx

from crawlutron_cli.body import BodyTooLarge, ServiceBody, read_body
from crawlutron_cli.contract import ContractMismatch, ServiceContract, prove_contract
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
            except httpx.InvalidURL as exc:
                raise ContractMismatch(f"service advertised an undialable URL: {exc}") from exc
        return self._contract

    def _get(self, path: str) -> ServiceBody:
        """GET a derived path with its body buffered under the cap."""
        return self._send("GET", path)

    def _send(self, method: str, path: str, payload: dict[str, object] | None = None) -> ServiceBody:
        """One request whose body is streamed, capped, and remapped to typed errors."""
        url = f"{self._base_url}{path}"
        try:
            with self._client.stream(method, url, json=payload) as response:
                status = response.status_code
                content = read_body(response, label=f"{method} {path}")
        except httpx.TransportError as exc:
            raise TransportError(f"cannot reach crawl service at {self._base_url}: {exc}") from exc
        except httpx.InvalidURL as exc:
            raise ContractMismatch(f"service route is not dialable: {exc}") from exc
        except BodyTooLarge as exc:
            raise ContractMismatch(str(exc)) from exc
        return ServiceBody(status_code=status, body=content)

    def crawl(self, payload: dict[str, object]) -> ServiceBody:
        """POST one crawl request to the service door its contract advertises."""
        return self._send("POST", self.prove_contract().crawl_path, payload)

    def admit(self, payload: dict[str, object]) -> ServiceBody:
        """POST one admit request to the service door its contract advertises."""
        return self._send("POST", self.prove_contract().admit_path, payload)

    def result(self, request_id: str) -> ServiceBody:
        """Poll the stored result for ``request_id`` at the advertised door."""
        template = self.prove_contract().result_template
        return self._get(template.format(request_id=quote(request_id, safe="")))

    def trace(self, request_id: str) -> ServiceBody:
        """Fetch the strategy trace for ``request_id`` at the advertised door."""
        template = self.prove_contract().trace_template
        return self._get(template.format(request_id=quote(request_id, safe="")))
