"""Shared arrangement for the loopback egress-proxy tests: origins, dials, tunnels.

Every helper is arrangement only: a test keeps its own assertions, and two tests
are never merged because their setup matched.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager
from types import ModuleType

from crawlutron.models.http_fetch_result import HttpFetchResult
from crawlutron.runtime import process_state
from crawlutron.transport import egress_proxy as egress_mod
from crawlutron.transport import egress_proxy_runtime, pinned_dns, pooled_clients
from crawlutron.transport.egress_proxy import ProxyServer, serve_proxy
from crawlutron.transport.fetchers import default_http_fetcher
from crawlutron.vocabulary.limits import DEFAULT_MAX_CONTENT_LENGTH_BYTES
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

PUBLIC_IP = "93.184.216.34"
CONNECT_LINE = b"CONNECT example.com:443 HTTP/1.1\r\n\r\n"
LOGICAL = "logical.example"

Dial = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]
_Handle = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


@asynccontextmanager
async def stream_origin(
    handle: _Handle, *, abort: Collection[asyncio.StreamWriter] = ()
) -> AsyncGenerator[int]:
    """A loopback TCP origin running ``handle``; exit closes it and aborts ``abort``."""
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        for writer in abort:
            if writer.transport is not None:
                writer.transport.abort()
        await asyncio.wait_for(server.wait_closed(), 5.0)


@asynccontextmanager
async def origin_server(capture: list[bytes], *, response: bytes) -> AsyncGenerator[int]:
    """One loopback HTTP origin that records the request and answers ``response``."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        capture.append(await reader.read(65536))
        writer.write(response)
        await writer.drain()
        writer.close()

    async with stream_origin(handle) as port:
        yield port


def dial_to(
    port: int,
    seen: list[tuple[str, int]] | None = None,
    writers: list[asyncio.StreamWriter] | None = None,
) -> Dial:
    """The proxy's dial redirected to the loopback origin, recording what the test watches.

    The attempt is recorded BEFORE connecting: a refused dial must still be observable, or a
    row asserting ``seen == []`` could never fail.
    """

    async def dial(host: str, target_port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if seen is not None:
            seen.append((host, target_port))
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        if writers is not None:
            writers.append(writer)
        return reader, writer

    return dial


def refusing_dial(message: str) -> Dial:
    """A dial that fails the test if it is ever reached."""

    async def dial(_host: str, _port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        raise AssertionError(message)

    return dial


def pin_public_resolution(monkeypatch, ip: str = PUBLIC_IP) -> None:
    """Pin both resolver doors to one address so no test reaches real DNS."""
    monkeypatch.setattr(pinned_dns, "resolve_and_pin_host", lambda url: (url.host, ip))
    monkeypatch.setattr(egress_mod, "resolve_and_pin_host", lambda url: (url.host, ip))


async def reset_pools() -> None:
    """Drop process state and drain any pending pooled-client closes."""
    process_state.reset_all_process_state()
    await pooled_clients.drain_pending_client_closes()


async def fetch_through_proxy(
    monkeypatch,
    *,
    pooled_module: ModuleType,
    response: bytes,
    impersonate: bool = False,
    max_content_length: int = DEFAULT_MAX_CONTENT_LENGTH_BYTES,
) -> tuple[HttpFetchResult, list[tuple[str, int]], list[bytes]]:
    """Fetch one logical URL through a real loopback proxy over a loopback origin."""
    seen: list[tuple[str, int]] = []
    origin_capture: list[bytes] = []
    pin_public_resolution(monkeypatch)
    process_state.reset_all_process_state()
    async with origin_server(origin_capture, response=response) as origin_port:
        proxy = await serve_proxy(policy=UNRESTRICTED_HOST_POLICY, dial=dial_to(origin_port, seen))
        try:
            monkeypatch.setattr(
                pooled_module,
                "egress_proxy_url",
                lambda policy, settings=None: f"http://127.0.0.1:{proxy.port}",
            )
            result = await default_http_fetcher(
                canonical(f"http://{LOGICAL}/page"),
                {},
                10,
                max_content_length,
                impersonate=impersonate,
            )
        finally:
            await proxy.aclose()
            await reset_pools()
    return result, seen, origin_capture


def capture_runtime_serves(monkeypatch, *, dial: Dial | None = None) -> list[ProxyServer]:
    """Wrap the runtime's ``serve_proxy`` so the servers it starts are readable afterwards."""
    captured: list[ProxyServer] = []
    real_serve = egress_proxy_runtime.serve_proxy

    async def capture(**kwargs) -> ProxyServer:
        if dial is not None:
            kwargs.setdefault("dial", dial)
        server = await real_serve(**kwargs)
        captured.append(server)
        return server

    monkeypatch.setattr(egress_proxy_runtime, "serve_proxy", capture)
    return captured


@asynccontextmanager
async def proxy_refusing_dials(monkeypatch, pooled_module: ModuleType) -> AsyncGenerator[None]:
    """A loopback proxy whose dials fail, installed as ``pooled_module``'s egress proxy."""

    async def refuse_dial(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        raise OSError(f"unreachable {host}:{port}")

    pin_public_resolution(monkeypatch)
    process_state.reset_all_process_state()
    proxy = await serve_proxy(policy=UNRESTRICTED_HOST_POLICY, dial=refuse_dial)
    try:
        monkeypatch.setattr(
            pooled_module,
            "egress_proxy_url",
            lambda policy, settings=None: f"http://127.0.0.1:{proxy.port}",
        )
        yield
    finally:
        await proxy.aclose()
        await reset_pools()


@asynccontextmanager
async def running_proxy(dial: Dial, *, register: bool = True) -> AsyncGenerator[ProxyServer]:
    """A running loopback proxy whose close is the caller's only ownership door."""
    server = await serve_proxy(policy=UNRESTRICTED_HOST_POLICY, dial=dial, register=register)
    try:
        yield server
    finally:
        await server.aclose()


@asynccontextmanager
async def tunnel_through_proxy(
    origin_port: int, writers: list[asyncio.StreamWriter] | None = None
) -> AsyncGenerator[tuple[ProxyServer, asyncio.StreamReader, asyncio.StreamWriter]]:
    """A loopback proxy over the origin with one accepted CONNECT tunnel open."""
    async with running_proxy(dial_to(origin_port, writers=writers), register=False) as server:
        async with established_tunnel(server.port) as (reader, writer):
            yield server, reader, writer


@asynccontextmanager
async def established_tunnel(
    port: int,
) -> AsyncGenerator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    """A CONNECT tunnel the proxy accepted; the caller drives the open halves."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(CONNECT_LINE)
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
        assert head.startswith(b"HTTP/1.1 200"), head
        yield reader, writer
    finally:
        writer.close()


async def proxy_exchange(port: int, first: bytes, then: bytes | None = None) -> bytes:
    """Open one proxy connection, send ``first``, optionally ``then``, read the answer."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(first)
        await writer.drain()
        if then is not None:
            await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
            writer.write(then)
            await writer.drain()
        return await asyncio.wait_for(reader.read(), 5.0)
    finally:
        writer.close()


def assert_proxied_fetch(
    result: HttpFetchResult,
    seen: list[tuple[str, int]],
    origin_capture: list[bytes],
    *,
    body: bytes,
) -> None:
    """Every proxied fetch carries the logical identity and never exposes the IP."""
    assert result.status_code == 200
    assert result.body == body
    assert seen == [(PUBLIC_IP, 80)]
    assert b"Host: " + LOGICAL.encode() in origin_capture[0]
    assert PUBLIC_IP.encode() not in origin_capture[0]


def assert_loopback_proxy_url(observed: dict[str, object]) -> str:
    """The observed client construction names the loopback egress proxy."""
    proxy_url = observed["proxy"]
    assert isinstance(proxy_url, str) and proxy_url.startswith("http://127.0.0.1:")
    return proxy_url
