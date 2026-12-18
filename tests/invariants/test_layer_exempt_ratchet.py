"""The layer-exempt ratchet (#664): opting out is an explicit, gate-asserted act.

The pinned row list moves DOWN only; adding a row is RED until the owner
accepts the same-commit justification.
"""

from __future__ import annotations

import re

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute
from httpx import AsyncClient

import crawlutron_rest.api.exempt_route_boot as _boot_module
import crawlutron_rest.api.route_layer as _route_layer_module
from crawlutron.service.store_shutdown import close_app_stores
from crawlutron_rest.api.route_layer import (
    ANONYMOUS_METERED,
    HANDLER_REFUSAL_ROUTES,
    LAYER_EXEMPT_RATCHET,
    ExemptRow,
    guard_admin_request,
    operator_guard,
)
from tests._app_factory import fresh_app, serve_fresh_app
from tests.invariants._anonymous_walk import (
    _BEHIND_REFUSING_GUARD,
    _NOT_SERVED,
    _anonymous_claim_offenders,
    _anonymous_overlap_offenders,
    _guarded_keys,
    _head_folded,
    _meter_only_keys,
    _refusing_guarded_keys,
    _served_routes,
    _walk_served,
)
from tests.invariants._route_layer_helpers import (
    _anonymous_offenders as _anonymous_refusals,
)
from tests.invariants._route_layer_helpers import (
    _anonymous_verdict,
    _offender_module,
    _route_carries_refusing_guard,
    _route_meter_only,
)


async def _refuse_boot(monkeypatch: pytest.MonkeyPatch) -> RuntimeError:
    """Boot under the applied monkeypatch expecting a refusal; close what it opened."""
    built: list[FastAPI] = []
    validate = _boot_module.validate_exempt_routes

    def _capture(app: FastAPI) -> None:
        built.append(app)
        validate(app)

    monkeypatch.setattr(_boot_module, "validate_exempt_routes", _capture)
    with pytest.raises(RuntimeError) as exc_info:
        fresh_app()
    for app in built:
        await close_app_stores(app)
    return exc_info.value


async def _declare_exempt_row_and_boot(monkeypatch: pytest.MonkeyPatch, row: ExemptRow) -> RuntimeError:
    """Boot with `row` added to the ratchet and close the stores the refusal opened."""
    monkeypatch.setattr(
        _route_layer_module,
        "LAYER_EXEMPT_RATCHET",
        LAYER_EXEMPT_RATCHET + (row,),
    )
    return await _refuse_boot(monkeypatch)


async def _declare_exempt_row_and_accept(monkeypatch: pytest.MonkeyPatch, row: ExemptRow) -> None:
    """Boot with `row` added and no condition: the boot must accept it, not refuse."""
    monkeypatch.setattr(
        _route_layer_module,
        "LAYER_EXEMPT_RATCHET",
        LAYER_EXEMPT_RATCHET + (row,),
    )
    built: list[FastAPI] = []
    validate = _boot_module.validate_exempt_routes

    def _capture(app: FastAPI) -> None:
        built.append(app)
        validate(app)

    monkeypatch.setattr(_boot_module, "validate_exempt_routes", _capture)
    try:
        fresh_app()
    finally:
        for app in built:
            await close_app_stores(app)


def _route_key(row: ExemptRow) -> tuple[str, str]:
    """The (method, path) a row names; the condition half is never discarded."""
    return row.method, row.path


def test_exempt_rows_match_real_routes():
    """A stale exemption row (renamed or deleted route) fails the gate."""
    routes = _guarded_keys() | _served_routes()
    for row in LAYER_EXEMPT_RATCHET:
        key = (row.method, row.path.partition(":")[0])
        assert key in routes, f"exempt row {key} no longer matches a served route"


def test_exempt_ratchet_never_increases():
    """The pinned literal only moves down, in the commit that earns it."""
    assert len(LAYER_EXEMPT_RATCHET) == 5, (
        "LAYER_EXEMPT_RATCHET is pinned at 5; adding a row demands the owner "
        "accept the row's justification in the same commit and lower/raise this "
        "literal deliberately -- an uncommented bump is the evasion this test exists for"
    )


def test_every_served_route_is_guarded_or_exempt():
    """The converse: nothing the app serves escapes the layer silently -- served - guarded - every declared
    table must be empty. The #664 PENDING table was sealed at zero (#668): every previously-pending surface
    meters through the anonymous bucket, and the doors it cannot meter refuse in their own handler (#1857).
    """
    guarded = _guarded_keys()
    exempt = {_route_key(row) for row in LAYER_EXEMPT_RATCHET}
    anonymous = {(row.method, row.path) for row in ANONYMOUS_METERED}
    refused = {(row.method, row.path) for row in HANDLER_REFUSAL_ROUTES}
    # Defensive rewrite: framework HEAD routes fold onto GET here, so a HEAD key
    # can only come from the framework docs routes this table never serves.
    served = _head_folded(_served_routes())
    ungoverned = []
    for method, path in sorted(served - guarded - exempt - anonymous - refused):
        for route in _routes_with_key((method, path)):
            ungoverned.append(f"{route}:{method.upper()} {path}")
    assert not ungoverned, (
        "served routes outside the auth+metering layer, handler refusal, and the declared "
        "tables (land its metering; a new unmetered surface needs an owner-reviewed row): "
        + ", ".join(ungoverned)
    )


def test_a_head_key_folds_onto_its_get_sibling():
    """The fold rewrites a HEAD key to GET; the tables declare GET only."""
    assert _head_folded({("head", "/x")}) == {("get", "/x")}


def test_anonymous_ratchet_never_increases():
    """The pinned literal moves only in the commit that earns it -- a scope-completion move authorized in the
    commit body, not a budget raise.
    """
    assert len(ANONYMOUS_METERED) == 25, (
        "ANONYMOUS_METERED is pinned at 25; adding a row demands the metering "
        "landed in the same commit and this literal lowered/raised deliberately"
    )


def test_anonymous_rows_carry_a_justification():
    """A metered-surface declaration without a stated reason is not an explicit act."""
    for row in ANONYMOUS_METERED:
        assert isinstance(row, ExemptRow) and len(row.reason) > 20, f"row {row} lacks a real justification"


def test_a_stale_anonymous_row_is_named_with_its_contradiction():
    """A row for a path the app no longer serves reds; it is never silently subtracted."""
    stale = ExemptRow("get", "/v1/no-such-door", "a door nothing mounts, planted to prove the claim walk")
    assert _anonymous_claim_offenders((stale,)) == [(("get", "/v1/no-such-door"), _NOT_SERVED)]


async def test_a_live_anonymous_row_stays_quiet_in_both_halves(async_client: AsyncClient):
    """The declared row the app really answers anonymously reds neither half."""
    signed = ExemptRow("get", "/redoc", "a declared row, planted to prove the walk distinguishes")
    assert _anonymous_claim_offenders((signed,)) == []
    assert await _anonymous_refusals(async_client, (("get", "/redoc"),)) == []


async def _noop() -> None:
    """A route body with no behavior; the guards are the subject."""


async def test_a_meter_only_door_is_anonymous_in_both_halves(async_client: AsyncClient):
    """The meter gate refuses nobody, so it contradicts no anonymous claim and answers 200."""
    metered = ExemptRow("get", "/metrics", "the meter-gated door, planted to prove the refusal half")
    assert _anonymous_claim_offenders((metered,)) == []
    assert _anonymous_overlap_offenders((metered,)) == set()
    assert ("get", "/metrics") in _guarded_keys() - _refusing_guarded_keys(), (
        "the narrowing is load-bearing only while the meter read still counts as governed"
    )
    assert await _anonymous_refusals(async_client, (("get", "/metrics"),)) == []


def test_a_meter_only_guard_beside_a_refusing_guard_is_not_meter_only():
    """A mixed-plane door is decided by its refusing guard: the meter never makes it anonymous."""
    router = APIRouter(dependencies=[Depends(operator_guard), Depends(guard_admin_request)])
    router.add_api_route("/mixed", _noop, methods=["GET"])
    (route,) = [candidate for candidate in router.routes if isinstance(candidate, APIRoute)]
    assert _route_carries_refusing_guard(route)
    assert not _route_meter_only(route)


async def test_an_anonymous_row_on_a_refusing_door_reds_the_walk_and_the_live_call(
    async_client: AsyncClient,
):
    """A door that refuses anonymous callers cannot be declared anonymous: both halves red."""
    claim = ExemptRow("get", "/v1/keys", "an admin-guarded door planted to prove the claim walk")
    key = ("get", "/v1/keys")
    assert _anonymous_claim_offenders((claim,)) == [(key, _BEHIND_REFUSING_GUARD)]
    assert _anonymous_overlap_offenders((claim,)) == {key}
    assert await _anonymous_refusals(async_client, (key,)) == [
        (key, "refused the credential-free caller (401)")
    ]


async def test_a_door_behind_the_resolving_guard_is_anonymous():
    """``guard_request`` resolves the anonymous identity, so it contradicts no anonymous row."""
    claim = ExemptRow("post", "/v1/crawl", "the resolving-guard door, planted to prove the refusal test")
    assert _anonymous_claim_offenders((claim,)) == []


async def test_every_declared_refusal_row_refuses_an_anonymous_caller(async_client: AsyncClient):
    """A refusal row is a promise: the door answers a credential-free caller with 401/403."""
    for row in HANDLER_REFUSAL_ROUTES:
        response = await async_client.request(row.method.upper(), row.path)
        assert _anonymous_verdict(response.status_code) == (
            f"refused the credential-free caller ({response.status_code})"
        ), f"{row.method.upper()} {row.path} answered {response.status_code} instead of refusing"


async def test_the_anonymous_verdict_bands_are_distinct(async_client: AsyncClient):
    """Refusal, failure and an answered door are three verdicts; 5xx is never "anonymous"."""
    refused = await async_client.get("/v1/jobs")
    metered = await async_client.get("/metrics")
    assert _anonymous_verdict(refused.status_code) == "refused the credential-free caller (401)"
    assert _anonymous_verdict(metered.status_code) is None
    assert _anonymous_verdict(500) == "failed with 500 instead of answering the caller"
    assert _anonymous_verdict(503) != _anonymous_verdict(401), (
        "a broken door and a refusal must not band together"
    )


async def test_a_5xx_door_is_broken_never_anonymous():
    """A failing door contradicts an anonymous claim as broken, not as an answer."""
    from fastapi import APIRouter, Response
    from httpx import ASGITransport, AsyncClient

    from tests._app_harnesses import harness_app

    async def _explodes() -> Response:
        raise RuntimeError("the planted failure")

    router = APIRouter()
    router.add_api_route("/v1/ghost", _explodes, methods=["GET"])
    transport = ASGITransport(app=harness_app(router), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        offenders = await _anonymous_refusals(client, (("get", "/v1/ghost"),))
    assert offenders == [(("get", "/v1/ghost"), "failed with 500 instead of answering the caller")]


async def test_every_declared_anonymous_door_answers_an_anonymous_caller(async_client: AsyncClient):
    """A row is a product promise the router and the wire can both contradict (#1857)."""
    assert not _anonymous_overlap_offenders(ANONYMOUS_METERED), (
        "an anonymous row sits behind a credential-refusing guard: a door cannot both "
        "answer anonymous callers and refuse them"
    )
    assert _anonymous_claim_offenders(ANONYMOUS_METERED) == [], (
        "an anonymous row names a door the router does not serve or a refusing guard "
        "now protects: the live 404/405 walk below cannot see a renamed route"
    )
    columns = tuple((row.method, row.path) for row in ANONYMOUS_METERED)
    assert await _anonymous_refusals(async_client, columns) == []


def test_every_meter_only_guarded_route_is_declared_anonymous_or_refusing():
    """A meter-only guard refuses nobody, so every door behind one is declared anonymous or refusing.

    An undeclared one is the vocabulary gap a new meter-only guard would reopen.
    """
    declared = {(row.method, row.path) for row in ANONYMOUS_METERED}
    refused = {(row.method, row.path) for row in HANDLER_REFUSAL_ROUTES}
    undeclared = _head_folded(_meter_only_keys()) - declared - refused
    assert not undeclared, (
        "a meter-only guard never refuses, so its door must be declared: add it to "
        "ANONYMOUS_METERED, or to HANDLER_REFUSAL_ROUTES when the handler refuses: "
        + ", ".join(f"{method.upper()} {path}" for method, path in sorted(undeclared))
    )


def _routes_with_key(key: tuple[str, str]) -> list[str]:
    """The source file+line of every served route definition matching key."""
    hits: list[str] = []

    def collect(route: object) -> None:
        if not isinstance(route, APIRoute):
            path, methods = getattr(route, "path", None), getattr(route, "methods", None)
            if path == key[1] and methods and key[0] in {m.lower() for m in methods}:
                hits.append(repr(getattr(route, "endpoint", None)))
            return
        for method in route.methods or ():
            if (method.lower(), route.path) == key:
                hits.append(_offender_module(route))

    _walk_served(collect)
    return [h for h in hits if h and h != "None"]


def test_every_row_carries_a_justification():
    """An exemption without a stated reason is not an explicit act."""
    for row in LAYER_EXEMPT_RATCHET:
        assert isinstance(row, ExemptRow) and len(row.reason) > 20, f"row {row} lacks a real justification"


async def test_boot_refuses_a_declared_exempt_route_without_a_mounted_door(monkeypatch):
    """Fail closed: a declared exemption row with no mounted route keeps the app from booting."""
    bogus = ExemptRow(
        "get",
        "/v1/no-such-exempt-route",
        "a route nothing mounts, used to prove the boot guard",
    )
    exc = await _declare_exempt_row_and_boot(monkeypatch, bogus)
    assert "GET /v1/no-such-exempt-route" in str(exc)
    assert "no mounted route" in str(exc)


async def test_boot_refuses_exempt_row_behind_credential_refusing_guard(monkeypatch):
    """A row on a guard_admin_request-mounted path refuses boot naming the row and the refusing arm."""
    row = ExemptRow("get", "/v1/keys", "pinned by the guarded arm")
    exc = await _declare_exempt_row_and_boot(monkeypatch, row)
    text = str(exc)
    assert "GET /v1/keys" in text
    assert "credential-refusing guard" in text


async def test_boot_accepts_an_exempt_row_behind_the_resolving_guard(monkeypatch):
    """The resolving guard is not a refusal: a plain row on its door boots clean.

    This is the direction the partition exists for -- a blanket "every layer guard
    refuses" roster would refuse this row and turn a resolving door into a refusal.
    """
    row = ExemptRow("post", "/v1/admit", "pinned by the resolving arm")
    await _declare_exempt_row_and_accept(monkeypatch, row)


async def test_boot_detects_renamed_guard_by_function_identity(monkeypatch):
    """A renamed guard (wrong __name__) evades name-match but is caught by identity comparison."""
    monkeypatch.setattr(_route_layer_module.guard_admin_request, "__name__", "renamed_admin_guard")
    row = ExemptRow("get", "/v1/keys", "pinned by identity comparison")
    exc = await _declare_exempt_row_and_boot(monkeypatch, row)
    assert re.search(r"GET /v1/keys.*credential-refusing guard", str(exc))


async def test_declared_exempt_routes_are_credential_free():
    """Every declared exemption row answers without a caller credential."""
    async with serve_fresh_app() as (_, client):
        for row in LAYER_EXEMPT_RATCHET:
            path = row.path.partition(":")[0]
            if row.method == "post":
                response = await client.post(path, json={"url": "https://example.com/"})
            else:
                response = await client.get(path)
            assert response.status_code == 200, f"{row.method.upper()} {path}: {response.text}"


async def test_non_exempt_served_route_refuses_anonymous_callers():
    """Converse boundary: a served route outside the ratchet refuses anonymous callers."""
    async with serve_fresh_app() as (_, client):
        response = await client.post("/v1/keys")
    assert response.status_code == 401, response.text


async def test_boot_refuses_an_operator_condition_on_the_metrics_door(monkeypatch):
    """The soft operator gate refuses no credential-free caller: it meters a guess.

    Naming it as a condition narrows nothing, so planting the row refuses boot.
    """
    row = ExemptRow(
        "get",
        "/metrics:operator_guard",
        "the metrics door behind the soft operator gate, planted to prove the carve-out is gone",
    )
    exc = await _declare_exempt_row_and_boot(monkeypatch, row)
    message = str(exc)
    assert "GET /metrics" in message, message
    assert "a condition cannot narrow an exemption" in message, message


async def test_boot_refuses_a_layer_guard_name_the_module_does_not_export(monkeypatch):
    """A typo'd LAYER_GUARDS entry cannot silently drop that guard's refusal power."""
    names = frozenset({*_route_layer_module.LAYER_GUARDS, "no_such_guard"})
    monkeypatch.setattr(_route_layer_module, "LAYER_GUARDS", names)
    exc = await _refuse_boot(monkeypatch)
    assert "no_such_guard" in str(exc)


async def test_boot_refuses_an_exemption_naming_an_unknown_guard(monkeypatch):
    """An exemption condition naming a guard outside LAYER_GUARDS refuses boot."""
    row = ExemptRow(
        "get",
        "/metrics:no_such_guard",
        "an unknown guard name, planted to prove the claim walk names it",
    )
    exc = await _declare_exempt_row_and_boot(monkeypatch, row)
    message = str(exc)
    assert "GET /metrics" in message, message
    assert "which is not a layer guard" in message, message


async def test_boot_refuses_an_exemption_naming_a_guard_the_route_lacks(monkeypatch):
    """An exemption condition naming a real guard the route does not carry refuses boot."""
    row = ExemptRow(
        "get",
        "/metrics:guard_admin_request",
        "a guard carried by another door, planted to prove the claim walk",
    )
    exc = await _declare_exempt_row_and_boot(monkeypatch, row)
    message = str(exc)
    assert "GET /metrics" in message, message
    assert "which the route does not carry" in message, message


async def test_boot_refuses_a_conditional_exemption_on_a_guarded_route(monkeypatch):
    """A row that narrows a hard guard by condition is judged against the WHOLE route.

    `/v1/admit:guard_request` names the guard the route actually carries; the
    condition cannot narrow it into an exemption.
    """
    row = ExemptRow(
        "post",
        "/v1/admit:guard_request",
        "the PURE base check is I/O-free by construction; the robots arm meters",
    )
    exc = await _declare_exempt_row_and_boot(monkeypatch, row)
    message = str(exc)
    assert "POST /v1/admit:guard_request" in message, message
    assert "a condition cannot narrow an exemption" in message, message
