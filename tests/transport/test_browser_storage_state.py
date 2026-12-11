"""Browser renderer storage_state path validation (allowlist + traversal)."""

import tempfile

from crawlutron.config.settings import CrawlerSettings
from crawlutron.transport.browser import BrowserRenderer


class TestStorageStatePathValidation:
    def test_storage_state_rejects_path_under_tmp_when_settings_present(self):
        """When settings are provided, only ``cache_dir`` is an allowed base."""
        settings = CrawlerSettings(cache_dir="/app/cache")
        r = BrowserRenderer(settings=settings)
        # Neither the platform temp dir nor anything else outside cache_dir.
        assert r.driver.validate_storage_state_path(f"{tempfile.gettempdir()}/some-storage.json") is None
        assert r.driver.validate_storage_state_path("/etc/some-storage.json") is None
        assert r.driver.validate_storage_state_path("/app/cache/some-storage.json") is not None

    def test_no_cache_dir_means_no_allowed_storage_state_path(self):
        """Fail closed: with no ``cache_dir`` there is no allowlist, so nothing passes.

        The old branch allowed anything under the world-readable temp dir, and
        a ``storage_state`` is cookies/tokens a local user could seed.
        """
        r = BrowserRenderer()
        assert r.driver.cache_dir is None
        assert r.driver.validate_storage_state_path(f"{tempfile.gettempdir()}/storage.json") is None
        assert r.driver.validate_storage_state_path(f"{tempfile.gettempdir()}/../etc/storage.json") is None
        assert r.driver.validate_storage_state_path("/app/cache/some-storage.json") is None
        assert r.driver.validate_storage_state_path("relative/storage.json") is None

    def test_refusing_without_a_cache_dir_names_the_setting_to_configure(self, caplog):
        """A refused path must say WHY it was refused, not just return None.

        None everywhere is indistinguishable from "not allowed" and drops the
        session silently; the no-``cache_dir`` case is different in kind.
        """
        import logging

        r = BrowserRenderer()
        # The refusal is raised by the driver's validator, so the record is emitted under that module's name.
        with caplog.at_level(logging.WARNING, logger="crawlutron.transport.browser_driver"):
            assert r.driver.validate_storage_state_path(f"{tempfile.gettempdir()}/storage.json") is None

        # Pin the refusal's OWN record, never its position: a neighbor test's asyncio
        # ERROR ("Task was destroyed") can land after it in the same capture.
        refusals = [
            record
            for record in caplog.records
            if record.name == "crawlutron.transport.browser_driver" and "cache_dir" in record.getMessage()
        ]
        assert refusals, (
            f"no driver record named the setting to configure: "
            f"{[(record.name, record.getMessage()) for record in caplog.records]}"
        )

    def test_storage_state_rejects_bare_names_that_are_not_paths(self):
        """A string is a FILE PATH to Playwright, not the name of a session.

        "default"/"session" read a file of that name from the CWD; the
        validator used to hand out that unvalidated relative path.
        """
        settings = CrawlerSettings(cache_dir="/app/cache")
        r = BrowserRenderer(settings=settings)
        for key in ("default", "session", "persistent"):
            assert r.driver.validate_storage_state_path(key) is None, (
                f"{key!r} was accepted as a storage_state, which Playwright would read as a "
                f"file named {key!r} in the process working directory"
            )

    def test_storage_state_rejects_path_traversal(self):

        settings = CrawlerSettings(cache_dir="/app/cache")
        r = BrowserRenderer(settings=settings)
        assert r.driver.validate_storage_state_path("/app/elsewhere/x.json") is None

    def test_browser_renderer_stores_cache_dir(self):
        """The cache_dir set on settings is accessible for storage_state validation."""

        settings = CrawlerSettings(cache_dir="/var/lib/crawlutron/cache")
        r = BrowserRenderer(settings=settings)
        assert r.driver.cache_dir == "/var/lib/crawlutron/cache"
