"""The one wire-client construction door: base URL, auth map, and the endpoint.

The SDK's clients and the relay apps all dial the same service the same way, so the
normalisation and the auth header live here instead of in each caller.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx

#: The default address a client dials when the caller names none.
DEFAULT_BASE_URL = "http://127.0.0.1:8765"

#: The dial ceiling; a deep crawl legitimately takes minutes, so this is not a knob.
DEFAULT_TIMEOUT_SECONDS = 300.0

#: The service's one auth header; an unkeyed service admits anonymous callers.
API_KEY_HEADER = "X-API-Key"


def normalized_base_url(base_url: str) -> str:
    """A base URL without its trailing slashes, so ``/v1/crawl`` never doubles one."""
    return base_url.rstrip("/")


def api_key_headers(api_key: str | None) -> dict[str, str]:
    """The wire client's auth default; ``None`` is anonymous and sends no header."""
    return {} if api_key is None else {API_KEY_HEADER: api_key}


def sync_client(
    base_url: str = DEFAULT_BASE_URL,
    api_key: str | None = None,
    timeout: float | None = DEFAULT_TIMEOUT_SECONDS,
    transport: httpx.BaseTransport | None = None,
) -> httpx.Client:
    """The blocking twin of :meth:`Endpoint.async_client`: same URL and auth doors."""
    return httpx.Client(
        base_url=normalized_base_url(base_url),
        timeout=timeout,
        headers=api_key_headers(api_key),
        transport=transport,
    )


@dataclass(frozen=True)
class Endpoint:
    """One service endpoint: its address, its key, the ceiling, and the transport.

    Construction normalises the address, so nothing downstream has to re-derive it.
    """

    base_url: str = DEFAULT_BASE_URL
    api_key: str | None = None
    timeout: float | None = DEFAULT_TIMEOUT_SECONDS
    transport: httpx.AsyncBaseTransport | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "base_url", normalized_base_url(self.base_url))

    def headers(self) -> dict[str, str]:
        """The auth header this endpoint dials with."""
        return api_key_headers(self.api_key)

    def async_client(self) -> httpx.AsyncClient:
        """The async client for this endpoint, built from the stored knobs."""
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout,
            headers=self.headers(),
            transport=self.transport,
        )
