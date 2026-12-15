"""The derived (method, path) -> RoutePolicy map, built from the mounted app (#915).

Paths the map does not name default to PUBLIC in the middleware.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

    from crawlutron_rest.api.route_policy import RoutePolicy

__all__ = ["build_route_postures"]


def build_route_postures(app: FastAPI) -> dict[tuple[str, str], RoutePolicy]:
    """The (method, path) -> posture map over every mounted route carrying a stamp.

    ``include_router`` copies routes into a mount wrapper; the stamp is read
    through ``original_router``, never per-route.
    """
    from fastapi.routing import APIRoute, APIRouter

    from crawlutron_rest.api.route_layer import PosturedRouter

    postures: dict[tuple[str, str], RoutePolicy] = {}
    for route in app.router.routes:
        if type(route).__name__ != "_IncludedRouter":
            continue
        source = getattr(route, "original_router", None)
        if not isinstance(source, PosturedRouter):
            continue
        for inner in source.routes:
            if isinstance(inner, APIRoute):
                for method in inner.methods or ():
                    postures[(method.lower(), inner.path)] = source.policy
            elif isinstance(inner, APIRouter):
                for sub in inner.routes:
                    if isinstance(sub, APIRoute):
                        for method in sub.methods or ():
                            postures[(method.lower(), sub.path)] = source.policy
    return postures
