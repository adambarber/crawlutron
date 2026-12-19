"""Admin-app store locality (#1490): the explicit settings mapping keeps the suite scratch dir."""

from __future__ import annotations

import os
from pathlib import Path

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service.store_shutdown import close_app_stores
from crawlutron_rest.main import create_app
from tests._app_factory import assert_settings_point_at, repo_artifact_snapshot


async def test_admin_client_store_is_in_suite_scratch_dir():
    """#1490/#2456: explicit mapping carries scratch cache and log paths, never ./cache or ./logs."""
    scratch = Path(os.environ["CRAWLUTRON_CACHE_DIR"]).resolve()
    before = repo_artifact_snapshot()
    settings = CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_CACHE_DIR": str(scratch),
            "CRAWLUTRON_LOG_FILE": str(scratch / "crawlutron.log"),
        }
    )
    assert_settings_point_at(settings, cache_dir=scratch, log_file=scratch / "crawlutron.log")
    app = create_app(settings)
    try:
        db_path = app.state.caller_key_store.db_path.resolve()
        assert db_path.is_relative_to(scratch), f"{db_path} must live under {scratch}"
        assert db_path != Path("./cache/crawler.db").resolve(), "all workers share ./cache"
    finally:
        await close_app_stores(app)
    assert repo_artifact_snapshot() == before, "admin app touched repo cache/logs"
