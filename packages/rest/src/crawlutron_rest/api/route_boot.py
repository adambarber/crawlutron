"""The five posture boot checks (#915): an undeclared route refuses to boot.

Every mounted production route must be owned by exactly one postured router;
a route mounted outside one names itself and refuses boot.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from crawlutron_rest.api.route_postures import build_route_postures
from crawlutron_rest.api.route_walk import collect_mounted

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = ["validate_route_postures"]


def validate_route_postures(app: FastAPI) -> None:
    """Fail closed when a mounted route carries no declared posture (#915).

    HEAD folds onto GET: the tables declare GET only (#664 fold law).
    """
    mounted: dict[tuple[str, str], object] = {}
    collect_mounted(app.router.routes, mounted)
    postures = build_route_postures(app)
    offenders = [
        f"{'GET' if method == 'head' else method.upper()} {path}"
        for method, path in sorted(mounted)
        if (method, path) not in postures
    ]
    if offenders:
        raise RuntimeError(
            "routes without a declared RoutePolicy posture (an undeclared route "
            "refuses to boot, #915): " + "; ".join(offenders)
        )
