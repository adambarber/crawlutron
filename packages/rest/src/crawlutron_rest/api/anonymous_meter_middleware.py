"""The anonymous meter middleware (#915): one metering plane over the posture map.

The anonymous key is the direct peer, or the X-Forwarded-For entry the declared
hop count names; an OPERATOR or OPERATOR_SOFT route never consumes a unit.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.requests import Request
from starlette.responses import Response

from crawlutron_rest.api.client_identity import metered_peer
from crawlutron_rest.api.credentials import is_operator, presented_key
from crawlutron_rest.api.route_policy import RoutePolicy
from crawlutron_rest.api.throttle import Throttle, Throttled, shared_throttle
from crawlutron_rest.api.throttle_refusal import refuse

METERED_PREFIXES = ("/docs", "/redoc")
METERED_EXACT = ("/mcp",)
_MAPPED_INDEPENDENT_EXACT = ("/metrics",)

_UNMETERED_POSTURES = frozenset(
    (
        RoutePolicy.OPERATOR,
        RoutePolicy.OPERATOR_SOFT,
    )
)


def _route_posture(request: Request) -> RoutePolicy | None:
    """The route's declared posture, read off the app's derived map (#915)."""
    app = request.scope.get("app")
    postures = getattr(getattr(app, "state", None), "route_postures", None)
    if postures is None:
        return None
    return postures.get((request.method.lower(), request.url.path))


async def _verified(request: Request) -> bool:
    """Whether the request presents a verified key body, cheaply.
    A verified body skips the bucket; a live id with a wrong body still consumes it.
    """
    app = request.scope.get("app")
    state = getattr(app, "state", None)
    if state is None:
        return False
    store = getattr(state, "caller_key_store", None)
    if store is None:
        return False
    return await store.akey_body_proven(presented_key(request) or "")


async def throttle_anonymous_surfaces(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
    meter: Throttle | None = None,
):
    path = request.url.path
    if await _verified(request):
        return await call_next(request)
    posture = _route_posture(request)
    if posture is not None and posture in _UNMETERED_POSTURES:
        return await call_next(request)
    if posture is None and path in _MAPPED_INDEPENDENT_EXACT and is_operator(request):
        return await call_next(request)
    try:
        throttle = meter if meter is not None else shared_throttle()
        await throttle.acheck_anon(metered_peer(request))
    except Throttled as t:
        return refuse(t, metered=path in METERED_EXACT)
    return await call_next(request)
