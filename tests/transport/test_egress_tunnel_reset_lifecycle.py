"""A reset must own every CONNECT tunnel it created (#1485)."""

from __future__ import annotations

import asyncio
import logging
import socket
import struct
import threading
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest

from crawlutron.runtime import process_state
from crawlutron.transport import egress_proxy as egress_mod
from crawlutron.transport import egress_proxy_runtime
from crawlutron.transport.egress_proxy import serve_proxy
from tests._assertions import resolves_in_sequence
from tests._egress_harness import (
    PUBLIC_IP,
    capture_runtime_serves,
    dial_to,
    established_tunnel,
    refusing_dial,
    stream_origin,
    tunnel_through_proxy,
)
from tests._policy_factories import UNRESTRICTED_HOST_POLICY
from tests._timing_harnesses import await_until

_PHASES = ("connect", "mid_body", "half_close")


@asynccontextmanager
async def _stalled_origin(seen: list[asyncio.StreamWriter]) -> AsyncGenerator[int]:
    """An origin whose upstream socket stays open until the proxy closes it."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        seen.append(writer)
        await reader.read()
        writer.close()

    async with stream_origin(handle) as port:
        yield port


@asynccontextmanager
async def _silent_origin(seen: list[asyncio.StreamWriter], idle: list[bool]) -> AsyncGenerator[int]:
    """An origin that reads the request to EOF, then neither answers nor closes."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        seen.append(writer)
        try:
            await reader.read()
            idle.append(True)
            await asyncio.Event().wait()
        except (TimeoutError, OSError):
            return

    async with stream_origin(handle, abort=seen) as port:
        yield port


@asynccontextmanager
async def _nonstop_origin(accepted: list[asyncio.StreamWriter]) -> AsyncGenerator[int]:
    """An origin that never stops pushing, so a client that stops reading blocks the relay."""

    async def handle(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        accepted.append(writer)
        try:
            while True:
                writer.write(b"y" * 65_536)
                await writer.drain()
        except (TimeoutError, OSError):
            return

    async with stream_origin(handle, abort=accepted) as port:
        yield port


_CAPTURED_LOGGERS = ("crawlutron.transport.egress_proxy", "asyncio")


@asynccontextmanager
async def _proxy_logs() -> AsyncGenerator[list[logging.LogRecord]]:
    """The proxy's and asyncio's own records; a sibling test may stop propagation."""
    loggers = [logging.getLogger(name) for name in _CAPTURED_LOGGERS]
    records: list[logging.LogRecord] = []

    class _Sink(logging.Handler):
        """Collect what the proxy logs, whatever the root handlers are."""

        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    sink = _Sink(logging.DEBUG)
    previous = [(logger, logger.level) for logger in loggers]
    for logger in loggers:
        logger.addHandler(sink)
        logger.setLevel(logging.DEBUG)
    try:
        yield records
    finally:
        for logger, level in previous:
            logger.removeHandler(sink)
            logger.setLevel(level)


def _logged(records: list[logging.LogRecord], text: str) -> bool:
    """Whether any captured record's message carries ``text``."""
    return any(text in record.getMessage() for record in records)


async def _client_tail(reader: asyncio.StreamReader) -> bytes:
    """What a client can still read once the proxy is done; a reset is an empty tail."""
    try:
        return await asyncio.wait_for(reader.read(), 5.0)
    except OSError:
        return b""


@pytest.mark.parametrize("phase", _PHASES)
async def test_aclose_reaps_a_live_connect_tunnel(monkeypatch: pytest.MonkeyPatch, phase: str) -> None:
    """Kills mutant: no handler tracking (aclose waits forever on the relay)."""
    resolves_in_sequence(monkeypatch, PUBLIC_IP)
    upstream: list[asyncio.StreamWriter] = []
    proxied: list[asyncio.StreamWriter] = []
    async with _stalled_origin(upstream) as origin_port:
        async with tunnel_through_proxy(origin_port, proxied) as (server, _reader, writer):
            # The 200 is written by the PROXY once its dial returns; the accept is a
            # separate origin task, so the socket exists only once that task is scheduled.
            await await_until(lambda: bool(upstream), "the origin to accept the tunnel")
            if phase == "mid_body":
                writer.write(b"tls-client-bytes")
                await writer.drain()
            elif phase == "half_close":
                writer.write_eof()
            await asyncio.wait_for(server.aclose(), 3.0)
            assert server.active_handlers == 0, "a relay task survived the close"
            assert 0 < server.tunnel_lifetime_seconds < 60 * 60
            assert proxied[0].is_closing(), "the upstream socket survived the close"
            await asyncio.wait_for(server.aclose(), 3.0)


async def test_aclose_reaps_a_header_stalled_client() -> None:
    """Kills mutant: the client writer is tracked only after the relay starts (#1496)."""
    server = await serve_proxy(
        policy=UNRESTRICTED_HOST_POLICY,
        dial=refusing_dial("a header-stalled client must never dial"),
        register=False,
    )
    _reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    try:
        writer.write(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com\r\n")
        await writer.drain()
        await await_until(lambda: server.active_handlers == 1, "the pre-relay handler to be tracked")
        await asyncio.wait_for(server.aclose(), 3.0)
        assert server.active_handlers == 0, "a pre-relay handler survived the close"
    finally:
        writer.close()
        await asyncio.wait_for(server.aclose(), 3.0)


def _holding_origin() -> tuple[socket.socket, list[socket.socket], threading.Event, threading.Event]:
    """A threaded origin signalling accept and socket release; both are event-driven."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    accepted: list[socket.socket] = []
    reached = threading.Event()
    released = threading.Event()

    def hold() -> None:
        connection, _ = listener.accept()
        accepted.append(connection)
        reached.set()
        try:
            while connection.recv(4096):
                pass
        except OSError:
            pass
        finally:
            connection.close()
            released.set()

    threading.Thread(target=hold, daemon=True).start()
    return listener, accepted, reached, released


def test_runtime_reset_reaps_a_live_tunnel(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills mutant: reset suppresses the close timeout and drops a live tunnel."""
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")
    real_getaddrinfo = socket.getaddrinfo

    def _loopback_aware_resolve(host, port, *args, **kwargs):
        if host == "127.0.0.1":
            return real_getaddrinfo(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, port))]

    monkeypatch.setattr(socket, "getaddrinfo", _loopback_aware_resolve)
    listener, accepted, reached, released = _holding_origin()
    liveness_wait = 10.0
    origin_port = listener.getsockname()[1]
    captured = capture_runtime_serves(monkeypatch, dial=dial_to(origin_port))
    url = egress_proxy_runtime.egress_proxy_url(UNRESTRICTED_HOST_POLICY)
    client = socket.create_connection(("127.0.0.1", int(url.rsplit(":", 1)[1])), timeout=5)
    try:
        client.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
        response = bytearray()
        while b"\r\n\r\n" not in response:
            chunk = client.recv(4096)
            if not chunk:
                break
            response.extend(chunk)
        assert bytes(response).startswith(b"HTTP/1.1 200")
        # The origin sets both signals at the syscall boundary: under xdist load
        # the event fires when the work happens, never on a wall-clock budget.
        assert reached.wait(liveness_wait), "the tunnel never reached the origin"
        assert accepted, "the tunnel never reached the origin"
        assert captured[0].active_handlers == 1
        egress_proxy_runtime.reset_egress_proxy()
        assert captured[0].active_handlers == 0, "a relay task survived the runtime reset"
        assert released.wait(liveness_wait), "the upstream socket survived the runtime reset"
        assert accepted[0].fileno() == -1, "the upstream socket survived the runtime reset"
        egress_proxy_runtime.reset_egress_proxy()
    finally:
        client.close()
        listener.close()
        egress_proxy_runtime.reset_egress_proxy()


_OWNER = "crawlutron.transport.egress_proxy"
_RUNTIME = "crawlutron.transport.egress_proxy_runtime"


async def test_the_guard_reports_a_relay_that_outlived_its_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills mutant: a guard that reads only listeners calls a live relay clean."""
    resolves_in_sequence(monkeypatch, PUBLIC_IP)
    upstream: list[asyncio.StreamWriter] = []
    async with _stalled_origin(upstream) as origin_port:
        server = await serve_proxy(policy=UNRESTRICTED_HOST_POLICY, dial=dial_to(origin_port))
        try:
            async with established_tunnel(server.port):
                await await_until(lambda: server.active_handlers == 1, "the relay to be tracked")
                process_state.reset_all_process_state()
                assert not server.is_live
                assert server.active_handlers == 1, "the reset dropped a relay it did not close"
                assert process_state.owner_has_state(_OWNER), "the guard called a live relay clean"
                await await_until(lambda: server.active_handlers == 0, "the relay to drain after its abort")
                assert not process_state.owner_has_state(_OWNER)
        finally:
            await server.aclose()


async def test_the_guard_sees_the_process_sidecar() -> None:
    """Kills mutant: a probe reading one owner calls a running sidecar clean."""
    assert not process_state.owner_has_state(_RUNTIME)
    egress_proxy_runtime.egress_proxy_url(UNRESTRICTED_HOST_POLICY)
    try:
        assert process_state.owner_has_state(_RUNTIME), "the sidecar the process runs was invisible"
        assert not process_state.owner_has_state(_OWNER), "the proxy owner claimed a foreign-loop listener"
    finally:
        egress_proxy_runtime.reset_egress_proxy()
    assert not process_state.owner_has_state(_RUNTIME), "a dropped sidecar stayed visible to the guard"


async def test_a_tunnel_that_outlives_the_lifetime_ends_quietly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills mutants: an expiry re-raised as an unhandled traceback, and a lifetime
    bound that does not bind (an idle tunnel then never ends)."""
    monkeypatch.setattr(egress_mod, "TUNNEL_LIFETIME", 0.25)
    resolves_in_sequence(monkeypatch, PUBLIC_IP)
    async with _proxy_logs() as records:
        async with _stalled_origin([]) as origin_port:
            async with tunnel_through_proxy(origin_port) as (server, reader, _writer):
                await await_until(lambda: server.active_handlers == 1, "the relay to be tracked")
                await await_until(lambda: server.active_handlers == 0, "the lifetime to release both halves")
                assert await _client_tail(reader) == b"", "the client socket outlived the lifetime"
    assert not _logged(records, "Unhandled exception"), "an expiry must not surface as a handler crash"
    assert not _logged(records, "egress tunnel half ended"), "an expiry is not a tunnel fault"


async def _reset(writer: asyncio.StreamWriter) -> None:
    """Close with SO_LINGER 0 so the peer reads a reset rather than a clean EOF."""
    sock = writer.get_extra_info("socket")
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    writer.transport.abort()


def _short_lifetime(monkeypatch: pytest.MonkeyPatch) -> None:
    """Arm the tunnel lifetime and pin the public resolution both expiry tests share."""
    monkeypatch.setattr(egress_mod, "TUNNEL_LIFETIME", 0.25)
    resolves_in_sequence(monkeypatch, PUBLIC_IP)


# Past the 0.25 s lifetime, far below the 30 s drain the ceiling-less mutant waits out.
_RELEASE_GUARD = 10.0


async def test_a_client_that_never_reads_cannot_pin_the_tunnel_past_its_lifetime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills mutants: the relay ceiling deleted (the client drain pins the tunnel past
    the guard) and the ceiling re-raising (an unhandled handler traceback)."""
    _short_lifetime(monkeypatch)
    accepted: list[asyncio.StreamWriter] = []
    proxied: list[asyncio.StreamWriter] = []
    async with _proxy_logs() as records:
        async with _nonstop_origin(accepted) as origin_port:
            async with tunnel_through_proxy(origin_port, proxied) as (server, _reader, _writer):
                # The client stops reading here: only the lifetime can release the relay.
                await await_until(lambda: bool(accepted), "the origin to accept the tunnel")
                await await_until(
                    lambda: server.active_handlers == 0,
                    "the lifetime to release the relay",
                    guard=_RELEASE_GUARD,
                )
                assert proxied[0].is_closing(), "the origin socket survived the lifetime"
    assert not _logged(records, "Unhandled exception"), "an expiry must not surface as a handler crash"


async def test_a_silent_origin_after_the_request_eof_still_expires_quietly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills mutants: the relay ceiling deleted (the idle half's own expiry logs as a
    tunnel fault) and the ceiling re-raising (an unhandled handler traceback)."""
    _short_lifetime(monkeypatch)
    seen: list[asyncio.StreamWriter] = []
    idle: list[bool] = []
    async with _proxy_logs() as records:
        async with _silent_origin(seen, idle) as origin_port:
            async with tunnel_through_proxy(origin_port) as (server, _reader, writer):
                writer.write_eof()
                await await_until(lambda: bool(idle), "the origin to read the request to its end")
                await await_until(lambda: server.active_handlers == 0, "the lifetime to release both halves")
    assert not _logged(records, "egress tunnel half ended"), "an expiry is not a tunnel fault"
    assert not _logged(records, "Unhandled exception"), "an expiry must not surface as a handler crash"


async def test_a_client_reset_before_the_header_block_is_not_a_fault() -> None:
    """Kills mutant: ConnectionResetError from the header read escapes the handler."""
    server = await serve_proxy(
        policy=UNRESTRICTED_HOST_POLICY,
        dial=refusing_dial("a silent client must never dial"),
        register=False,
    )
    _reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    try:
        async with _proxy_logs() as records:
            writer.write(b"CONNECT example.com:443 HTTP/1.1\r\nHost: exam")
            await writer.drain()
            await await_until(lambda: server.active_handlers == 1, "the header read to be parked")
            await _reset(writer)
            await await_until(lambda: server.active_handlers == 0, "the reset connection to be reaped")
        assert _logged(records, "a vanished egress client is a closed connection")
        assert not _logged(records, "Unhandled exception")
    finally:
        await server.aclose()
