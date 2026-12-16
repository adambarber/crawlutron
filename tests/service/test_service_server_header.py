"""The service's HTTP responses carry no uvicorn ``Server`` banner header."""

from __future__ import annotations

import asyncio
import socket
from typing import cast

import pytest
import uvicorn
from fastapi import FastAPI
from starlette.responses import PlainTextResponse

from crawlutron_admit.task_scope import Count, Duration, Grace, NamedRegistry, TaskScope
from crawlutron_service import __main__ as service_main


async def _home() -> PlainTextResponse:
    return PlainTextResponse("ok")


_APP = FastAPI()
_APP.add_api_route("/", _home, methods=["GET"])


class _ReadyServer(uvicorn.Server):
    """A server that signals readiness once its listener is serving."""

    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready = asyncio.Event()

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        self.ready.set()


def _scope() -> TaskScope:
    return TaskScope.process(
        registry=NamedRegistry(name="service-server-header", limit=Count(1), retry_after=Duration(0.1)),
        grace=Grace(2),
    )


async def test_the_served_response_carries_no_server_header(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills a missing or true ``server_header``: uvicorn would emit ``server: uvicorn``."""
    recorded: dict[str, object] = {}

    def record(app: object, **kwargs: object) -> None:
        recorded["app"] = app
        recorded["kwargs"] = kwargs

    monkeypatch.setattr(uvicorn, "run", record)
    assert service_main.main([]) == 0
    handed = cast("dict[str, object]", recorded["kwargs"])
    assert handed.get("server_header") is False, handed

    listener = socket.create_server(("127.0.0.1", 0))
    listener.setblocking(False)
    port = int(listener.getsockname()[1])
    config = uvicorn.Config(
        _APP,
        host="127.0.0.1",
        port=port,
        server_header=cast(bool, handed["server_header"]),
        lifespan="off",
        log_level="critical",
    )
    server = _ReadyServer(config)
    try:
        async with _scope() as scope:
            serving = scope.spawn_now(lambda: server.serve(sockets=[listener]))
            await server.ready.wait()
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
            await writer.drain()
            raw = await reader.read()
            writer.close()
            await writer.wait_closed()
            server.should_exit = True
            await serving.task
    finally:
        listener.close()
    head = raw.split(b"\r\n\r\n", 1)[0].lower().split(b"\r\n")[1:]
    assert b"ok" in raw
    assert not any(line.startswith(b"server:") for line in head), raw
