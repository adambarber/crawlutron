"""Every mounted route must be governed: a guard that refuses a credential-free caller,
a handler that refuses or really authenticates, or a ratified table row. A guard that
resolves the anonymous identity or only meters governs nothing on its own.
"""

from __future__ import annotations

import itertools
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from types import CodeType, SimpleNamespace

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.params import Depends as DependsParameter
from fastapi.routing import APIRoute

from crawlutron.models.caller_identity import CallerIdentity
from crawlutron_rest.api.caller_auth import get_caller_identity
from crawlutron_rest.api.route_layer import (
    ANONYMOUS_METERED,
    ANONYMOUS_RESOLVING_GUARDS,
    CREDENTIAL_REFUSING_GUARDS,
    HANDLER_REFUSAL_ROUTES,
    LAYER_EXEMPT_RATCHET,
    LAYER_GUARDS,
    METER_ONLY_GUARDS,
    admin_guarded_router,
    guard_admin_request,
    guard_request,
    guarded_router,
    operator_guard,
)
from tests._app_harnesses import harness_app
from tests._async_harnesses import serve
from tests.invariants._route_layer_helpers import (
    _IDENTITY_DOOR,
    _calls_and_awaits_the_identity_door,
    _offender_module,
    _route_authenticates_in_handler,
    _route_is_governed,
)

#: Every declared (method, path) door: exempt, anonymous-metered, or handler-refused.
_DECLARED_DOORS: frozenset[tuple[str, str]] = frozenset(
    (row.method, row.path) for row in (*LAYER_EXEMPT_RATCHET, *ANONYMOUS_METERED)
) | frozenset((row.method, row.path) for row in HANDLER_REFUSAL_ROUTES)

#: A test-owned endpoint is harness pollution, not the app's served surface.
_TESTS_ROOT = Path(__file__).resolve().parents[1]


def _route_is_declared_exempt(route: APIRoute) -> bool:
    """Whether the route is a ratified layer-exempt door, not an offender."""
    return any((method.lower(), route.path) in _DECLARED_DOORS for method in (route.methods or ()))


def _mounted_guard_names(router: APIRouter) -> set[str]:
    """The names of the guard dependencies a router factory mounts."""
    names: set[str] = set()
    for dep in router.dependencies:
        guard = dep.dependency
        assert guard is not None, "a router dependency with no callable cannot be a guard"
        names.add(guard.__name__)
    return names


def _mounted_api_routes(app: FastAPI) -> list[APIRoute]:
    """Every APIRoute served by a mounted router, descending into included routers.

    Reads the served surface from ``app`` instead of a hand-typed tuple.
    """
    routes: list[APIRoute] = []

    def walk(route_list: Sequence[object]) -> None:
        for route in route_list:
            if type(route).__name__ == "_IncludedRouter":
                inner = getattr(route, "original_router", None)
                if inner is not None:
                    walk(getattr(inner, "routes", ()))
                continue
            if isinstance(route, APIRoute):
                routes.append(route)

    walk(app.router.routes)
    return routes


def _lives_in_tests(route: APIRoute) -> bool:
    """Whether the endpoint's own source file sits under this suite."""
    return _TESTS_ROOT in Path(route.endpoint.__code__.co_filename).resolve().parents


def _unguarded_routes(app: FastAPI, *, surface_only: bool = False) -> list[tuple[str, int, str]]:
    """Mounted routes outside the governing layer, handler auth, and the declared tables.

    Each offender names its own file:line; default closed, never skipped. ``surface_only``
    drops test-owned endpoints, which a harness may mount onto a shared app.
    """
    offenders: list[tuple[str, int, str]] = []
    for route in _mounted_api_routes(app):
        if surface_only and _lives_in_tests(route):
            continue
        if _route_is_governed(route):
            continue
        if _route_authenticates_in_handler(route):
            continue
        if _route_is_declared_exempt(route):
            continue
        offenders.append((_offender_module(route), route.endpoint.__code__.co_firstlineno, route.path))
    return offenders


async def _awaits_the_door(request: Request) -> Response:
    """A synthetic handler whose one governance act is awaiting the identity door."""
    await get_caller_identity(request)
    return Response(status_code=204)


async def _reads_its_caller_parameter(caller: CallerIdentity) -> Response:
    """Loads the resolved identity parameter -- the meter's verdict is not in it."""
    return Response(content=type(caller).__name__, status_code=204)


async def _ignores_the_caller(request: Request) -> Response:
    """A synthetic handler that never looks at who called."""
    return Response(status_code=204)


async def _reads_the_gate_verdict(request: Request) -> Response:
    """A synthetic handler that acts on the meter's verdict, as /metrics does."""
    return Response(content=str(getattr(request.state, "caller", False)))


class _PolicyShaped:
    """A stand-in carrying a ``caller`` attribute that is not the request's state."""

    caller = True


_POLICY = _PolicyShaped()

#: A stand-in whose nested attribute chain also ends in ``caller``.
_NESTED = SimpleNamespace(meta=SimpleNamespace(caller=True))


async def _reads_a_caller_key_from_a_mapping() -> Response:
    """A mapping key spelled "caller" is a name, not the meter's verdict."""
    gate: dict[str, bool] = {"caller": True}
    return Response(content=str(gate["caller"]), status_code=204)


async def _reads_a_caller_attribute_off_an_object() -> Response:
    """``policy.caller`` proves an attribute name, not that the verdict was read."""
    return Response(content=str(_POLICY.caller), status_code=204)


async def _reads_a_nested_caller_attribute() -> Response:
    """``policy.meta.caller`` reads an attribute, but not off ``request.state``."""
    return Response(content=str(_NESTED.meta.caller), status_code=204)


async def _reads_the_state_caller_directly(request: Request) -> Response:
    """``request.state.caller`` is the meter's verdict: the one allowed receiver."""
    return Response(content=str(request.state.caller), status_code=204)


async def _names_the_door_without_awaiting_it(request: Request) -> Response:
    """A synthetic handler that names the identity door and never calls it."""
    return Response(content=get_caller_identity.__name__, status_code=204)


async def _calls_the_door_without_awaiting_it(request: Request) -> Response:
    """A synthetic handler that calls the identity door and drops the pending coroutine."""
    dropped = get_caller_identity(request)
    return Response(content=type(dropped).__name__, status_code=204)


async def _nothing() -> None:
    """The unrelated coroutine the widened window would mistake for the door's await."""


async def _drops_the_door_then_awaits_another_coroutine(request: Request) -> Response:
    """Discards the door's coroutine, then awaits a no-arg one: the widened-window shape."""
    dropped = get_caller_identity(request)
    await _nothing()
    return Response(content=type(dropped).__name__, status_code=204)


_DEAD_BRANCH_SOURCE = (
    "async def endpoint(request):\n"
    "    if False:\n"
    "        await get_caller_identity(request)\n"
    "    return 204\n"
)


def _dead_branch_code() -> CodeType:
    """The compiled body of a handler whose only identity call sits in dead code."""
    module = compile(_DEAD_BRANCH_SOURCE, "<dead-branch>", "exec")
    return next(const for const in module.co_consts if isinstance(const, CodeType))


def _ghost_app(
    dependencies: Sequence[DependsParameter],
    endpoint: Callable[..., Awaitable[Response]],
) -> FastAPI:
    """A synthetic app mounting one route no table declares."""
    router = APIRouter(dependencies=list(dependencies))
    router.add_api_route("/v1/ghost", endpoint, methods=["GET"])
    return harness_app(router)


def _named(endpoint: Callable[..., object]) -> tuple[str, int, str]:
    """The offender tuple the walk must emit for a synthetic handler."""
    return ("tests/invariants/test_route_layer.py", endpoint.__code__.co_firstlineno, "/v1/ghost")


def _probe_route(router: APIRouter) -> APIRoute:
    """The single route a probe router carries, proven an ``APIRoute``."""

    async def _probe() -> None:
        """A route body with nothing to govern."""

    router.add_api_route("/probe", _probe, methods=["GET"])
    route = router.routes[0]
    assert isinstance(route, APIRoute)
    return route


def test_the_offender_module_names_the_endpoint_source_file():
    """A defect report names the real file: repo-relative inside, whole when foreign."""
    route = _probe_route(APIRouter())
    assert _offender_module(route) == "tests/invariants/test_route_layer.py"
    route.endpoint.__code__ = route.endpoint.__code__.replace(co_filename="/srv/app/crawlutron/api/probe.py")
    assert _offender_module(route) == "/srv/app/crawlutron/api/probe.py"


def test_every_mounted_route_is_guarded_or_handler_authenticated():
    """Every mounted door is governed; /mcp (handler-auth) is now walked (#1033).

    The old walk read ROUTER_MODULES only and never saw the MCP door.
    """
    from tests._app_factory import service_app

    app = service_app()
    walked = _mounted_api_routes(app)
    assert any(route.path == "/mcp" for route in walked), "the walk no longer covers the mounted MCP door"
    offenders = _unguarded_routes(app, surface_only=True)
    assert not offenders, (
        "mounted routes outside the auth+metering layer, handler authentication, "
        "and the declared tables: " + "; ".join(f"{mod}:{line} {path}" for mod, line, path in offenders)
    )


def test_an_undeclared_route_is_named_with_its_own_file_and_line():
    """A mounted door outside every governed set reds, named at its definition."""
    declared = {(row.method, row.path) for row in (*LAYER_EXEMPT_RATCHET, *ANONYMOUS_METERED)}
    assert ("get", "/v1/ghost") not in declared
    assert _unguarded_routes(_ghost_app([], _ignores_the_caller)) == [_named(_ignores_the_caller)]


def test_a_meter_only_guard_alone_does_not_govern_a_route():
    """``operator_guard`` refuses no anonymous caller, so a guarded-by-it-only route is ungoverned."""
    app = _ghost_app([Depends(operator_guard)], _ignores_the_caller)
    assert _unguarded_routes(app) == [_named(_ignores_the_caller)]


def test_a_meter_only_guard_governs_where_its_verdict_is_read():
    """The meter gate is a meter; a handler acting on its verdict is the governed shape."""
    app = _ghost_app([Depends(operator_guard)], _reads_the_gate_verdict)
    assert _unguarded_routes(app) == []


def test_the_caller_parameter_is_not_the_meters_verdict():
    """A handler loading its own ``caller`` parameter never read ``request.state.caller``."""
    app = _ghost_app([Depends(operator_guard)], _reads_its_caller_parameter)
    assert _unguarded_routes(app) == [_named(_reads_its_caller_parameter)]


async def test_the_anonymous_resolving_guard_alone_does_not_govern_a_route():
    """A 204 ghost behind ``guard_request`` is named: the guard resolves, it does not refuse."""
    app = _ghost_app([Depends(guard_request)], _ignores_the_caller)
    assert _unguarded_routes(app) == [_named(_ignores_the_caller)]
    async with serve(app) as client:
        response = await client.get("/v1/ghost")
    assert response.status_code == 204, response.text


async def test_a_refusing_guard_governs_without_the_handler_reading_the_caller():
    """A guard that refuses a credential-free caller is enough on its own: 401, never 204."""
    app = _ghost_app([Depends(guard_admin_request)], _ignores_the_caller)
    assert _unguarded_routes(app) == []
    async with serve(app) as client:
        response = await client.get("/v1/ghost")
    assert response.status_code == 401, response.text


def test_a_dead_branch_keeps_its_name_but_not_its_instructions():
    """``co_names`` lists a dead branch's identity call; the instruction walk does not."""
    code = _dead_branch_code()
    assert _IDENTITY_DOOR in code.co_names
    assert not _calls_and_awaits_the_identity_door(code)


def test_a_reference_without_a_call_does_not_authenticate():
    """Naming the door authenticates nobody: only a live await is auth."""
    app = _ghost_app([], _names_the_door_without_awaiting_it)
    assert _unguarded_routes(app) == [_named(_names_the_door_without_awaiting_it)]


def test_awaiting_the_door_is_the_whole_governance_of_an_unguarded_route():
    """A resolved identity in the handler governs; drop the await and the walk names it."""
    app = _ghost_app([], _awaits_the_door)
    assert _unguarded_routes(app) == []


def test_calling_the_door_without_awaiting_it_does_not_authenticate():
    """A discarded coroutine never runs, so a bare call is not authentication either."""
    app = _ghost_app([], _calls_the_door_without_awaiting_it)
    assert _unguarded_routes(app) == [_named(_calls_the_door_without_awaiting_it)]


def test_awaiting_a_neighbour_coroutine_is_not_awaiting_the_door():
    """The await must belong to the door's own call, not to the next coroutine in reach."""
    code = _drops_the_door_then_awaits_another_coroutine.__code__
    assert not _calls_and_awaits_the_identity_door(code)
    app = _ghost_app([], _drops_the_door_then_awaits_another_coroutine)
    assert _unguarded_routes(app) == [_named(_drops_the_door_then_awaits_another_coroutine)]


def test_each_router_factory_mounts_only_its_banded_guard():
    """The default router mounts the resolving guard; the admin router the refusing one."""
    assert _mounted_guard_names(guarded_router()) == set(ANONYMOUS_RESOLVING_GUARDS)
    assert _mounted_guard_names(admin_guarded_router()) == set(CREDENTIAL_REFUSING_GUARDS)


def test_a_mapping_key_named_caller_is_not_the_meters_verdict():
    """A ``{"caller": ...}`` read spells the name but never touches ``request.state``."""
    app = _ghost_app([Depends(operator_guard)], _reads_a_caller_key_from_a_mapping)
    assert _unguarded_routes(app) == [_named(_reads_a_caller_key_from_a_mapping)]


def test_a_caller_attribute_off_another_object_is_not_the_meters_verdict():
    """``policy.caller`` is a different object's attribute, not the meter's verdict."""
    app = _ghost_app([Depends(operator_guard)], _reads_a_caller_attribute_off_an_object)
    assert _unguarded_routes(app) == [_named(_reads_a_caller_attribute_off_an_object)]


def test_a_nested_attribute_named_caller_is_not_the_meters_verdict():
    """An attribute chain ending in ``caller`` is still not the ``state`` namespace."""
    app = _ghost_app([Depends(operator_guard)], _reads_a_nested_caller_attribute)
    assert _unguarded_routes(app) == [_named(_reads_a_nested_caller_attribute)]


def test_the_state_namespace_is_the_one_allowed_caller_receiver():
    """``request.state.caller`` is the real shape: the walk must keep calling it governed."""
    app = _ghost_app([Depends(operator_guard)], _reads_the_state_caller_directly)
    assert _unguarded_routes(app) == []


def test_the_layer_guards_partition_by_what_they_do_to_a_credential_free_caller():
    """Every layer guard is exactly one of refusing, anonymous-resolving, or meter-only."""
    bands = (CREDENTIAL_REFUSING_GUARDS, ANONYMOUS_RESOLVING_GUARDS, METER_ONLY_GUARDS)
    assert all(bands), "each band must name the guard(s) it classifies"
    assert frozenset().union(*bands) == LAYER_GUARDS, "a layer guard escapes the partition"
    for left, right in itertools.combinations(bands, 2):
        assert not left & right, f"a guard cannot be both {sorted(left)} and {sorted(right)}"
