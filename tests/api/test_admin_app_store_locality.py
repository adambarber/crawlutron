"""Admin-app store locality (#1490): the explicit settings mapping keeps the suite scratch dir."""

from __future__ import annotations

import os
from pathlib import Path

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service.store_shutdown import close_app_stores
from tests._app_factory import assert_store_in_scratch


async def test_admin_client_store_is_in_suite_scratch_dir():
    """#1490/#2456: explicit mapping carries scratch cache and log paths, never ./cache or ./logs."""
    from tests._app_factory import assert_settings_point_at, checked_create_app, repo_artifact_snapshot

    scratch = Path(os.environ["CRAWLUTRON_CACHE_DIR"]).resolve()
    before = repo_artifact_snapshot()
    settings = CrawlerSettings.from_mapping(
        {
            "CRAWLUTRON_CACHE_DIR": str(scratch),
            "CRAWLUTRON_LOG_FILE": str(scratch / "crawlutron.log"),
        }
    )
    assert_settings_point_at(settings, cache_dir=scratch, log_file=scratch / "crawlutron.log")
    app = checked_create_app(settings)
    try:
        assert_store_in_scratch(app, attr="caller_key_store")
        assert app.state.caller_key_store.db_path.resolve() != Path("./cache/crawler.db").resolve(), (
            "all workers share ./cache"
        )
    finally:
        await close_app_stores(app)
    assert repo_artifact_snapshot() == before, "admin app touched repo cache/logs"
