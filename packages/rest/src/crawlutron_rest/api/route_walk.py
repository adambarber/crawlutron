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
    """Yield mounted leaves with owner; Mount/sub-app mounts are refused whole, never descended."""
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


def framework_docs_allowlist(app: FastAPI) -> dict[str, tuple[str, str]]:
    """Map each configured docs path to FastAPI's route name and endpoint qualname."""
    allowed: dict[str, tuple[str, str]] = {}

    def _add(path: str | None, name: str) -> None:
        if path:
            allowed[path] = (name, f"FastAPI.setup.<locals>.{name}")

    if app.openapi_url:
        _add(app.openapi_url, "openapi")
        if app.docs_url:
            _add(app.docs_url, "swagger_ui_html")
            _add(app.swagger_ui_oauth2_redirect_url, "swagger_ui_redirect")
        _add(app.redoc_url, "redoc_html")
    return allowed


def is_framework_docs_route(
    route: object, owner: object | None, allowlist: dict[str, tuple[str, str]]
) -> bool:
    """Whether route is an app-level genuine FastAPI docs route with GET/HEAD only."""
    from fastapi.routing import APIRoute
    from starlette.routing import Route

    if owner is not None:
        return False
    if not isinstance(route, Route) or isinstance(route, APIRoute):
        return False
    path = getattr(route, "path", None)
    if not isinstance(path, str):
        return False
    expected = allowlist.get(path)
    if expected is None:
        return False
    methods = getattr(route, "methods", None)
    if not methods or not {str(method).upper() for method in methods} <= {"GET", "HEAD"}:
        return False
    name, qualname = expected
    endpoint = getattr(route, "endpoint", None)
    return (
        getattr(route, "name", None) == name
        and getattr(endpoint, "__module__", None) == "fastapi.applications"
        and getattr(endpoint, "__qualname__", None) == qualname
    )
