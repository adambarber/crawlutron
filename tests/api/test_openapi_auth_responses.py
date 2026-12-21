"""The served OpenAPI declares the refusals each route can actually raise.

A wrong key is refused everywhere (401); a spent quota only where the route
spends one (429). The roster is the mounted routers, never a hand-kept list.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

import pytest
from fastapi import APIRouter, Depends, Request, WebSocket
from fastapi.routing import APIRoute

from crawlutron_rest.api.caller_auth import get_caller_identity
from crawlutron_rest.api.route_layer import (
    ANONYMOUS_RESOLVING_GUARDS,
    CREDENTIAL_REFUSING_GUARDS,
    LAYER_EXEMPT_RATCHET,
    LAYER_GUARDS,
    METER_ONLY_GUARDS,
    guard_request,
    operator_guard,
)
from tests._app_factory import service_app
from tests.invariants._route_layer_helpers import _mounted_router_copies, _route_authenticates_in_handler

#: The layer guards that answer a presented bad key with 401, split out of the layer's
#: own roster: both the refusing guard and the anonymous-resolving one verify a key.
_AUTH_GUARDS = CREDENTIAL_REFUSING_GUARDS | ANONYMOUS_RESOLVING_GUARDS

#: The guard planes a mount can serve: two that refuse 401 and two that do not.
_LAYER_AUTH = "layer-auth"
_OPERATOR = "operator"
_EXEMPT = "exempt"
_HANDLER_AUTH = "handler-auth"
_CLASSES = frozenset({_LAYER_AUTH, _OPERATOR, _EXEMPT, _HANDLER_AUTH})
_REQUIRES_401 = frozenset({_LAYER_AUTH, _HANDLER_AUTH})

#: The ratified anonymous doors, as (method, path).
_EXEMPT_OPS = frozenset((row.method.lower(), row.path) for row in LAYER_EXEMPT_RATCHET)

#: The routes that spend caller quota; the admit() in their path is what refuses.
_QUOTA_ROUTES = frozenset(
    {
        ("post", "/v1/crawl"),
        ("post", "/v1/jobs"),
        ("post", "/v1/map"),
        ("post", "/v1/render"),
        ("post", "/v1/search"),
    }
)

#: A 429 that is not a caller quota: the caller's watch-count cap.
_WATCH_LIMIT_ROUTE = ("post", "/v1/watches")

#: A 429 that is not a caller quota: the robots arm of admit() spends one
#: admission slot, so an exhausted quota is refused there too.
_ADMIT_ROBOTS_ROUTE = ("post", "/v1/admit")

#: The robots arm of GET /v1/explain inherits the same admission-slot spend.
_EXPLAIN_ROBOTS_ROUTE = ("get", "/v1/explain")


def _ops_of(route: APIRoute) -> set[tuple[str, str]]:
    """Every (method, path) an ``APIRoute`` serves, lowercase method."""
    return {(method.lower(), route.path) for method in route.methods or ()}


def _route_class(route: APIRoute) -> str | None:
    """The one guard plane a route serves; ``None`` is ungoverned or mixed."""
    guards = {
        dep.call.__name__ for dep in route.dependant.dependencies if dep.call is not None
    } & LAYER_GUARDS
    if guards:
        if guards == METER_ONLY_GUARDS:
            return _OPERATOR
        return _LAYER_AUTH if guards <= _AUTH_GUARDS else None
    ops = _ops_of(route)
    if ops and ops <= _EXEMPT_OPS:
        return _EXEMPT
    return _HANDLER_AUTH if _route_authenticates_in_handler(route) else None


def _mount_classes(router: object) -> dict[str | None, int]:
    """Count the routes of each guard plane a mounted router object serves."""
    counts: dict[str | None, int] = {}
    for route in getattr(router, "routes", ()):
        if not isinstance(route, APIRoute):
            continue
        route_class = _route_class(route)
        counts[route_class] = counts.get(route_class, 0) + 1
    return counts


def _class_label(route_class: str | None) -> str:
    """A route class as it should read in an offence message."""
    return "ungoverned" if route_class is None else route_class


def _partition_offenders(mounts: Iterable[tuple[str, object]]) -> list[str]:
    """Mounted routers whose routes are not all in exactly one guard plane."""
    offenders: list[str] = []
    for module, router in mounts:
        classes = set(_mount_classes(router))
        if len(classes) != 1 or not classes <= _CLASSES:
            offenders.append(f"{module}: {sorted(_class_label(cls) for cls in classes)}")
    return offenders


def _401_required_ops(mounts: Iterable[tuple[str, object]]) -> dict[tuple[str, str], str]:
    """Every (method, path) that can refuse a wrong key, mapped to its mount."""
    required: dict[tuple[str, str], str] = {}
    for module, router in mounts:
        for route in getattr(router, "routes", ()):
            if isinstance(route, APIRoute) and _route_class(route) in _REQUIRES_401:
                for op in _ops_of(route):
                    required[op] = module
    return required


def _served_responses() -> dict[tuple[str, str], set[str]]:
    """Every served operation's declared status codes, read from the app's spec."""
    spec = service_app().openapi()
    return {
        (method, path): set(operation["responses"])
        for path, operations in spec["paths"].items()
        for method, operation in operations.items()
    }


def _auth_401_offenders(
    required: dict[tuple[str, str], str], responses: dict[tuple[str, str], set[str]], *, unearned: bool
) -> list[str]:
    if unearned:
        return [
            f"{method.upper()} {path}"
            for (method, path), codes in sorted(responses.items())
            if "401" in codes and (method, path) not in required
        ]
    return [
        f"{method.upper()} {path} ({module})"
        for (method, path), module in sorted(required.items())
        if "401" not in responses.get((method, path), set())
    ]


def _missing_401(required, responses):
    """The auth-required operations whose spec omits the 401 they can raise."""
    return _auth_401_offenders(required, responses, unearned=False)


def _unearned_401(required, responses):
    """The operations declaring a 401 they cannot raise."""
    return _auth_401_offenders(required, responses, unearned=True)


async def _planted_route() -> None:
    """A route body that names no identity door."""


async def _planted_websocket(websocket: WebSocket) -> None:
    """A non-HTTP door the guard-plane walk must skip, not classify."""
    await websocket.close()


async def _planted_handler_auth(request: Request) -> None:
    """A route body that authenticates by calling the identity door itself."""
    await get_caller_identity(request)


def _planted_router(guard: Callable[..., object] | None) -> APIRouter:
    """A router carrying ``guard`` at mount level, with one plainly named route."""
    dependencies = [Depends(guard)] if guard is not None else []
    router = APIRouter(dependencies=dependencies)
    router.add_api_route("/planted", _planted_route, methods=["POST"])
    return router


def test_the_guard_split_covers_the_declared_layer_guards():
    """A guard added to the layer must join the auth split or fail this pin."""
    assert _AUTH_GUARDS | METER_ONLY_GUARDS == LAYER_GUARDS


def test_every_mounted_router_serves_exactly_one_guard_plane():
    """Every mount is all-in on one plane; a mixed or foreign mount is named."""
    mounts = _mounted_router_copies()
    assert mounts, "the mount walk found no routers; the roster would be empty"
    offenders = _partition_offenders(mounts)
    assert not offenders, "mounted routers outside exactly one guard plane: " + "; ".join(offenders)


@pytest.mark.asyncio
async def test_every_auth_required_operation_declares_401(async_client):
    """Every operation that can refuse a wrong key documents the 401 it earns."""
    responses = _served_responses()
    required = _401_required_ops(_mounted_router_copies())
    assert required, "the auth-required operation walk is empty"
    missing = _missing_401(required, responses)
    unearned = _unearned_401(required, responses)
    assert not missing, "auth-required operations omitting their 401: " + "; ".join(missing)
    assert not unearned, "operations declaring a 401 they cannot raise: " + "; ".join(unearned)


@pytest.mark.asyncio
async def test_only_quota_spending_routes_declare_429(async_client):
    """A 429 is declared exactly where the route can spend a quota.

    Declaring it on a read-only route would promise a refusal the route
    cannot make; omitting it on a spending route would hide one.
    """
    responses = _served_responses()
    declared = {op for op, codes in responses.items() if "429" in codes}
    assert declared == _QUOTA_ROUTES | {
        _WATCH_LIMIT_ROUTE,
        _ADMIT_ROBOTS_ROUTE,
        _EXPLAIN_ROBOTS_ROUTE,
    }


async def test_rotate_route_declares_its_wire_shape(async_client):
    """The OpenAPI contract pins an empty rotate body and a generated secret."""
    spec = service_app().openapi()
    op = spec["paths"]["/v1/keys/{key_id}/rotate"]["post"]
    assert "404" in op["responses"]
    assert "422" in op["responses"]
    ref = op["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    body = spec["components"]["schemas"][ref.rsplit("/", 1)[-1]]
    assert body["properties"] == {}
    assert body["additionalProperties"] is False
    response = op["responses"]["200"]["content"]["application/json"]["schema"]
    result = spec["components"]["schemas"][response["$ref"].rsplit("/", 1)[-1]]
    assert set(result["properties"]) == {"status", "key_id", "secret"}


def test_a_planted_guarded_router_without_401_is_named():
    """Kills the mutant that adds a guarded router whose 401 declaration is missing.

    The retired five-module list never walked this mount, so it passes there.
    """
    asserted = _401_required_ops([("planted_router", _planted_router(guard_request))])
    assert asserted == {("post", "/planted"): "planted_router"}
    assert _missing_401(asserted, {}) == ["POST /planted (planted_router)"]


def test_a_route_outside_the_auth_planes_cannot_declare_401():
    """Kills the mutant that documents 401 on an operator-only or exempt route."""
    asserted = _401_required_ops([("operator_router", _planted_router(operator_guard))])
    assert not asserted
    responses = {("post", "/planted"): {"200", "401"}}
    assert _unearned_401(asserted, responses) == ["POST /planted"]


def test_a_mount_mixing_guard_planes_is_named():
    """Kills the mutant that joins an operator-only route and an auth route on one mount."""
    mixed = APIRouter()
    mixed.add_api_route("/planted", _planted_route, methods=["POST"], dependencies=[Depends(guard_request)])
    mixed.add_api_route("/planted", _planted_route, methods=["GET"], dependencies=[Depends(operator_guard)])
    assert set(_mount_classes(mixed)) == {_LAYER_AUTH, _OPERATOR}
    assert _partition_offenders([("mixed_router", mixed)]) == ["mixed_router: ['layer-auth', 'operator']"]


def test_an_ungoverned_unexempt_mount_is_named():
    """Kills the mutant that mounts a route with no guard, exemption, or handler auth."""
    open_router = APIRouter()
    open_router.add_api_route("/planted", _planted_route, methods=["POST"])
    open_router.add_websocket_route("/planted-ws", _planted_websocket)
    assert _mount_classes(open_router) == {None: 1}
    assert _partition_offenders([("open_router", open_router)]) == ["open_router: ['ungoverned']"]


def test_a_handler_authenticated_mount_needs_no_dependency_guard():
    """Kills the mutant that classifies handler auth as ungoverned, or exempts it."""
    hand_rolled = APIRouter()
    hand_rolled.add_api_route("/planted", _planted_handler_auth, methods=["POST"])
    assert _mount_classes(hand_rolled) == {_HANDLER_AUTH: 1}
    asserted = _401_required_ops([("hand_rolled", hand_rolled)])
    assert asserted == {("post", "/planted"): "hand_rolled"}
    assert _missing_401(asserted, {}) == ["POST /planted (hand_rolled)"]
