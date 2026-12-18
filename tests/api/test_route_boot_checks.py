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


def _docs_free_app(*routers):
    """Harness app without mounted docs routes, keeping docs config for allowlist checks."""
    app = harness_app(*routers)
    docs_names = {"openapi", "swagger_ui_html", "swagger_ui_redirect", "redoc_html"}
    app.router.routes[:] = [
        route for route in app.router.routes if getattr(route, "name", None) not in docs_names
    ]
    return app


def _genuine_docs_endpoint(name: str = "swagger_ui_html"):
    """FastAPI's own docs handler function for one configured docs route name."""
    for route in harness_app().router.routes:
        endpoint = getattr(route, "endpoint", None)
        if getattr(route, "name", None) == name and endpoint is not None:
            return endpoint
    raise AssertionError(f"FastAPI mounted no docs route named {name}")


def _docs_spoof_route(method: str = "GET", *, name: str = "swagger_ui_html", endpoint=None):
    """A bare app-level or router-level /docs Route with the given method and handler."""
    import starlette.routing

    return starlette.routing.Route("/docs", endpoint or _bare_endpoint, methods=[method], name=name)


def _assert_docs_spoof_refused(endpoint) -> None:
    """An app-level /docs spoof with this endpoint refuses boot and stays off postures."""
    app = _docs_free_app()
    app.router.routes.append(_docs_spoof_route(endpoint=endpoint))
    _assert_refuses_boot(app, "GET /docs", "non-APIRoute")
    assert ("get", "/docs") not in build_route_postures(app)


def test_a_spoofed_docs_path_is_not_framework_allowlisted() -> None:
    """Mutant killed: allowlisting non-APIRoute routes by path alone instead of framework identity."""
    app = harness_app()
    app.router.routes.append(_docs_spoof_route(name="spoofed-docs"))
    _assert_refuses_boot(app, "/docs", "non-APIRoute")


@pytest.mark.parametrize("factory", _GUARDED_FACTORIES)
@pytest.mark.parametrize(("method", "key"), [("GET", "get"), ("POST", "post")])
def test_a_guarded_docs_spoof_refuses_boot_and_absent_from_postures(
    factory: _Factory, method: str, key: str
) -> None:
    """Mutant killed: a /docs path+name spoof under a guarded router never boots or maps."""
    router = factory()
    router.routes.append(_docs_spoof_route(method))
    app = _docs_free_app(router)
    _assert_refuses_boot(app, f"{method} /docs", "non-APIRoute")
    assert (key, "/docs") not in build_route_postures(app)


def test_an_app_level_post_docs_spoof_refuses_boot() -> None:
    """Mutant killed: an app-level POST /docs spoof with the docs route name must refuse."""
    app = _docs_free_app()
    app.router.routes.append(_docs_spoof_route("POST"))
    _assert_refuses_boot(app, "POST /docs", "non-APIRoute")
    assert ("post", "/docs") not in build_route_postures(app)


def test_an_app_level_get_docs_spoof_with_wrong_endpoint_refuses_boot() -> None:
    """Mutant killed: dropping endpoint identity lets a lookalike /docs handler boot."""
    app = harness_app()
    app.router.routes.append(_docs_spoof_route())
    _assert_refuses_boot(app, "GET /docs", "non-APIRoute")


def test_a_functools_wraps_docs_spoof_refuses_boot_and_absent_from_postures() -> None:
    """Mutant killed: metadata copied by functools.wraps no longer proves FastAPI's handler."""
    import functools

    from starlette.responses import PlainTextResponse

    genuine = _genuine_docs_endpoint()

    @functools.wraps(genuine)
    async def spoofed(request):
        return PlainTextResponse("SPOOFED")

    _assert_docs_spoof_refused(spoofed)


def test_manually_forged_docs_handler_metadata_refuses_boot() -> None:
    """Mutant killed: assigning __module__/__qualname__ strings is not handler identity."""
    from starlette.responses import PlainTextResponse

    async def spoofed(request=None):
        return PlainTextResponse("SPOOFED")

    spoofed.__module__ = "fastapi.applications"
    spoofed.__qualname__ = "FastAPI.setup.<locals>.swagger_ui_html"
    _assert_docs_spoof_refused(spoofed)


def test_a_route_subclass_carrying_genuine_docs_identity_refuses_boot() -> None:
    """Mutant killed: isinstance(route, Route) admits a Route subclass with other handle behavior."""
    import starlette.routing

    class _RouteSubclass(starlette.routing.Route):
        """A Route subclass that could override matching or dispatch."""

    route = _RouteSubclass("/docs", _genuine_docs_endpoint(), methods=["GET"], name="swagger_ui_html")
    app = _docs_free_app()
    app.router.routes.append(route)
    _assert_refuses_boot(app, "GET /docs", "non-APIRoute")
    assert ("get", "/docs") not in build_route_postures(app)


def test_an_included_router_shaped_leaf_without_an_original_router_refuses_boot() -> None:
    """Mutant killed: the walker silently dropping a malformed _IncludedRouter leaf."""

    class _IncludedRouter:
        original_router = None
        path = "/orphan-include"
        methods = {"GET"}

    from typing import cast

    from starlette.routing import BaseRoute

    app = harness_app()
    app.router.routes.append(cast(BaseRoute, _IncludedRouter()))
    _assert_refuses_boot(app, "GET /orphan-include", "non-APIRoute")


def test_a_bare_route_with_a_non_string_path_refuses_boot() -> None:
    """Mutant killed: a route whose path is not a string is never framework-allowlisted."""
    import starlette.routing

    route = starlette.routing.Route("/mutated-path", _bare_endpoint, methods=["GET"])
    vars(route)["path"] = None
    app = harness_app()
    app.router.routes.append(route)
    _assert_refuses_boot(app, "GET None", "non-APIRoute")
    assert ("get", None) not in build_route_postures(app)


def test_route_entries_ignores_a_route_without_a_string_path() -> None:
    """Mutant killed: route_entries yielding a method entry for a non-string path."""
    import starlette.routing

    from crawlutron_rest.api.route_walk import route_entries

    route = starlette.routing.Route("/mutated", _bare_endpoint, methods=["GET"])
    vars(route)["path"] = None
    assert list(route_entries(route)) == []


def test_an_api_route_with_no_http_methods_refuses_boot() -> None:
    """Mutant killed: an APIRoute stripped of methods must refuse with its no-method verdict."""
    from fastapi.routing import APIRoute

    route = APIRoute("/methodless-api", _bare_endpoint)
    route.methods = set()
    app = harness_app()
    app.router.routes.append(route)
    _assert_refuses_boot(app, "/methodless-api", "APIRoute has no HTTP methods")


def test_a_genuine_docs_endpoint_mounted_as_post_refuses_boot() -> None:
    """Mutant killed: dropping the GET/HEAD method check admits a POST genuine handler."""
    app = harness_app()
    app.router.routes.append(_docs_spoof_route("POST", endpoint=_genuine_docs_endpoint()))
    _assert_refuses_boot(app, "POST /docs", "non-APIRoute")


@pytest.mark.parametrize("factory", _GUARDED_FACTORIES)
def test_a_genuine_docs_handler_inside_a_guarded_router_refuses_boot(factory: _Factory) -> None:
    """Mutant killed: dropping the app-level owner check admits docs under a guarded router."""
    router = factory()
    router.routes.append(_docs_spoof_route(endpoint=_genuine_docs_endpoint()))
    app = harness_app(router)
    _assert_refuses_boot(app, "GET /docs", "non-APIRoute")


def test_a_mount_under_a_public_router_refuses_wholesale() -> None:
    """Mutant killed: a Mount under PUBLIC is still wholesale-refused, never descended."""
    import starlette.routing

    sub = harness_app()

    @sub.get("/inner")
    async def inner() -> None:
        """A child route that no posture map may hide behind a Mount."""

    router = public_router()
    router.routes.append(starlette.routing.Mount("/mounted", app=sub))
    app = _docs_free_app(router)
    _assert_refuses_boot(app, "Mount /mounted", "non-APIRoute")
    assert not any(path.startswith("/mounted") for _method, path in build_route_postures(app))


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
    """A Mount is refused wholesale: never descended, its child routes cannot hide."""
    sub = harness_app()

    @sub.get("/sub")
    async def sub_route() -> None:
        """A route body with no behavior; the mount is the subject."""

    app = harness_app()
    app.mount("/sub", sub)
    _assert_refuses_boot(app, "Mount /sub", "non-APIRoute")
