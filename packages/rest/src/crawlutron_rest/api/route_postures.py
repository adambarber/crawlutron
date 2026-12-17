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
    """The (method, path) -> posture map over every mounted route.

    Included routers carry the stamp; bare Starlette routes inherit their
    router's policy, and framework docs URLs are PUBLIC.
    """
    from fastapi.routing import APIRoute

    from crawlutron_rest.api.route_layer import PosturedRouter
    from crawlutron_rest.api.route_policy import RoutePolicy
    from crawlutron_rest.api.route_walk import collect_mounted, docs_paths

    mounted: dict[tuple[str, str], object] = {}
    owners: dict[int, object] = {}
    collect_mounted(app.router.routes, mounted, owners)
    docs = docs_paths(app)
    postures: dict[tuple[str, str], RoutePolicy] = {}
    for key, route in mounted.items():
        owner = owners.get(id(route))
        if isinstance(owner, PosturedRouter):
            postures[key] = owner.policy
        elif not isinstance(route, APIRoute) and key[1] in docs:
            postures[key] = RoutePolicy.PUBLIC
    return postures
