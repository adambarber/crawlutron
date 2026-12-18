"""The five posture boot checks (#915): an undeclared route refuses to boot.

Every mounted leaf must be a postured APIRoute, genuine app-level framework docs,
or a PUBLIC bare Starlette Route; Mount/sub-app routes are refused wholesale.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi.routing import APIRoute
from starlette.routing import Route

from crawlutron_rest.api.route_postures import build_route_postures
from crawlutron_rest.api.route_walk import (
    collect_leaves,
    framework_docs_allowlist,
    is_framework_docs_route,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = ["validate_route_postures"]


def _folded_method(method: str) -> str:
    """HEAD folds onto GET: the tables declare GET only (#664 fold law)."""
    return "GET" if method.lower() == "head" else method.upper()


def _leaf_offender(route: object) -> str:
    """Name a non-APIRoute leaf that no explicit allowlist admits."""
    path = getattr(route, "path", "<unknown>")
    kind = type(route).__name__
    methods = sorted({_folded_method(m) for m in (getattr(route, "methods", None) or ())})
    if methods:
        rendered = ", ".join(f"{method} {path}" for method in methods)
        return f"{rendered} (non-APIRoute {kind} cannot carry router guards)"
    return f"{kind} {path} (no HTTP methods; non-APIRoute routes cannot carry router guards)"


def validate_route_postures(app: FastAPI) -> None:
    """Fail closed when a mounted leaf carries no admissible posture (#915)."""
    from crawlutron_rest.api.route_layer import PosturedRouter
    from crawlutron_rest.api.route_policy import RoutePolicy

    postures = build_route_postures(app)
    docs = framework_docs_allowlist(app)
    offenders: list[str] = []
    for route, owner in collect_leaves(app.router.routes):
        methods = getattr(route, "methods", None) or ()
        if not isinstance(route, APIRoute):
            if is_framework_docs_route(route, owner, docs):
                continue
            if (
                isinstance(route, Route)
                and isinstance(owner, PosturedRouter)
                and owner.policy == RoutePolicy.PUBLIC
                and methods
            ):
                continue
            offenders.append(_leaf_offender(route))
            continue
        if not methods:
            offenders.append(f"{route.path} (APIRoute has no HTTP methods; cannot be postured)")
            continue
        for method in methods:
            if (method.lower(), route.path) not in postures:
                label = f"{_folded_method(method)} {route.path}"
                if label not in offenders:
                    offenders.append(label)
    if offenders:
        raise RuntimeError(
            "routes without a declared RoutePolicy posture (an undeclared route "
            "refuses to boot, #915): " + "; ".join(offenders)
        )
