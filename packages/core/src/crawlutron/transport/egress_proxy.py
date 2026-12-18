"""The sole admit-or-refuse egress door: loopback CONNECT/HTTP proxy, no MITM.

The shipped topology wires all service egress here; wall-consumer: time.monotonic() bounds every tunnel relay.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import cast
from urllib.parse import urlsplit

from crawlutron.safety.header_authority import PROXY_FORWARD_STRIP_PREFIXES
from crawlutron.transport.pinned_dns import bounded_thread_resolve, resolve_and_pin_host
from safe_url import HostPolicy, NormalizedUrl, is_loopback_bind, process_state

__all__ = [
    "ProxyBindRefused",
    "ProxyServer",
    "ProxyTarget",
    "TUNNEL_LIFETIME",
    "admit_proxy_target",
    "serve_proxy",
]

_LOGGER = logging.getLogger(__name__)
_REFUSAL_HEADER = "x-crawlutron-egress-refusal"
_Reader = asyncio.StreamReader
_Writer = asyncio.StreamWriter

_Dial = Callable[[str, int], Awaitable[tuple[_Reader, _Writer]]]
_REFUSAL_LINE = _REFUSAL_HEADER.lower().encode("ascii") + b":"
_DRAIN_TIMEOUT = 30.0
_MAX_HEAD = 65536
# The public relay bound: the one deadline a regression drives directly.
TUNNEL_LIFETIME = 300.0
_HANDLER_JOIN_TIMEOUT = 5.0


_LIVE_SERVERS: set[ProxyServer] = set()
# Every server this module ever started, registered or not: the guard reads live
# state from here, because the production sidecar registers nothing.
_ALL_SERVERS: set[ProxyServer] = set()


class ProxyBindRefused(ValueError):
    """A non-loopback listen address was refused: egress stays on this machine."""


@dataclass(frozen=True, slots=True)
class ProxyTarget:
    """An admitted destination: logical host for identity, pinned IP for the dial."""

    url: NormalizedUrl
    pinned_ip: str
    port: int

    @property
    def logical_host(self) -> str:
        """The hostname TLS and Host must attest, never the pinned IP."""
        return self.url.host

    @property
    def tls_hostname(self) -> str | None:
        """The SNI the client keeps through the tunnel; None for plain HTTP."""
        return self.url.tls_hostname


def admit_proxy_target(authority: str, *, policy: HostPolicy, scheme: str = "https") -> ProxyTarget:
    """The one admit-or-refuse door: safe_url verdict (host, egress, port) plus a fresh public pin."""
    url = NormalizedUrl(f"{scheme}://{authority}/", policy=policy)
    port = url.port or (443 if scheme == "https" else 80)
    # The constructor is the one port-policy door: its verdict already ran.
    _, pinned = resolve_and_pin_host(url)
    return ProxyTarget(url=url, pinned_ip=pinned, port=port)


async def _admit(authority: str, *, policy: HostPolicy, scheme: str) -> ProxyTarget:
    """Off-loop admission: a resolver lookup never blocks the proxy event loop."""
    return await bounded_thread_resolve(
        lambda: admit_proxy_target(authority, policy=policy, scheme=scheme), timeout_seconds=None
    )


async def _refuse(writer: _Writer, status: int, reason: str, failure: str | None = None) -> None:
    """Answer with a fixed reason only; the target and its headers never appear."""
    marker = f"{_REFUSAL_HEADER}: {failure}\r\n" if failure else ""
    body = f"HTTP/1.1 {status} {reason}\r\n{marker}Content-Length: 0\r\nConnection: close\r\n\r\n"
    writer.write(body.encode("ascii"))
    await writer.drain()
    writer.close()


def _strip_refusal_header(head: bytes) -> bytes:
    """Remove the private marker from an origin's HTTP response header block."""
    kept = [line for line in head.split(b"\r\n") if not line.lower().startswith(_REFUSAL_LINE)]
    return b"\r\n".join(kept)


class _OriginHeadOverflow(Exception):
    """An origin response head crossed the cap without a header terminator."""


def _clean_origin_chunk(pending: bytes, data: bytes) -> tuple[bytes, bytes | None]:
    """Strip the marker once the header block is whole; buffer an incomplete one."""
    buffered = pending + data
    end = buffered.find(b"\r\n\r\n")
    if end < 0:
        if len(buffered) >= _MAX_HEAD:
            raise _OriginHeadOverflow
        return (b"", buffered)
    return _strip_refusal_header(buffered[: end + 4]) + buffered[end + 4 :], None


async def _client_to_origin(reader: _Reader, upstream_writer: _Writer) -> None:
    """Forward request bytes; a client write-EOF half-closes the origin."""
    deadline = time.monotonic() + TUNNEL_LIFETIME
    try:
        while time.monotonic() < deadline:
            data = await asyncio.wait_for(reader.read(65536), deadline - time.monotonic())
            if not data:
                break
            upstream_writer.write(data)
            await asyncio.wait_for(upstream_writer.drain(), _DRAIN_TIMEOUT)
    except TimeoutError:
        return
    finally:
        # Client write-EOF means no more request bytes: half-close the origin's write side.
        # The client-facing writer stays open -- it may still read.
        if upstream_writer.can_write_eof():
            upstream_writer.write_eof()
        else:
            upstream_writer.close()


async def _origin_to_client(
    upstream_reader: _Reader, writer: _Writer, upstream_writer: _Writer, *, strip_refusal: bool
) -> None:
    """Forward origin bytes; a stalled client write releases the origin."""
    pending: bytes | None = b"" if strip_refusal else None
    deadline = time.monotonic() + TUNNEL_LIFETIME
    try:
        while time.monotonic() < deadline:
            data = await asyncio.wait_for(upstream_reader.read(65536), deadline - time.monotonic())
            if not data:
                break
            if pending is not None:
                try:
                    data, pending = _clean_origin_chunk(pending, data)
                except _OriginHeadOverflow:
                    await _refuse(writer, 502, "Bad-Gateway")
                    pending = b""
                    if upstream_writer.transport is not None:
                        upstream_writer.transport.abort()
                    return
                if pending is not None and not data:
                    continue
            try:
                writer.write(data)
                await asyncio.wait_for(writer.drain(), _DRAIN_TIMEOUT)
            except (TimeoutError, OSError):
                # A client that stopped reading must not leave the origin blocked
                # in send; the bounded drain is the release valve.
                if upstream_writer.transport is not None:
                    upstream_writer.transport.abort()
                raise
    finally:
        if pending:
            writer.write(pending)
        writer.close()
        upstream_writer.close()


async def _relay(
    reader: _Reader,
    writer: _Writer,
    upstream_reader: _Reader,
    upstream_writer: _Writer,
    *,
    strip_refusal: bool = False,
    writers: list[_Writer],
) -> None:
    """Copy bytes both ways under one finite lifetime; an overrun aborts both sockets."""
    writers.append(upstream_writer)
    try:
        outcomes = await asyncio.wait_for(
            asyncio.gather(
                _client_to_origin(reader, upstream_writer),
                _origin_to_client(upstream_reader, writer, upstream_writer, strip_refusal=strip_refusal),
                return_exceptions=True,
            ),
            TUNNEL_LIFETIME,
        )
    except TimeoutError:
        # The relay ceiling: a half stalled in a write or drain ends here, quietly.
        for owned in writers:
            if owned.transport is not None:
                owned.transport.abort()
        return
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            # A dead half is a fault worth a log line, never a discarded result (#1777).
            _LOGGER.warning("egress tunnel half ended with %r", outcome)


def _with_logical_host(raw: bytes, host: str, port: int, scheme: str) -> bytes:
    """Rewrite Host and drop proxy hop headers; other caller headers ride verbatim."""
    value = host if port == (80 if scheme == "http" else 443) else f"{host}:{port}"
    lines = [line for line in raw.split(b"\r\n") if line]
    kept = [
        f"Host: {value}\r\n".encode("ascii") if line.lower().startswith(b"host:") else line + b"\r\n"
        for line in lines
        if not line.lower().startswith(PROXY_FORWARD_STRIP_PREFIXES)
    ]
    if not any(line.lower().startswith(b"host:") for line in lines):
        kept.insert(0, f"Host: {value}\r\n".encode("ascii"))
    return b"".join([*kept, b"\r\n"])


async def _admit_and_dial(
    authority: str, writer: _Writer, policy: HostPolicy, dial: _Dial, scheme: str, mode: str
) -> tuple[ProxyTarget, _Reader, _Writer] | None:
    """The one admit-then-dial path; both request shapes refuse identically."""
    try:
        plan = await _admit(authority, policy=policy, scheme=scheme)
    except (ValueError, OSError, TimeoutError):
        _LOGGER.warning("egress proxy refused a %s target", mode)
        await _refuse(writer, 403, "Forbidden")
        return None
    upstream_reader, upstream_writer = await _dial(plan, writer, dial)
    if upstream_reader is None or upstream_writer is None:
        return None
    return plan, upstream_reader, upstream_writer


async def _forward(
    reader: _Reader,
    writer: _Writer,
    method: str,
    target: str,
    headers: bytes,
    policy: HostPolicy,
    dial: _Dial,
    writers: list[_Writer],
) -> None:
    """Absolute-form HTTP hop: admit the authority, then relay with Host logical."""
    parts = urlsplit(target)
    if parts.scheme != "http" or not parts.netloc:
        await _refuse(writer, 400, "Bad-Request")
        return
    admitted = await _admit_and_dial(parts.netloc, writer, policy, dial, parts.scheme, "HTTP")
    if admitted is None:
        return
    plan, upstream_reader, upstream_writer = admitted
    origin_path = parts.path or "/"
    if parts.query:
        origin_path = f"{origin_path}?{parts.query}"
    request_line = f"{method} {origin_path} HTTP/1.1\r\n".encode("ascii")
    rewritten = _with_logical_host(headers, plan.logical_host, plan.port, plan.url.scheme)
    upstream_writer.write(request_line + rewritten)
    await upstream_writer.drain()
    await _relay(reader, writer, upstream_reader, upstream_writer, strip_refusal=True, writers=writers)


async def _tunnel(
    reader: _Reader,
    writer: _Writer,
    target: str,
    policy: HostPolicy,
    dial: _Dial,
    writers: list[_Writer],
) -> None:
    """CONNECT hop: admit the authority, then pipe raw TLS bytes untouched."""
    admitted = await _admit_and_dial(target, writer, policy, dial, "https", "CONNECT")
    if admitted is None:
        return
    _, upstream_reader, upstream_writer = admitted
    writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
    await writer.drain()
    await _relay(reader, writer, upstream_reader, upstream_writer, writers=writers)


async def _dial(plan: ProxyTarget, writer: _Writer, dial: _Dial) -> tuple[_Reader | None, _Writer | None]:
    """Dial the pinned IP; a dial fault becomes a response, never a traceback."""
    try:
        return await dial(plan.pinned_ip, plan.port)
    except OSError:
        _LOGGER.warning("egress proxy could not reach the pinned target")
        await _refuse(writer, 502, "Bad-Gateway", failure="dial-failed")
        return None, None


async def _read_headers(reader: _Reader) -> bytes | None:
    """Read one request's header block, capped so a hostile client cannot stall."""
    try:
        return await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30.0)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ValueError):
        return None


def _make_handler(policy: HostPolicy, dial: _Dial, owner: list[ProxyServer]):
    """Build one connection handler bound to this server's policy and dial seam."""

    async def handle(reader: _Reader, writer: _Writer) -> None:
        server = owner[0]
        # A connection handler always runs inside its own asyncio task.
        task = cast("asyncio.Task[None]", asyncio.current_task())
        writers: list[_Writer] = []
        server._track(task, writers)
        # A header-stalled client still owns a socket the abort door must reach.
        writers.append(writer)
        try:
            block = await _read_headers(reader)
            if block is None:
                await _refuse(writer, 400, "Bad-Request")
                return
            first_line, _, rest = block.partition(b"\r\n")
            try:
                first = first_line.decode("ascii").strip()
            except UnicodeError:
                await _refuse(writer, 400, "Bad-Request")
                return
            parts = first.split()
            if len(parts) != 3:
                await _refuse(writer, 400, "Bad-Request")
                return
            method, target, _version = parts
            if method == "CONNECT":
                await _tunnel(reader, writer, target, policy, dial, writers)
            else:
                await _forward(reader, writer, method, target, rest, policy, dial, writers)
        except (ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError) as exc:
            _LOGGER.debug("a vanished egress client is a closed connection, not a fault: %r", exc)
        finally:
            server._untrack(task, writers)
            writer.close()

    return handle


class ProxyServer:
    """A running loopback proxy; ``aclose`` stops it and drops its registration."""

    __slots__ = ("_handlers", "_port", "_server", "_bind_host", "_closed")

    def __init__(self, server: asyncio.AbstractServer, port: int, bind_host: str) -> None:
        self._server = server
        self._port = port
        self._bind_host = bind_host
        self._closed = False
        self._handlers: dict[asyncio.Task[None], list[_Writer]] = {}
        _ALL_SERVERS.add(self)

    @property
    def port(self) -> int:
        """The ephemeral loopback port this proxy listens on."""
        return self._port

    @property
    def bind_host(self) -> str:
        """The host address this proxy is bound to."""
        return self._bind_host

    @property
    def is_live(self) -> bool:
        """Whether the listener is still accepting connections."""
        return self._server.is_serving()

    @property
    def active_handlers(self) -> int:
        """How many tunnel/forward handlers this listener still owns."""
        return len(self._handlers)

    @property
    def tunnel_lifetime_seconds(self) -> float:
        """The finite lifetime every relay is bounded by."""
        return TUNNEL_LIFETIME

    def _track(self, task: asyncio.Task[None], writers: list[_Writer]) -> None:
        """Own one handler and the writers it may have opened."""
        self._handlers[task] = writers

    def _untrack(self, task: asyncio.Task[None], writers: list[_Writer]) -> None:
        """Release a handler that finished; the writers close in its finally."""
        self._handlers.pop(task, None)
        self._forget_if_idle()

    def _forget_if_idle(self) -> None:
        """Drop the guard's record once this server is closed and owns no handler."""
        if self._closed and not self._handlers:
            _ALL_SERVERS.discard(self)

    def abort_handlers(self) -> None:
        """Abort every socket a live handler owns; call on the creating loop."""
        for writers in tuple(self._handlers.values()):
            for writer in writers:
                if writer.transport is not None:
                    writer.transport.abort()

    def _close(self) -> None:
        """Idempotent lifecycle door: deregister and close the listener once."""
        _LIVE_SERVERS.discard(self)
        if not self._closed:
            self._closed = True
            self._server.close()
        self._forget_if_idle()

    def is_tracked(self) -> bool:
        """Whether a reset can still reach this listener's relays."""
        return self in _ALL_SERVERS

    async def aclose(self) -> None:
        """Stop accepting and reap the handlers this listener created."""
        self._close()
        # Closing the sockets ends each relay through its own read-EOF path.
        self.abort_handlers()
        if self._handlers:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*self._handlers, return_exceptions=True),
                    _HANDLER_JOIN_TIMEOUT,
                )
            except TimeoutError:
                self.abort_handlers()
        await self._server.wait_closed()

    async def serve_forever(self) -> None:
        """Run until closed; aclose is the sole owner of close and wait."""
        try:
            await self._server.wait_closed()
        finally:
            await self.aclose()


async def serve_proxy(
    *,
    policy: HostPolicy,
    host: str = "127.0.0.1",
    port: int = 0,
    dial: _Dial | None = None,
    sidecar_bind: ipaddress.IPv4Address | None = None,
    register: bool = True,
) -> ProxyServer:
    """Start a loopback proxy; sidecar_bind admits only the unspecified address.
    ``register=False`` makes the caller sole owner of ``aclose`` on this loop.
    """
    # Validate sidecar_bind and host combination
    if sidecar_bind is not None:
        # Only the unspecified address (INADDR_ANY / 0.0.0.0) is admitted
        if sidecar_bind != ipaddress.IPv4Address(socket.INADDR_ANY):
            raise ProxyBindRefused("sidecar_bind admits only the unspecified IPv4 address (0.0.0.0)")
        # Conflicting host argument is refused
        if host != "127.0.0.1":
            raise ProxyBindRefused("host and sidecar_bind cannot both specify a non-loopback bind")
        bind_host = str(sidecar_bind)  # "0.0.0.0"
    else:
        # Default: loopback-only
        if not is_loopback_bind(host):
            raise ProxyBindRefused("egress proxy binds loopback only")
        bind_host = host

    upstream = dial if dial is not None else _open_target
    owner: list[ProxyServer] = []
    server = await asyncio.start_server(_make_handler(policy, upstream, owner), bind_host, port)
    actual_port = server.sockets[0].getsockname()[1]
    wrapped = ProxyServer(server, actual_port, bind_host)
    owner.append(wrapped)
    if register:
        _LIVE_SERVERS.add(wrapped)
    return wrapped


async def _open_target(host: str, port: int) -> tuple[_Reader, _Writer]:
    """The production dial: a raw TCP connection to the pinned IP."""
    return await asyncio.open_connection(host, port)


def _reset() -> None:
    """Close every registered proxy and abort the relays it left behind."""
    for server in tuple(_LIVE_SERVERS):
        server._close()
    _LIVE_SERVERS.clear()
    for server in tuple(_ALL_SERVERS):
        server.abort_handlers()
    survivors = [server for server in _ALL_SERVERS if server.is_live or server.active_handlers]
    _ALL_SERVERS.clear()
    _ALL_SERVERS.update(survivors)


def _has() -> bool:
    """Whether a registered listener or any live relay handler is still held."""
    return bool(_LIVE_SERVERS) or any(server.active_handlers > 0 for server in tuple(_ALL_SERVERS))


process_state.register(__name__, _reset, _has)
