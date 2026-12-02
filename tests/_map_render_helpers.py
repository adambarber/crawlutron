"""Shared test-client helper for the map/render quota doors."""

from __future__ import annotations

import contextlib
from pathlib import Path

from crawlutron_rest.api.identity_router import router as identity_router
from crawlutron_rest.api.keys_router import router as keys_router
from tests._quota_harness import service_client


@contextlib.asynccontextmanager
async def _map_render_client(tmp_path: Path):
    """Isolated app serving map, render, and keys routers over one register."""
    async with service_client(
        tmp_path,
        routers={"doors": identity_router, "keys": keys_router},
    ) as (client, job_store, keys):
        yield client
