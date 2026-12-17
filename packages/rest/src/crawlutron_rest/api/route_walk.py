"""Shared mounted-route walk and framework docs URL set (private helper)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI
    from starlette.routing import Route


def _record_mounted(
    route: Route,
    mounted: dict[tuple[str, str], object],
    owners: dict[int, object] | None,
    owner: object | None,
) -> None:
    """Record one leaf route's methods and owning router (if any)."""
    if owners is not None:
        owners[id(route)] = owner
    for method in route.methods or ():
        mounted.setdefault((method.lower(), route.path), route)


def collect_mounted(
    routes: Sequence[object],
    mounted: dict[tuple[str, str], object],
    owners: dict[int, object] | None = None,
    owner: object | None = None,
) -> None:
    """Walk mounted routes, descending into included routers and mounts."""
    from fastapi.routing import APIRoute
    from starlette.routing import Route

    from crawlutron_rest.api.route_layer import PosturedRouter

    for route in routes:
        if type(route).__name__ == "_IncludedRouter":
            inner = getattr(route, "original_router", None)
            if inner is not None:
                collect_mounted(getattr(inner, "routes", ()), mounted, owners, inner)
            continue
        if isinstance(route, (APIRoute, Route)):
            _record_mounted(route, mounted, owners, owner)
            continue
        mounted_routes = getattr(route, "routes", None)
        if mounted_routes is not None:
            inherited = owner if isinstance(owner, PosturedRouter) else route
            collect_mounted(mounted_routes, mounted, owners, inherited)


def docs_paths(app: FastAPI) -> frozenset[str]:
    """The framework-generated docs URLs this app actually mounts."""
    paths = (app.openapi_url, app.docs_url, app.redoc_url, app.swagger_ui_oauth2_redirect_url)
    return frozenset(path for path in paths if path)
