"""The five posture boot checks (#915): an undeclared route refuses to boot.

Every mounted production route must be owned by exactly one postured router;
a route mounted outside one names itself and refuses boot.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from crawlutron_rest.api.exempt_route_boot import collect_mounted
from crawlutron_rest.api.route_layer import PosturedRouter

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.routing import APIRoute

__all__ = ["validate_route_postures"]


def _declared_posture(route: APIRoute, owners: dict[int, object]) -> object | None:
    """The posture the router that mounted this route declared, if any."""
    owner = owners.get(id(route))
    return owner.policy if isinstance(owner, PosturedRouter) else None


def validate_route_postures(app: FastAPI) -> None:
    """Fail closed when a mounted route carries no declared posture (#915).

    HEAD folds onto GET: the tables declare GET only (#664 fold law).
    """
    mounted: dict[tuple[str, str], APIRoute] = {}
    owners: dict[int, object] = {}
    collect_mounted(app.router.routes, mounted, owners)
    offenders = [
        f"{'GET' if method == 'head' else method.upper()} {path}"
        for (method, path), route in sorted(mounted.items())
        if _declared_posture(route, owners) is None
    ]
    if offenders:
        raise RuntimeError(
            "routes without a declared RoutePolicy posture (an undeclared route "
            "refuses to boot, #915): " + "; ".join(offenders)
        )
