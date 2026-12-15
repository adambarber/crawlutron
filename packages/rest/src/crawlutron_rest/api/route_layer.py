"""The auth+metering layer (#664): caller identity plus the readiness gate.

Every feature route carries these by default; the routers are built through
:func:`guarded_router` so the guard cannot be omitted by accident.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, TypedDict, Unpack

from fastapi import APIRouter, Depends, Request

from crawlutron.models.caller_identity import CallerIdentity
from crawlutron_rest.api.caller_auth import (
    auth_denials,
    get_keys_caller,
    presented_key,
    record_operator_auth_failure,
    verify_admin_secret,
)
from crawlutron_rest.api.credentials import remote_host
from crawlutron_rest.api.dependencies import CallerDep
from crawlutron_rest.api.route_policy import RoutePolicy
from crawlutron_rest.api.throttle import shared_throttle

#: The layer's guards by what each does to a credential-free caller: refuse it,
#: resolve the anonymous identity, or meter only. Walk and boot both read it (#1857).
CREDENTIAL_REFUSING_GUARDS: frozenset[str] = frozenset({"guard_admin_request"})
ANONYMOUS_RESOLVING_GUARDS: frozenset[str] = frozenset({"guard_request"})
METER_ONLY_GUARDS: frozenset[str] = frozenset({"operator_guard"})

#: The public door the invariant walks read: every resolver name the layer owns.
LAYER_GUARDS: frozenset[str] = CREDENTIAL_REFUSING_GUARDS | ANONYMOUS_RESOLVING_GUARDS | METER_ONLY_GUARDS


class _RouterKwargs(TypedDict, total=False):
    """The keyword arguments callers actually pass to these router factories.

    FastAPI 0.162's APIRouter.__init__ takes no ``**kwargs``; the factories fix
    ``dependencies``/``responses`` and callers pass only ``prefix``/``tags``.
    """

    prefix: str
    tags: list[str | Enum] | None


async def guard_request(caller: CallerDep) -> CallerIdentity:
    """The layer: resolve the caller (401 on a bad key) before the handler."""
    return caller


async def guard_admin_request(request: Request) -> None:
    """The operator trust plane: the token is the only credential (fail closed)."""
    await get_keys_caller(request)


async def operator_guard(request: Request) -> bool:
    """The soft operator gate: negatives pace the remote-scoped admin ladder.

    A presented token is paced BEFORE the compare and its outcome recorded
    (#659), keeping the soft 200-on-miss contract (#209).
    """
    secret = presented_key(request)
    if not secret:
        return False
    throttle = shared_throttle()
    remote = remote_host(request)
    await throttle.acheck_admin(remote)
    matched = verify_admin_secret(secret, request)
    if matched:
        await throttle.arecord_admin_success(remote)
    else:
        await throttle.arecord_admin_failure(remote)
        await record_operator_auth_failure(getattr(getattr(request.app, "state", None), "audit_store", None))
    request.state.caller = matched
    return matched


#: The guard each posture mounts; Depends instances, keyed by posture.
_POLICY_DEPENDENCIES: dict[RoutePolicy, tuple[Any, ...]] = {
    RoutePolicy.PUBLIC: (),
    RoutePolicy.CALLER_READ: (Depends(guard_request),),
    RoutePolicy.CALLER_WORK: (Depends(guard_request),),
    RoutePolicy.OPERATOR: (Depends(guard_admin_request),),
    RoutePolicy.OPERATOR_SOFT: (Depends(operator_guard),),
    RoutePolicy.SELF_AUTH: (),
}

_POLICY_RESPONSES: dict[RoutePolicy, dict[int | str, dict[str, object]]] = {
    RoutePolicy.PUBLIC: {},
    RoutePolicy.CALLER_READ: auth_denials(),
    RoutePolicy.CALLER_WORK: auth_denials(),
    RoutePolicy.OPERATOR: auth_denials(),
    RoutePolicy.OPERATOR_SOFT: {},
    RoutePolicy.SELF_AUTH: {},
}


class PosturedRouter(APIRouter):
    """An ``APIRouter`` carrying exactly one declared posture (#915).

    The boot checks read the stamp through ``include_router``'s
    ``original_router``; a routes-copied mount drops it and refuses to boot.
    """

    policy: RoutePolicy


def _postured_router(policy: RoutePolicy, **kwargs: Unpack[_RouterKwargs]) -> PosturedRouter:
    """The one router-construction door: guard, refusal declaration and posture stamp."""
    router = PosturedRouter(
        dependencies=list(_POLICY_DEPENDENCIES[policy]),
        responses=_POLICY_RESPONSES[policy],
        **kwargs,
    )
    router.policy = policy
    return router


def public_router(**kwargs: Unpack[_RouterKwargs]) -> PosturedRouter:
    """A PUBLIC router: answers a credential-free caller, IP-metered."""
    return _postured_router(RoutePolicy.PUBLIC, **kwargs)


def caller_read_router(**kwargs: Unpack[_RouterKwargs]) -> PosturedRouter:
    """A CALLER_READ router: identity resolved, reads only, no quota spent."""
    return _postured_router(RoutePolicy.CALLER_READ, **kwargs)


def caller_work_router(**kwargs: Unpack[_RouterKwargs]) -> PosturedRouter:
    """A CALLER_WORK router: identity resolved, quota spent, readiness gate opened."""
    return _postured_router(RoutePolicy.CALLER_WORK, **kwargs)


def operator_router(**kwargs: Unpack[_RouterKwargs]) -> PosturedRouter:
    """An OPERATOR router: the operator trust plane, fail closed, never IP-metered."""
    return _postured_router(RoutePolicy.OPERATOR, **kwargs)


def operator_soft_router(**kwargs: Unpack[_RouterKwargs]) -> PosturedRouter:
    """An OPERATOR_SOFT router: meter-only gate, verdict read in-handler."""
    return _postured_router(RoutePolicy.OPERATOR_SOFT, **kwargs)


def self_auth_router(**kwargs: Unpack[_RouterKwargs]) -> PosturedRouter:
    """A SELF_AUTH router: the handler resolves identity itself."""
    return _postured_router(RoutePolicy.SELF_AUTH, **kwargs)


def guarded_router(**kwargs: Unpack[_RouterKwargs]) -> PosturedRouter:
    """Deprecated alias of :func:`caller_work_router` while routers migrate."""
    return caller_work_router(**kwargs)


def admin_guarded_router(**kwargs: Unpack[_RouterKwargs]) -> PosturedRouter:
    """Deprecated alias of :func:`operator_router` while routers migrate."""
    return operator_router(**kwargs)


@dataclass(frozen=True)
class ExemptRow:
    """One declared layer exemption, with the justification the owner reviews."""

    method: str
    path: str
    reason: str


@dataclass(frozen=True)
class RefusalRow:
    """One route that refuses a credential-free caller inside its own handler."""

    method: str
    path: str
    reason: str


#: The pinned ratchet: adding a row is RED until the owner accepts the
#: justification; the list and its count move DOWN only, same commit.
LAYER_EXEMPT_RATCHET: tuple[ExemptRow, ...] = (
    ExemptRow(
        "get",
        "/health",
        "Liveness probe for local orchestration (Docker healthcheck); a pure, "
        "I/O-free read that must answer before any identity store exists.",
    ),
    ExemptRow(
        "get",
        "/ready",
        "Readiness probe; the saturation report is the orchestrator's backpressure "
        "signal and must not require a credential to read.",
    ),
    ExemptRow(
        "get",
        "/.well-known/crawler-service",
        "Machine-readable discovery: agent integrations are REQUIRED to negotiate "
        "through this surface first (AGENTS.md), so it must answer unauthenticated.",
    ),
    ExemptRow(
        "get",
        "/v1/capabilities",
        "Capability advertisement for agent negotiation; a pure settings read with "
        "no caller-scoped data and no I/O.",
    ),
    ExemptRow(
        "get",
        "/v1/agent-hints",
        "Static agent guidance payload; pure, no store, no egress.",
    ),
)


#: The surfaces that answer an anonymous caller: outside the layer, behind the
#: resolving guard, or behind a meter-only guard; each is metered per remote IP.
ANONYMOUS_METERED: tuple[ExemptRow, ...] = (
    ExemptRow(
        "post",
        "/mcp",
        "MCP transport; anonymous traffic meters through the anonymous IP bucket, "
        "presented-credential traffic through the caller's own quota.",
    ),
    ExemptRow(
        "get",
        "/docs",
        "FastAPI's Swagger UI: a static HTML read, metered per remote IP.",
    ),
    ExemptRow(
        "get",
        "/docs/oauth2-redirect",
        "FastAPI's OAuth redirect helper page: pure static HTML, metered per IP.",
    ),
    ExemptRow(
        "get",
        "/redoc",
        "FastAPI's ReDoc UI: a static HTML read, metered per remote IP.",
    ),
    ExemptRow(
        "get",
        "/health",
        "Liveness, metered per remote IP on the same 120/60s anonymous budget: "
        "the Docker healthcheck curls localhost every 30s (2 hits/window, 1.7% "
        "of budget -- no collision, no budget-class row needed).",
    ),
    ExemptRow(
        "get",
        "/ready",
        "Readiness, metered per remote IP on the same 120/60s anonymous budget "
        "as every other anonymous surface.",
    ),
    ExemptRow(
        "get",
        "/metrics",
        "Prometheus exposition: the anonymous base families answer without a credential "
        "and meter per remote IP; the per-caller detail families need the operator token.",
    ),
    ExemptRow(
        "get",
        "/.well-known/crawler-service",
        "The machine discovery door; agents negotiate here before holding a key.",
    ),
    ExemptRow(
        "get",
        "/v1/capabilities",
        "Capability advertisement; a settings read, metered per remote IP.",
    ),
    ExemptRow(
        "get",
        "/v1/agent-hints",
        "Static agent guidance payload; metered per remote IP.",
    ),
    ExemptRow(
        "get",
        "/openapi.json",
        "The API contract; client generation reads, metered per remote IP.",
    ),
    ExemptRow(
        "post",
        "/v1/crawl",
        "Anonymous crawling is the product's default mode (#199): the shared anonymous "
        "identity is admitted, metered per remote IP and bounded by its own quota.",
    ),
    ExemptRow(
        "post",
        "/v1/map",
        "Anonymous sitemap discovery, admitted on the shared anonymous identity and metered "
        "per remote IP on the same budget as the crawl doors.",
    ),
    ExemptRow(
        "post",
        "/v1/search",
        "Anonymous search over the result cache, admitted on the shared anonymous identity "
        "and metered per remote IP; it holds no caller-scoped state of its own.",
    ),
    ExemptRow(
        "post",
        "/v1/render",
        "Anonymous rendering, admitted on the shared anonymous identity and metered per "
        "remote IP; the browser pool bounds the real cost.",
    ),
    ExemptRow(
        "post",
        "/v1/admit",
        "Anonymous admission check: the pure base verdict is I/O-free by construction "
        "and its robots arm meters, so it answers an anonymous caller by design.",
    ),
    ExemptRow(
        "post",
        "/v1/jobs",
        "A job created without a credential belongs to the shared anonymous identity, so "
        "an anonymous caller creates and reads back only its own rows.",
    ),
    ExemptRow(
        "post",
        "/v1/jobs/{job_id}/control",
        "Control is owner-checked against the caller: an anonymous caller matches no "
        "keyed job and the door answers 404, so nothing keyed is reachable.",
    ),
    ExemptRow(
        "delete",
        "/v1/jobs/{job_id}",
        "Deletion is owner-checked against the caller: an anonymous caller matches no "
        "keyed job and the door answers 404 rather than delete another tenant's row.",
    ),
    ExemptRow(
        "get",
        "/v1/jobs/{job_id}",
        "The job status read is owner-scoped: an anonymous caller sees only anonymous-owned "
        "rows and any keyed job id answers 404.",
    ),
    ExemptRow(
        "post",
        "/v1/watches",
        "A watch registered without a credential belongs to the shared anonymous identity "
        "and counts against its own per-caller cap.",
    ),
    ExemptRow(
        "delete",
        "/v1/watches/{watch_id}",
        "Watch deletion is owner-checked against the caller: an anonymous caller matches no "
        "keyed watch and the door answers 404.",
    ),
    ExemptRow(
        "get",
        "/v1/watches/{watch_id}",
        "The watch state read is owner-scoped: an anonymous caller sees only "
        "anonymous-owned watches and a keyed id answers 404.",
    ),
    ExemptRow(
        "get",
        "/v1/crawl/{request_id}",
        "The replay read is caller-scoped: an anonymous caller gets only what the shared "
        "anonymous identity crawled, and a keyed crawl id answers 404.",
    ),
    ExemptRow(
        "get",
        "/v1/crawl/{request_id}/trace",
        "The stored trace read is caller-scoped like the replay door: an anonymous caller "
        "reads only anonymous-owned records and a keyed id answers 404.",
    ),
)


#: The doors that refuse a credential-free caller inside their own handler (#1857):
#: the layer guard resolves the anonymous identity, so they must refuse it themselves.
HANDLER_REFUSAL_ROUTES: tuple[RefusalRow, ...] = (
    RefusalRow(
        "get",
        "/v1/jobs",
        "The listing refuses an unauthenticated caller in list_jobs_core: an anonymous "
        "caller would otherwise read the shared identity's job list.",
    ),
    RefusalRow(
        "get",
        "/v1/watches",
        "The listing refuses an unauthenticated caller in list_watches_core: an anonymous "
        "caller would otherwise read the shared identity's watches.",
    ),
    RefusalRow(
        "get",
        "/v1/policy-suggestions",
        "The rollup refuses an unauthenticated caller in its endpoint: proposals are "
        "per-tenant, so an anonymous caller has no tenant to scope them to.",
    ),
)


__all__ = [
    "ANONYMOUS_METERED",
    "ANONYMOUS_RESOLVING_GUARDS",
    "CREDENTIAL_REFUSING_GUARDS",
    "ExemptRow",
    "HANDLER_REFUSAL_ROUTES",
    "LAYER_EXEMPT_RATCHET",
    "LAYER_GUARDS",
    "METER_ONLY_GUARDS",
    "RefusalRow",
    "RoutePolicy",
    "admin_guarded_router",
    "caller_read_router",
    "caller_work_router",
    "guard_admin_request",
    "guard_request",
    "guarded_router",
    "operator_guard",
    "operator_router",
    "operator_soft_router",
    "public_router",
    "self_auth_router",
]
