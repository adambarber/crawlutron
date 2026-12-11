"""The webhook delivery path's HTTP answer, staged as a real httpx exchange: two
files each stood a fake second-httpx in front of ``deliver_pinned_webhook``, so
this patches the ``AsyncClient`` constructor to build a real client over ``httpx.MockTransport``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx

from tests._fetcher_factories import MockResponse, _PinnedClient
from tests._host_assert import host_of

__all__ = ["record_webhook_delivery", "recorded_webhook_posts"]


def record_webhook_delivery(
    monkeypatch,
    *,
    body: bytes = b"",
    status_code: int = 200,
    headers: dict[str, str] | None = None,
    on_record: Callable[[httpx.Request], None] | None = None,
) -> list[httpx.Request]:
    """Answer every webhook POST with ``body``; return the requests delivery built, for
    asserting the request side (pinned IP, Host header, no https-to-IP rewrite); the
    response body is attacker-controlled, so a cap test passes one over the cap.
    """
    real_client = httpx.AsyncClient
    requests: list[httpx.Request] = []

    def _answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if on_record is not None:
            on_record(request)
        return MockResponse(status_code, headers=headers, content=body)

    transport = httpx.MockTransport(_answer)

    def _scripted_client(*args, **kwargs):
        kwargs.setdefault("transport", transport)
        return _PinnedClient(real_client(*args, **kwargs))

    monkeypatch.setattr("crawlutron.service.webhooks.get_async_http_client", _scripted_client)
    return requests


def recorded_webhook_posts(monkeypatch):
    """Record only the webhook POSTs: the same transport double, filtered live so
    a crawl's own fetches (served by the real helper server) never enter the poll.

    ``delivered`` fires on the first matching POST instead of a list poll.
    """
    delivered = asyncio.Event()
    loop = asyncio.get_running_loop()

    def is_post(request: httpx.Request) -> bool:
        return host_of(request.url) == "webhook.example.com" and request.method == "POST"

    def note(request: httpx.Request) -> None:
        if is_post(request):
            loop.call_soon_threadsafe(delivered.set)

    recorded = record_webhook_delivery(monkeypatch, on_record=note)

    class _WebhookPosts:
        """A live, filter-shaped view: reads narrow ``recorded`` to the webhook POSTs."""

        def __init__(self) -> None:
            self.delivered = delivered

        @staticmethod
        def _posts():
            return [r for r in recorded if is_post(r)]

        def __iter__(self):
            return iter(self._posts())

        def __len__(self) -> int:
            return len(self._posts())

        def __getitem__(self, index: int):
            return self._posts()[index]

    return _WebhookPosts()


def assert_delivered_once(delivered) -> None:
    """Exactly one webhook was delivered, and it is the one under test; a zero- or
    two-delivery outcome used to raise ``IndexError`` or assert against the wrong
    one, so this names the delivery the following lines are about.
    """
    assert len(delivered) == 1, delivered
