"""Shared mounted-route walk and framework docs allowlist (private helper)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI


def _iter_leaves(
    routes: Sequence[object],
    owner: object | None,
) -> Iterator[tuple[object, object | None]]:
    """Yield every mounted leaf route with its owning router, if any."""
    for route in routes:
        if type(route).__name__ == "_IncludedRouter":
            inner = getattr(route, "original_router", None)
            if inner is None:
                yield route, owner
                continue
            yield from _iter_leaves(getattr(inner, "routes", ()), inner)
            continue
        yield route, owner


def collect_leaves(routes: Sequence[object]) -> list[tuple[object, object | None]]:
    """Every mounted leaf route and its owner; unsupported leaves are never skipped."""
    return list(_iter_leaves(routes, None))


def route_entries(route: object) -> Iterator[tuple[str, str]]:
    """Yield (lower-method, path) for each HTTP method a leaf route declares."""
    path = getattr(route, "path", None)
    if not isinstance(path, str):
        return
    for method in getattr(route, "methods", None) or ():
        yield method.lower(), path


def collect_mounted(
    routes: Sequence[object],
    mounted: dict[tuple[str, str], object],
    owners: dict[int, object] | None = None,
    owner: object | None = None,
) -> None:
    """Walk mounted leaves, recording methodful routes by (method, path)."""
    for route, leaf_owner in _iter_leaves(routes, owner):
        if owners is not None:
            owners[id(route)] = leaf_owner
        for key in route_entries(route):
            mounted.setdefault(key, route)


def framework_docs_allowlist(app: FastAPI) -> frozenset[tuple[str, str]]:
    """The exact (path, route-name) pairs FastAPI's own docs setup mounts."""
    allowed: list[tuple[str, str]] = []
    if app.openapi_url:
        allowed.append((app.openapi_url, "openapi"))
        if app.docs_url:
            allowed.append((app.docs_url, "swagger_ui_html"))
            if app.swagger_ui_oauth2_redirect_url:
                allowed.append((app.swagger_ui_oauth2_redirect_url, "swagger_ui_redirect"))
        if app.redoc_url:
            allowed.append((app.redoc_url, "redoc_html"))
    return frozenset(allowed)


def is_framework_docs_route(route: object, allowlist: frozenset[tuple[str, str]]) -> bool:
    """Whether ``route`` is one of the framework's explicit docs routes."""
    from fastapi.routing import APIRoute
    from starlette.routing import Route

    if not isinstance(route, Route) or isinstance(route, APIRoute):
        return False
    return (getattr(route, "path", None), getattr(route, "name", None)) in allowlist
