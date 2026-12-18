"""The derived (method, path) -> RoutePolicy map, built from the mounted app (#915).

Only APIRoute leaves inherit a router policy; genuine framework docs and a PUBLIC
bare Starlette Route are PUBLIC; every other non-APIRoute leaf and Mount is absent.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

    from crawlutron_rest.api.route_policy import RoutePolicy

__all__ = ["build_route_postures"]


def build_route_postures(app: FastAPI) -> dict[tuple[str, str], RoutePolicy]:
    """The (method, path) -> posture map over every mounted leaf."""
    from fastapi.routing import APIRoute
    from starlette.routing import Route

    from crawlutron_rest.api.route_layer import PosturedRouter
    from crawlutron_rest.api.route_policy import RoutePolicy
    from crawlutron_rest.api.route_walk import (
        collect_leaves,
        framework_docs_allowlist,
        is_framework_docs_route,
        route_entries,
    )

    docs = framework_docs_allowlist(app)
    postures: dict[tuple[str, str], RoutePolicy] = {}
    for route, owner in collect_leaves(app.router.routes):
        if is_framework_docs_route(route, owner, docs):
            policy = RoutePolicy.PUBLIC
        elif isinstance(route, APIRoute) and isinstance(owner, PosturedRouter):
            policy = owner.policy
        elif (
            isinstance(route, Route)
            and isinstance(owner, PosturedRouter)
            and owner.policy == RoutePolicy.PUBLIC
        ):
            policy = RoutePolicy.PUBLIC
        else:
            continue
        for key in route_entries(route):
            postures.setdefault(key, policy)
    return postures
