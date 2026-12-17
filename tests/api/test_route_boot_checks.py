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
    caller_work_router,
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


async def _bare_endpoint() -> None:
    """A bare Starlette Route body; the posture is the subject."""


def test_a_bare_starlette_route_outside_a_postured_router_refuses_boot() -> None:
    """Mutant killed: reintroducing the non-APIRoute skip in collect_mounted."""
    import starlette.routing

    app = harness_app()
    app.router.routes.append(starlette.routing.Route("/bare", _bare_endpoint, methods=["GET"]))
    with pytest.raises(RuntimeError) as excinfo:
        validate_route_postures(app)
    message = str(excinfo.value)
    assert _UNDECLARED in message, message
    assert "GET /bare" in message, message


def test_a_bare_route_inside_a_postured_router_inherits_its_policy() -> None:
    """Mutant killed: dropping non-APIRoute routes from the PosturedRouter walk."""
    import starlette.routing

    router = public_router()
    router.routes.append(starlette.routing.Route("/stamped-bare", _bare_endpoint, methods=["GET"]))
    app = harness_app(router)
    validate_route_postures(app)
    assert build_route_postures(app)[("get", "/stamped-bare")] == RoutePolicy.PUBLIC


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
