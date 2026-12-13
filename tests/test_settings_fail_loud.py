"""Fail-loud settings: unknown keys refused, every field's key parses, cache door behaves."""

from __future__ import annotations

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import get_cached_settings
from tests._settings_reset import reset_settings_cache, restore_production_store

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


@pytest.mark.parametrize("key", sorted(_FIELD_FORM_KEYS))
def test_field_typed_spelling_refused(key):
    with pytest.raises(ValueError, match="unknown setting"):
        CrawlerSettings.from_mapping({key: "x"})


@pytest.mark.parametrize(
    ("key", "field", "expected"),
    [
        ("CRAWLUTRON_LOG_FILE", "log_file", "9"),
        ("CRAWLUTRON_LAZY_SCROLL_STEPS", "lazy_scroll_steps", 9),
        ("CRAWLUTRON_LAZY_SCROLL_DELAY_SECONDS", "lazy_scroll_delay_seconds", 9.0),
        ("CRAWLUTRON_COOKIE_HARVEST_TIMEOUT_SECONDS", "cookie_harvest_timeout_seconds", 9.0),
    ],
)
def test_conventional_key_lands_on_its_own_field(key, field, expected):
    """A recognized key that no reader consumes would silently keep the default."""
    settings = CrawlerSettings.from_mapping({key: "9"})
    assert getattr(settings, field) == expected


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


def test_the_test_article_reads_the_environment_on_every_call(monkeypatch):
    """The installed article never memoizes: a later env change is visible at once.

    Kills the mutant that installs ``SettingsStore`` instead of the article: the
    second read would return the first parse, so the host assertion stays 127.0.0.1.
    """
    reset_settings_cache()
    monkeypatch.setenv("CRAWLUTRON_HOST", "127.0.0.1")
    before = get_cached_settings()
    monkeypatch.setenv("CRAWLUTRON_HOST", "0.0.0.0")
    after = get_cached_settings()
    assert after is not before
    assert after.host == "0.0.0.0"


def test_the_production_store_parses_once_and_reuses_its_value():
    """The production article memoizes: one environment parse per process.

    Kills the mutant that drops the memo: two reads would be two objects.
    """
    restore_production_store()
    assert get_cached_settings() is get_cached_settings()
