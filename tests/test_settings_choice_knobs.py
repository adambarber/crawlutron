"""A closed-set knob refuses an out-of-set value at parse, naming the key and the set (#2275).

The refusal falls back to the documented default with one named event, so an operator sees a
typo at startup instead of a 503 on the first search or a log level that never applied.
"""

from __future__ import annotations

import logging

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.search.providers import SearchProviderUnavailable
from crawlutron.search.providers_api import get_search_provider
from crawlutron.vocabulary.log_levels import HONOURED_LOG_LEVELS, sink_level
from crawlutron.vocabulary.search_providers import (
    KEYED_PROVIDERS,
    SELECTABLE_PROVIDERS,
)

_LOGGER = "crawlutron.config.settings"


def _refusals(caplog: pytest.LogCaptureFixture, key: str) -> list[logging.LogRecord]:
    """Every ``invalid_setting_choice`` record that names ``key``."""
    return [
        record
        for record in caplog.records
        if record.getMessage().startswith("invalid_setting_choice") and record.__dict__.get("env_name") == key
    ]


def test_an_unselectable_provider_falls_back_to_auto_and_names_the_set(caplog, monkeypatch):
    """Kills a plain ``source.get``: ``bing`` is stored, and only the first search refuses."""
    monkeypatch.setenv("CRAWLUTRON_SEARCH_PROVIDER", "bing")
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        settings = CrawlerSettings.from_mapping()
    assert settings.search_provider == "auto"
    refusals = _refusals(caplog, "CRAWLUTRON_SEARCH_PROVIDER")
    assert len(refusals) == 1
    message = refusals[0].getMessage()
    assert all(name in message for name in SELECTABLE_PROVIDERS), message


def test_invalid_choice_never_logs_the_raw_value(caplog, monkeypatch):
    """A secret-shaped value in an invalid choice knob must not reach a log record."""
    secret = "sk-live-SECRET-ggg"
    monkeypatch.setenv("CRAWLUTRON_SEARCH_PROVIDER", secret)
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        settings = CrawlerSettings.from_mapping()
    assert settings.search_provider == "auto"
    refusal = _refusals(caplog, "CRAWLUTRON_SEARCH_PROVIDER")[0]
    assert secret not in refusal.getMessage()
    assert secret not in str(refusal.__dict__)


def test_an_unhonoured_log_level_falls_back_to_info_and_names_the_set(caplog, monkeypatch):
    """Kills a plain ``source.get``: ``verbose`` reaches the sink, which silently reads INFO."""
    monkeypatch.setenv("CRAWLUTRON_LOG_LEVEL", "verbose")
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        settings = CrawlerSettings.from_mapping()
    assert settings.log_level == "info"
    refusals = _refusals(caplog, "CRAWLUTRON_LOG_LEVEL")
    assert len(refusals) == 1
    message = refusals[0].getMessage()
    assert all(level in message for level in HONOURED_LOG_LEVELS), message


@pytest.mark.parametrize("provider", SELECTABLE_PROVIDERS)
def test_every_selectable_provider_is_accepted_silently(provider, caplog):
    """Kills a hand-typed accepted set: a name the registry offers must never be refused."""
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        settings = CrawlerSettings.from_mapping({"CRAWLUTRON_SEARCH_PROVIDER": provider})
    assert settings.search_provider == provider
    assert _refusals(caplog, "CRAWLUTRON_SEARCH_PROVIDER") == []


@pytest.mark.parametrize("level", HONOURED_LOG_LEVELS)
def test_every_honoured_log_level_is_accepted_silently(level, caplog):
    """Kills a hand-typed level set: a level the sink honours must never be refused."""
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        settings = CrawlerSettings.from_mapping({"CRAWLUTRON_LOG_LEVEL": level})
    assert settings.log_level == level
    assert _refusals(caplog, "CRAWLUTRON_LOG_LEVEL") == []


def test_a_case_and_space_variation_resolves_to_the_provider():
    """Kills a raw-string comparison: an operator's `` BRAVE `` resolves to the registered name."""
    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_SEARCH_PROVIDER": " BRAVE "})
    assert settings.search_provider == "brave"


def test_the_dispatch_registry_and_the_settings_fence_name_the_same_providers():
    """Kills a fence offering a provider the registry cannot build, or the reverse.

    Each keyed name must construct through the public door, and the accepted set must equal
    the registry's own names plus the two aliases, so either side gaining a provider reds.
    """
    for name in KEYED_PROVIDERS:
        armed = CrawlerSettings.from_mapping(
            {
                "CRAWLUTRON_SEARCH_PROVIDER": name,
                f"CRAWLUTRON_{name.upper()}_API_KEY": "test-key",
            }
        )
        assert get_search_provider(armed).name == name, f"{name} is fenced but not constructible"
    for name in SELECTABLE_PROVIDERS:
        accepted = CrawlerSettings.from_mapping({"CRAWLUTRON_SEARCH_PROVIDER": name})
        assert accepted.search_provider == name, f"the fence refuses {name}, which it offers"


@pytest.mark.parametrize("level", HONOURED_LOG_LEVELS)
def test_the_sink_honours_every_accepted_level(level):
    """Kills a level added to the accepted set that the sink cannot name."""
    assert sink_level(level) == getattr(logging, level.upper())
    assert sink_level(f" {level.upper()} ") == getattr(logging, level.upper())


def test_the_sink_reads_an_unhonoured_level_as_info():
    """Distinguishes a refusal from a silent degrade inside the sink itself."""
    assert sink_level("verbose") == logging.INFO


def test_the_stdlib_level_aliases_are_honoured_not_muted():
    """Kills a level set narrowed to the canonical five: ``warn``/``fatal`` stay honoured.

    The sink used to resolve every stdlib spelling, so an operator's ``fatal`` must not be
    reinterpreted as ``info``: the refusal covers names stdlib never had, not the aliases.
    """
    assert sink_level("warn") == logging.WARNING
    assert sink_level("fatal") == logging.CRITICAL
    assert CrawlerSettings.from_mapping({"CRAWLUTRON_LOG_LEVEL": "FATAL"}).log_level == "fatal"


def test_a_keyless_selection_still_resolves_at_runtime():
    """Distinguishes the parse refusal from the runtime 503: ``auto`` with no key is valid."""
    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_SEARCH_PROVIDER": "auto"})
    assert get_search_provider(settings).name == "duckduckgo"


def test_an_explicit_keyless_provider_still_refuses_at_runtime():
    """The keyless-provider 503 stays its own verdict: an accepted name with no key configured."""
    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_SEARCH_PROVIDER": "tavily"})
    with pytest.raises(SearchProviderUnavailable, match="CRAWLUTRON_TAVILY_API_KEY"):
        get_search_provider(settings)
