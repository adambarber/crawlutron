"""The derived (method, path) -> RoutePolicy map, built from the mounted app (#915).

Only APIRoute leaves inherit a router policy; genuine framework docs and a PUBLIC
bare Starlette Route are PUBLIC; every other non-APIRoute leaf and Mount is absent.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar, overload

from starlette.routing import compile_path

from crawlutron_rest.api.route_policy import RoutePolicy

if TYPE_CHECKING:
    import re

    from fastapi import FastAPI

__all__ = ["build_route_postures"]

_T = TypeVar("_T")


class _RoutePostureMap(dict[tuple[str, str], RoutePolicy]):
    """The derived posture map with template resolution for concrete paths.

    ``get()`` resolves an exact key first, then matches mounted path templates;
    ``in`` and ``[]`` stay exact-key only, as route-boot membership checks require.
    """

    def __init__(self, postures: dict[tuple[str, str], RoutePolicy]) -> None:
        super().__init__(postures)
        self._templates: tuple[tuple[str, re.Pattern[str], RoutePolicy], ...] = tuple(
            (method, compile_path(path)[0], policy)
            for (method, path), policy in postures.items()
            if "{" in path
        )

    @overload
    def get(self, key: tuple[str, str], default: None = None, /) -> RoutePolicy | None: ...

    @overload
    def get(self, key: tuple[str, str], default: _T, /) -> RoutePolicy | _T: ...

    def get(self, key: tuple[str, str], default: _T | None = None, /) -> RoutePolicy | _T | None:
        """Exact-template lookup first, then a full match against mounted templates."""
        exact = super().get(key)
        if exact is not None:
            return exact
        method, path = key
        for template_method, pattern, policy in self._templates:
            if template_method == method and pattern.fullmatch(path):
                return policy
        return default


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
    mapped: _RoutePostureMap = _RoutePostureMap(postures)
    return mapped
