"""The environment census names every knob this process cannot honour (#2275).

A typo'd or retired key warns by name instead of vanishing; a name the process published
itself stays quiet, and the explicit-mapping refusal keeps refusing.
"""

from __future__ import annotations

import dataclasses
import logging
import os

import pytest

from crawlutron.config.env import set_env_int, set_env_text
from crawlutron.config.settings import CrawlerSettings, recognized_setting_keys

_LOGGER = "crawlutron.config.settings"


def _event_names(records: list[logging.LogRecord], event: str) -> list[str]:
    """The ``env_name`` of every record whose message starts with ``event``."""
    return [
        str(record.__dict__.get("env_name")) for record in records if record.getMessage().startswith(event)
    ]


def _settings_after_reading(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    key: str,
    value: str,
) -> CrawlerSettings:
    """Set ``key`` to ``value`` and read the settings once, recording every warning."""
    monkeypatch.setenv(key, value)
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        return CrawlerSettings.from_mapping()


def test_a_typoed_environment_key_warns_without_raising(monkeypatch, caplog):
    """The production shape of D1: the value is ignored and the key is named, never a raise."""
    settings = _settings_after_reading(monkeypatch, caplog, "CRAWLUTRON_DEFAULT_TIMEOUT_SECOND", "7")
    assert settings.default_timeout_seconds == 30
    assert _event_names(caplog.records, "unknown_env_key") == ["CRAWLUTRON_DEFAULT_TIMEOUT_SECOND"]


def test_a_retired_key_warns_by_its_own_name(monkeypatch, caplog):
    """Kills a census built from the field roster, which calls a retired key recognized."""
    _settings_after_reading(monkeypatch, caplog, "CRAWLUTRON_HTTP_MAX_CONNECTIONS", "8")
    assert _event_names(caplog.records, "unknown_env_key") == ["CRAWLUTRON_HTTP_MAX_CONNECTIONS"]


def test_a_known_key_with_a_bad_value_is_not_an_unknown_key(monkeypatch, caplog):
    """Distinguishes an unknown key from a known key with a bad value: one event each, never both."""
    monkeypatch.setenv("CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS", "soon")
    with caplog.at_level(logging.WARNING):
        CrawlerSettings.from_mapping()
    assert _event_names(caplog.records, "unknown_env_key") == []
    assert "CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS" in _event_names(caplog.records, "invalid_int_env")


def test_a_name_this_process_published_stays_quiet(caplog):
    """Kills a hand-typed exclusion list: the write door itself records what it published."""
    set_env_int("CRAWLUTRON_TEST_ONLY_PUBLISHED", 4)
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        CrawlerSettings.from_mapping()
    assert "CRAWLUTRON_TEST_ONLY_PUBLISHED" not in _event_names(caplog.records, "unknown_env_key")
    assert "CRAWLUTRON_TEST_ONLY_PUBLISHED" in os.environ


def test_a_text_name_this_process_published_stays_quiet(caplog):
    """The text write face records its published name exactly as the integer face does."""
    set_env_text("CRAWLUTRON_TEST_ONLY_PUBLISHED_TEXT", "debug")
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        CrawlerSettings.from_mapping()
    assert "CRAWLUTRON_TEST_ONLY_PUBLISHED_TEXT" not in _event_names(caplog.records, "unknown_env_key")
    assert os.environ["CRAWLUTRON_TEST_ONLY_PUBLISHED_TEXT"] == "debug"


def test_an_unpublished_name_warns_even_when_the_variable_is_set(caplog, monkeypatch):
    """The negative control for the row above: the same name without a publication reds."""
    _settings_after_reading(monkeypatch, caplog, "CRAWLUTRON_TEST_ONLY_UNPUBLISHED", "4")
    assert _event_names(caplog.records, "unknown_env_key") == ["CRAWLUTRON_TEST_ONLY_UNPUBLISHED"]


def test_an_explicit_mapping_still_refuses_a_future_key():
    """Distinguishes the refusing door from the warning door: a typo cannot arrive through a mapping."""
    with pytest.raises(ValueError, match="unknown setting keys: CRAWLUTRON_FROM_THE_FUTURE"):
        CrawlerSettings.from_mapping({"CRAWLUTRON_FROM_THE_FUTURE": "1"})


def test_an_explicit_mapping_accepts_a_key_a_reader_consumes(caplog):
    """Kills the field-roster set: CRAWLUTRON_WORKERS is read by the fleet resolver, not a field.

    The acceptance is named: a mapping carrying a reader-only key is reported as unmapped, so
    a caller who expects a field to hold it sees why nothing changed.
    """
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        settings = CrawlerSettings.from_mapping({"CRAWLUTRON_WORKERS": "4"})
    assert settings.host == CrawlerSettings.from_mapping({}).host
    assert _event_names(caplog.records, "unmapped_env_key") == ["CRAWLUTRON_WORKERS"]


def test_a_mapping_of_field_keys_is_never_reported_unmapped(caplog):
    """The negative control of the row above: a key a field lands on stays quiet."""
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        settings = CrawlerSettings.from_mapping({"CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS": "7"})
    assert settings.default_timeout_seconds == 7
    assert _event_names(caplog.records, "unmapped_env_key") == []


def test_every_declared_field_has_an_accepted_key():
    """Kills a manifest that omits a field's own key: the parser would refuse a real knob."""
    field_keys = {f"CRAWLUTRON_{item.name.upper()}" for item in dataclasses.fields(CrawlerSettings)}
    assert field_keys <= recognized_setting_keys()


def test_the_alphabet_is_the_reader_manifest_not_a_field_roster():
    """Kills a roster derived from ``fields()``: three readers have no field of their own."""
    roster = {f"CRAWLUTRON_{item.name.upper()}" for item in dataclasses.fields(CrawlerSettings)}
    reader_only = recognized_setting_keys() - roster
    assert "CRAWLUTRON_WORKERS" in reader_only
    assert "CRAWLUTRON_RESULT_TTL_SECONDS" in reader_only
