"""admit_settings full-app builds keep stores and logs inside the fixture scratch dir (#2456)."""

from __future__ import annotations

from pathlib import Path

from tests._app_factory import assert_settings_point_at, repo_artifact_snapshot, serve_fresh_app


async def test_serve_fresh_app_with_admit_settings_uses_scratch(admit_settings, tmp_path):
    """Kills the empty-mapping mutant: './cache' and './logs' must never become app paths."""
    before = repo_artifact_snapshot()
    assert_settings_point_at(admit_settings, cache_dir=tmp_path, log_file=tmp_path / "crawlutron.log")
    async with serve_fresh_app(admit_settings) as (app, _):
        opened = Path(app.state.job_store.db_path).resolve()
        assert opened.is_relative_to(tmp_path.resolve()), f"{opened} must live under {tmp_path}"
        assert opened == (tmp_path / "crawler.db").resolve()
    assert repo_artifact_snapshot() == before, "serving the admit app touched repo cache/logs"
