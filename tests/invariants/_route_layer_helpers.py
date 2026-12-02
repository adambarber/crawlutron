"""Helper for computing the source file a mounted route's endpoint lives in."""

from __future__ import annotations

from fastapi.routing import APIRoute


def _offender_module(route: APIRoute) -> str:
    """The source file the route's endpoint lives in, relative to the repo root.

    Reads the endpoint's own code object: the file+line the defect is at.
    """
    filename = route.endpoint.__code__.co_filename
    return filename.split("crawlutron/")[-1] if "crawlutron/" in filename else filename
