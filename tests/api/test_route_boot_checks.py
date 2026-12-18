"""The posture boot checks (#915): an undeclared route refuses to boot.

Each check names one drift a patch can introduce; every red names the route.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi import APIRouter

from crawlutron_rest.api.route_boot import validate_route_postures
from crawlutron_rest.api.route_layer import (
    PosturedRouter,
    caller_read_router,
    caller_work_router,
    operator_router,
    operator_soft_router,
    public_router,
    self_auth_router,
)
from crawlutron_rest.api.route_policy import RoutePolicy
from crawlutron_rest.api.route_postures import build_route_postures
from tests._app_harnesses import harness_app

_UNDECLARED = "routes without a declared RoutePolicy posture (an undeclared route refuses to boot, #915)"


def _stamp_probe_router() -> APIRouter:
    """A bare ``APIRouter`` whose one route carries no posture stamp."""
    router = APIRouter()

    @router.get("/v1/ghost")
    async def ghost() -> None:
        """A route body with no behavior; the stamp is the subject."""

    return router


def _folded_probe_router() -> APIRouter:
    """A head-only door mounted through ``add_api_route`` directly."""
    router = APIRouter()
    router.add_api_route("/folded", lambda: None, methods=["HEAD"])
    return router


@pytest.mark.parametrize("router", [_stamp_probe_router(), _folded_probe_router()])
def test_an_unstamped_route_refuses_boot(router: APIRouter) -> None:
    """Checks 1: a route mounted without a posture stamp names its route and reds."""
    app = harness_app(router)
    with pytest.raises(RuntimeError) as excinfo:
        validate_route_postures(app)
    assert _UNDECLARED in str(excinfo.value)


_Factory = Callable[..., PosturedRouter]


@pytest.mark.parametrize(
    "factory",
    [public_router, caller_work_router, self_auth_router],
)
def test_every_posture_factory_stamps_its_routes(factory: _Factory) -> None:
    """Check 1 quiet half: every factory's routes carry the stamp, so boot accepts."""
    router = factory()

    @router.get("/stamped")
    async def stamped() -> None:
        """A route body with no behavior; the stamp is the subject."""

    app = harness_app(router)
    validate_route_postures(app)


async def _bare_endpoint(request=None):
    """A bare Starlette Route body that answers a public probe."""
    from starlette.responses import PlainTextResponse

    return PlainTextResponse("bare")


def _assert_refuses_boot(app, *markers: str) -> str:
    """Assert boot refuses with the undeclared-route prefix and every marker named."""
    with pytest.raises(RuntimeError) as excinfo:
        validate_route_postures(app)
    message = str(excinfo.value)
    assert _UNDECLARED in message, message
    for marker in markers:
        assert marker in message, message
    return message


def test_a_bare_starlette_route_outside_a_postured_router_refuses_boot() -> None:
    """Mutant killed: reintroducing the non-APIRoute skip in collect_mounted."""
    import starlette.routing

    app = harness_app()
    app.router.routes.append(starlette.routing.Route("/bare", _bare_endpoint, methods=["GET"]))
    _assert_refuses_boot(app, "GET /bare")


_GUARDED_FACTORIES = [
    pytest.param(operator_router, id="operator"),
    pytest.param(caller_work_router, id="caller_work"),
    pytest.param(caller_read_router, id="caller_read"),
    pytest.param(operator_soft_router, id="operator_soft"),
    pytest.param(self_auth_router, id="self_auth"),
]


@pytest.mark.parametrize("factory", _GUARDED_FACTORIES)
def test_a_guarded_bare_route_refuses_boot_before_an_unauthenticated_probe(factory: _Factory) -> None:
    """Mutant killed: assigning owner policy to a bare Route whose guard FastAPI never mounts.

    The guarded matrix refuses boot, so no unauthenticated probe can reach a bare handler;
    the posture map never carries the owner's policy for it either.
    """
    import starlette.routing

    router = factory()
    router.routes.append(starlette.routing.Route("/bare-probe", _bare_endpoint, methods=["GET"]))
    app = harness_app(router)
    _assert_refuses_boot(app, "GET /bare-probe", "non-APIRoute")
    assert ("get", "/bare-probe") not in build_route_postures(app)


async def test_a_public_bare_route_is_mapped_public_and_answers_an_unauthenticated_probe() -> None:
    """Control for the guarded matrix: PUBLIC is the one posture a bare Route may serve."""
    import starlette.routing

    from tests._async_harnesses import serve

    router = public_router()
    router.routes.append(starlette.routing.Route("/stamped-bare", _bare_endpoint, methods=["GET"]))
    app = harness_app(router)
    validate_route_postures(app)
    app.state.route_postures = build_route_postures(app)
    assert app.state.route_postures[("get", "/stamped-bare")] == RoutePolicy.PUBLIC
    async with serve(app) as client:
        response = await client.get("/stamped-bare")
    assert response.status_code == 200, response.text


def test_a_spoofed_docs_path_is_not_framework_allowlisted() -> None:
    """Mutant killed: allowlisting non-APIRoute routes by path alone instead of framework identity."""
    import starlette.routing

    app = harness_app()
    app.router.routes.append(
        starlette.routing.Route("/docs", _bare_endpoint, methods=["GET"], name="spoofed-docs")
    )
    _assert_refuses_boot(app, "/docs", "non-APIRoute")


class _BareAsgiApp:
    """An ASGI callable endpoint, so Starlette leaves a bare Route with no methods."""

    async def __call__(self, scope, receive, send) -> None:
        """Never reached: boot refuses the methodless ASGI route."""


async def _bare_websocket(websocket) -> None:
    """A bare WebSocketRoute endpoint; boot refuses it before any handshake."""


def _methodless_asgi_route():
    """A bare Starlette Route whose ASGI endpoint leaves its methods unset."""
    import starlette.routing

    return starlette.routing.Route("/methodless-asgi", _BareAsgiApp())


def _websocket_route():
    """A bare Starlette WebSocketRoute with no HTTP method entry."""
    import starlette.routing

    return starlette.routing.WebSocketRoute("/socket", _bare_websocket)


@pytest.mark.parametrize(
    ("route_factory", "path", "marker"),
    [
        pytest.param(_methodless_asgi_route, "/methodless-asgi", "no HTTP methods", id="methodless-asgi"),
        pytest.param(_websocket_route, "/socket", "WebSocketRoute", id="websocket"),
    ],
)
def test_methodless_and_websocket_routes_refuse_boot(route_factory, path: str, marker: str) -> None:
    """Mutant killed: methodless ASGI routes and WebSocketRoute escaping the posture walk."""
    router = public_router()
    router.routes.append(route_factory())
    app = harness_app(router)
    _assert_refuses_boot(app, path, marker)


def test_methodless_asgi_route_outside_postured_router_refuses_boot() -> None:
    """Methodless ASGI routes also refuse when mounted directly on the app."""
    import starlette.routing

    app = harness_app()
    app.router.routes.append(starlette.routing.Route("/methodless-direct", _BareAsgiApp()))
    _assert_refuses_boot(app, "/methodless-direct", "no HTTP methods")


def test_a_route_mounted_through_a_sub_app_refuses_boot() -> None:
    """Checks 1: a Starlette mount is walked too - its routes cannot hide from boot."""
    from fastapi import FastAPI

    sub = FastAPI()

    @sub.get("/sub")
    async def sub_route() -> None:
        """A route body with no behavior; the mount is the subject."""

    app = FastAPI()
    app.mount("/sub", sub)
    with pytest.raises(RuntimeError) as excinfo:
        validate_route_postures(app)
    assert _UNDECLARED in str(excinfo.value)
    assert "/sub" in str(excinfo.value)
