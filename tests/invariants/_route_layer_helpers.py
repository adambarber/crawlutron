"""Shared doors for walks over the served router surface: mounts, source files, handler auth."""

from __future__ import annotations

from fastapi.routing import APIRoute

#: The identity door a handler-authenticated route's body must name.
IDENTITY_DOOR = "get_caller_identity"


def _offender_module(route: APIRoute) -> str:
    """The source file the route's endpoint lives in, relative to the repo root.

    Reads the endpoint's own code object: the file+line the defect is at.
    """
    filename = route.endpoint.__code__.co_filename
    return filename.split("crawlutron/")[-1] if "crawlutron/" in filename else filename


def _route_authenticates_in_handler(route: APIRoute) -> bool:
    """Prove structurally: the endpoint's own code names the identity door.

    A comment claiming auth is not enough; ``co_names`` must reference
    ``get_caller_identity`` (or its successor).
    """
    code = getattr(route.endpoint, "__code__", None)
    return code is not None and IDENTITY_DOOR in code.co_names


def _mounted_router_copies() -> list[tuple[str, object]]:
    """Every mounted route's (identity module, backing router object), with repeats."""
    from crawlutron_rest.api.router_identity import router_module
    from tests._app_factory import service_app

    return [
        (router_module(inner), inner)
        for route in service_app().router.routes
        if (inner := getattr(route, "original_router", None)) is not None
    ]
