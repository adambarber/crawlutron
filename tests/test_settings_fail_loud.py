"""Fail-loud settings: unknown keys refused, every field's key parses, cache door behaves."""

from __future__ import annotations

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import get_cached_settings
from tests._settings_reset import reset_settings_cache

# The field-typed spelling is not a knob: it was refused before the rename
# (the alias table excluded it) and is refused now that the table is gone.
_FIELD_FORM_KEYS = {
    "CRAWLUTRON_LOG_FILE_PATH",
    "CRAWLUTRON_LOG_FILE_MAX_BYTES",
    "CRAWLUTRON_LOG_FILE_BACKUP_COUNT",
    "CRAWLUTRON_BROWSER_LAZY_SCROLL_STEPS",
    "CRAWLUTRON_BROWSER_LAZY_SCROLL_DELAY_SECONDS",
    "CRAWLUTRON_BROWSER_COOKIE_HARVEST_TIMEOUT_SECONDS",
}

_CONVENTIONAL_KEYS = {
    "CRAWLUTRON_LOG_FILE",
    "CRAWLUTRON_LOG_MAX_BYTES",
    "CRAWLUTRON_LOG_BACKUP_COUNT",
    "CRAWLUTRON_LAZY_SCROLL_STEPS",
    "CRAWLUTRON_LAZY_SCROLL_DELAY_SECONDS",
    "CRAWLUTRON_COOKIE_HARVEST_TIMEOUT_SECONDS",
}


@pytest.mark.parametrize("key", sorted(_FIELD_FORM_KEYS))
def test_field_typed_spelling_refused(key):
    with pytest.raises(ValueError, match="unknown setting"):
        CrawlerSettings.from_mapping({key: "x"})


@pytest.mark.parametrize("key", sorted(_CONVENTIONAL_KEYS))
def test_conventional_key_parses(key):
    CrawlerSettings.from_mapping({key: "9"})


def test_non_crawlutron_key_refused():
    with pytest.raises(ValueError, match="unknown setting"):
        CrawlerSettings.from_mapping({"CRAWLUTRON_HOST": "0.0.0.0", "NOT_A_SETTING": "x"})


def test_empty_mapping_ok():
    CrawlerSettings.from_mapping({})


def test_none_mapping_ok():
    CrawlerSettings.from_mapping(None)


def test_environ_pass_through_does_not_raise(monkeypatch):
    monkeypatch.setenv("CRAWLUTRON_HOST", "0.0.0.0")
    CrawlerSettings.from_mapping()


def test_cached_settings_identity():
    assert get_cached_settings() is get_cached_settings()


def test_reset_forces_reparse_after_env_change(monkeypatch):
    monkeypatch.setenv("CRAWLUTRON_HOST", "127.0.0.1")
    before = get_cached_settings()
    monkeypatch.setenv("CRAWLUTRON_HOST", "0.0.0.0")
    reset_settings_cache()
    after = get_cached_settings()
    assert after is not before
    assert after.host == "0.0.0.0"
