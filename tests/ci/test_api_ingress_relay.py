"""The loopback API ingress relay has a fixed upstream and a clean lifecycle."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket

import pytest

from crawlutron_admit.task_scope import Grace, ScopeRefused, TaskScope
from tests._clocks import HANG_GUARD_SECONDS, await_until
from tests._fetcher_factories import reserved_loopback_socket, reserved_refusal_socket


async def _echo_server(sink: list[bytes] | None = None) -> tuple[asyncio.Server, int]:
    """Start a loopback echo server, recording what it receives when given a sink."""

    async def _echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        payload = await reader.read(4096)
        if sink is not None:
            sink.append(payload)
        writer.write(b"echo:" + payload)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(_echo, "127.0.0.1", 0)
    return server, int(server.sockets[0].getsockname()[1])


def test_ingress_config_defaults_and_rejects_bad_values() -> None:
    """Only the fixed upstream and a valid bind are admitted."""
    from scripts.api_ingress_sidecar import parse_ingress_config

    config = parse_ingress_config({})
    assert config[0] == ipaddress.IPv4Address(socket.INADDR_ANY)
    assert (config[2], config[3]) == ("crawlutron", 8765)

    bad = (
        {"API_INGRESS_BIND_HOST": "127.0.0.1"},
        {"API_INGRESS_BIND_HOST": "8.8.8.8"},
        {"API_INGRESS_BIND_HOST": "not-an-ip"},
        {"API_INGRESS_BIND_HOST": ""},
        {"API_INGRESS_BIND_PORT": ""},
        {"API_INGRESS_BIND_PORT": "0"},
        {"API_INGRESS_BIND_PORT": "70000"},
        {"API_INGRESS_BIND_PORT": "1 2"},
        {"API_INGRESS_BIND_PORT": "-1"},
        {"API_INGRESS_UPSTREAM_HOST": ""},
        {"API_INGRESS_UPSTREAM_HOST": "user@evil/"},
        {"API_INGRESS_UPSTREAM_HOST": "evil:8765"},
        {"API_INGRESS_UPSTREAM_PORT": ""},
        {"API_INGRESS_UPSTREAM_PORT": "nope"},
        {"API_INGRESS_UPSTREAM_PORT": "0"},
        {"API_INGRESS_UPSTREAM_PORT": "70000"},
    )
    for env in bad:
        with pytest.raises(ValueError):
            parse_ingress_config(env)


async def test_relay_pipes_bytes_and_half_close() -> None:
    """The relay carries bytes both ways and ends cleanly on client half-close."""
    from scripts.api_ingress_sidecar import parse_ingress_config, serve_forever, start

    sink: list[bytes] = []
    upstream, upstream_port = await _echo_server(sink)
    async with upstream:
        with reserved_loopback_socket() as bind_sock:
            config = parse_ingress_config(
                {
                    "API_INGRESS_BIND_HOST": "0.0.0.0",
                    "API_INGRESS_BIND_PORT": str(int(bind_sock.getsockname()[1])),
                    "API_INGRESS_UPSTREAM_HOST": "127.0.0.1",
                    "API_INGRESS_UPSTREAM_PORT": str(upstream_port),
                }
            )
            server, port, scope = await start(config, sock=bind_sock)
            serving = scope.spawn_now(lambda: serve_forever(server, scope))
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                try:
                    writer.write(b"ping")
                    await writer.drain()
                    writer.write_eof()
                    assert await reader.read(4096) == b"echo:ping"
                finally:
                    writer.close()
                    await writer.wait_closed()
            finally:
                await scope.stop(serving, Grace(2))
            assert not server.is_serving()
    assert sink == [b"ping"]
    assert scope.registry.active.value == 0


async def test_failed_upstream_dial_closes_client_and_releases_slot(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A dead upstream closes the client socket and returns the relay's slot."""
    from scripts.api_ingress_sidecar import parse_ingress_config, serve_forever, start

    with reserved_loopback_socket() as bind_sock, reserved_refusal_socket() as upstream_guard:
        config = parse_ingress_config(
            {
                "API_INGRESS_BIND_HOST": "0.0.0.0",
                "API_INGRESS_BIND_PORT": str(int(bind_sock.getsockname()[1])),
                "API_INGRESS_UPSTREAM_HOST": "127.0.0.1",
                "API_INGRESS_UPSTREAM_PORT": str(int(upstream_guard.getsockname()[1])),
            }
        )
        server, port, scope = await start(config, sock=bind_sock)
        serving = scope.spawn_now(lambda: serve_forever(server, scope))
        baseline = scope.registry.active.value
        before_tasks = set(asyncio.all_tasks())
        caplog.set_level(logging.WARNING, logger="scripts.api_ingress_sidecar")
        timed_out = False
        refused: ScopeRefused | None = None
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                # Unbounded, the leaked relay task survives cancel(), leaving select()
                # with no timer: it hangs past 200s instead of failing at the 120s alarm.
                await asyncio.wait_for(reader.read(1), timeout=HANG_GUARD_SECONDS)
            except TimeoutError:
                timed_out = True
            finally:
                writer.close()
                await writer.wait_closed()
            if not timed_out:
                await _assert_failed_dial_did_not_leak(caplog, scope, baseline, before_tasks)
        finally:
            try:
                await scope.stop(serving, Grace(2))
            except ScopeRefused as exc:
                refused = exc
        if timed_out:
            pytest.fail("client socket left open on failed dial")
        assert refused is None, "the relay scope refused to stop: a task outlived the grace"
        assert not server.is_serving()


async def test_stopping_the_ingress_with_a_live_client_settles() -> None:
    """A live relay never holds the listener's stop: the scope owns the drain."""
    from scripts.api_ingress_sidecar import parse_ingress_config, serve_forever, start

    sink: list[bytes] = []
    upstream, upstream_port = await _echo_server(sink)
    async with upstream:
        with reserved_loopback_socket() as bind_sock:
            config = parse_ingress_config(
                {
                    "API_INGRESS_BIND_HOST": "0.0.0.0",
                    "API_INGRESS_BIND_PORT": str(int(bind_sock.getsockname()[1])),
                    "API_INGRESS_UPSTREAM_HOST": "127.0.0.1",
                    "API_INGRESS_UPSTREAM_PORT": str(upstream_port),
                }
            )
            server, port, scope = await start(config, sock=bind_sock)
            serving = scope.spawn_now(lambda: serve_forever(server, scope))
            _reader, writer = await asyncio.open_connection("127.0.0.1", port)
            refused: ScopeRefused | None = None
            settled = False
            try:
                await await_until(lambda: scope.registry.active.value >= 2, "the relay was admitted")
            finally:
                try:
                    await scope.stop(serving, Grace(2))
                except ScopeRefused as exc:
                    refused = exc
                writer.close()
                await writer.wait_closed()
                # A stop conveys cancellation, so awaiting the task itself would raise;
                # a pending result after the budget means it never settled.
                _, pending = await asyncio.wait({serving.task}, timeout=HANG_GUARD_SECONDS)
                settled = not pending
            assert settled, "the serving task never settled"
            assert refused is None, "the ingress refused to stop while a client connection was live"
            assert not server.is_serving()


async def test_the_scope_drains_a_relay_admitted_before_the_serving_task() -> None:
    """A relay registered first is stopped by the serving task's own scope exit."""
    from scripts.api_ingress_sidecar import parse_ingress_config, serve_forever, start

    sink: list[bytes] = []
    upstream, upstream_port = await _echo_server(sink)
    async with upstream:
        with reserved_loopback_socket() as bind_sock:
            config = parse_ingress_config(
                {
                    "API_INGRESS_BIND_HOST": "0.0.0.0",
                    "API_INGRESS_BIND_PORT": str(int(bind_sock.getsockname()[1])),
                    "API_INGRESS_UPSTREAM_HOST": "127.0.0.1",
                    "API_INGRESS_UPSTREAM_PORT": str(upstream_port),
                }
            )
            server, port, scope = await start(config, sock=bind_sock)
            # Accept before the serving task joins the scope, so the relay's handle comes
            # first: the exit has to claim the relay, not self-cancel before reaching it.
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                await await_until(lambda: scope.registry.active.value >= 1, "the relay was admitted")
                serving = scope.spawn_now(lambda: serve_forever(server, scope))
                # One scheduling pass: the task is queued at spawn, so it reaches its own
                # exit-guarded listener wait before the stop below cancels it.
                await asyncio.sleep(0)
                refused: ScopeRefused | None = None
                try:
                    await scope.stop(serving, Grace(2))
                except ScopeRefused as exc:
                    refused = exc
                assert refused is None, "the ingress refused to stop while a client connection was live"
                assert serving.task.done()
                assert scope.registry.active.value == 0, "the stop left the relay's slot registered"
                assert await asyncio.wait_for(reader.read(1), timeout=HANG_GUARD_SECONDS) == b""
            finally:
                writer.close()
                await writer.wait_closed()
            assert not server.is_serving()


async def _assert_failed_dial_did_not_leak(
    caplog: pytest.LogCaptureFixture,
    scope: TaskScope,
    baseline: int,
    before_tasks: set[asyncio.Task[object]],
) -> None:
    """A failed dial logs a redacted reason, frees its slot and leaves no task."""
    logger_name = "scripts.api_ingress_sidecar"
    reasons = [record.getMessage() for record in caplog.records if record.name == logger_name]
    assert any("could not reach the fixed upstream" in reason for reason in reasons), reasons
    assert all("127.0.0.1" not in reason for reason in reasons), "target echoed in refusal"
    for _ in range(200):
        active = scope.registry.active.value
        if active == baseline:
            break
        await asyncio.sleep(0.01)
    assert active == baseline, "failed relay leaked its registry slot"
    leaked = [task for task in asyncio.all_tasks() if task not in before_tasks and not task.done()]
    assert leaked == [], "failed relay left a pending task"


async def test_relay_ignores_client_selected_upstream() -> None:
    """Client-supplied URL, Host and payload never change the fixed dial target."""
    from scripts.api_ingress_sidecar import parse_ingress_config, serve_forever, start

    sink: list[bytes] = []
    upstream, upstream_port = await _echo_server(sink)
    attacker_sink: list[bytes] = []
    attacker, attacker_port = await _echo_server(attacker_sink)
    async with upstream, attacker:
        with reserved_loopback_socket() as bind_sock:
            config = parse_ingress_config(
                {
                    "API_INGRESS_BIND_HOST": "0.0.0.0",
                    "API_INGRESS_BIND_PORT": str(int(bind_sock.getsockname()[1])),
                    "API_INGRESS_UPSTREAM_HOST": "127.0.0.1",
                    "API_INGRESS_UPSTREAM_PORT": str(upstream_port),
                }
            )
            server, port, scope = await start(config, sock=bind_sock)
            serving = scope.spawn_now(lambda: serve_forever(server, scope))
            hostile = (
                f"GET http://attacker.invalid:{attacker_port}/ HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{attacker_port}\r\n"
                "X-Forward-To: 127.0.0.1\r\n\r\n"
            ).encode()
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                try:
                    writer.write(hostile)
                    await writer.drain()
                    assert await reader.read(4096) == b"echo:" + hostile
                finally:
                    writer.close()
                    await writer.wait_closed()
            finally:
                await scope.stop(serving, Grace(2))
            assert not server.is_serving()
    assert sink == [hostile]
    assert attacker_sink == []
    await await_until(lambda: scope.registry.active.value == 0, "the relays drained")
    assert scope.registry.active.value == 0


def test_reserved_port_cannot_be_stolen_before_handoff() -> None:
    """A rival bind fails while the helper still owns the reservation."""
    with reserved_loopback_socket() as sock, socket.socket() as rival:
        with pytest.raises(OSError):
            rival.bind(sock.getsockname())


async def test_relay_binds_the_callers_live_socket() -> None:
    """The listener adopts the owned socket; no second bind races the handoff."""
    from scripts.api_ingress_sidecar import parse_ingress_config, start

    with reserved_loopback_socket() as bind_sock:
        config = parse_ingress_config(
            {
                "API_INGRESS_BIND_HOST": "0.0.0.0",
                "API_INGRESS_BIND_PORT": str(int(bind_sock.getsockname()[1])),
                "API_INGRESS_UPSTREAM_HOST": "127.0.0.1",
                "API_INGRESS_UPSTREAM_PORT": "8765",
            }
        )
        server, port, scope = await start(config, sock=bind_sock)
        try:
            assert server.sockets[0].fileno() == bind_sock.fileno()
            assert port == int(bind_sock.getsockname()[1])
        finally:
            server.close()
            await server.wait_closed()
        assert not server.is_serving()
        assert scope.registry.active.value == 0
