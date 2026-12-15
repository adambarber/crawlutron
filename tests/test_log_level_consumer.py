"""Every honoured log level translates into one uvicorn accepts, and the gate is derived (#2275).

``CRAWLUTRON_LOG_LEVEL=warn`` once reached ``uvicorn.Config`` and raised ``KeyError``.
"""

from __future__ import annotations

import pytest
from uvicorn.config import LOG_LEVELS

from crawlutron.vocabulary.log_levels import HONOURED_LOG_LEVELS, consumer_log_level, sink_level

#: The spellings stdlib logging resolves by name, which the sink's resolution reads.
_STDLIB_NAMES = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def test_every_honoured_level_is_one_uvicorn_accepts():
    """Kills a widened level set with no translation: a name uvicorn lacks reds here."""
    translated = {name: consumer_log_level(name) for name in HONOURED_LOG_LEVELS}
    rejected = {name: spelling for name, spelling in translated.items() if spelling not in LOG_LEVELS}
    assert not rejected, f"uvicorn's LOG_LEVELS rejects {rejected}; accepts {sorted(LOG_LEVELS)}"
    degraded = {
        name: spelling for name, spelling in translated.items() if name != "info" and spelling == "info"
    }
    assert not degraded, f"honoured levels with no translation: {degraded}"
    uncovered = set(LOG_LEVELS) - set(translated.values())
    assert uncovered == {"trace"}, (
        "uvicorn levels no honoured name reaches: "
        f"{sorted(uncovered)}; add a translation or bind the deliberate exclusion "
        "(only trace is excluded, because it has no stdlib severity to sink at)"
    )


def test_the_aliases_translate_to_their_canonical_severity():
    """Kills a translation that keeps an alias: uvicorn has no ``warn`` and no ``fatal``."""
    assert consumer_log_level("warn") == "warning"
    assert consumer_log_level("fatal") == "critical"


def test_an_unhonoured_level_resolves_to_info_not_a_crash():
    """Kills a passthrough translation: an operator's ``verbose`` never reaches uvicorn."""
    assert consumer_log_level("verbose") == "info"
    assert consumer_log_level(" TRACE ") == "info"


@pytest.mark.parametrize("name", HONOURED_LOG_LEVELS)
def test_every_honoured_level_resolves_to_a_stdlib_severity(name: str):
    """Kills a translation whose result the sink cannot resolve: the sink would raise."""
    assert consumer_log_level(name).upper() in _STDLIB_NAMES
    assert sink_level(name) > 0


def test_the_honoured_set_is_what_the_consumer_table_needs():
    """Kills a set that silently drops a level uvicorn keeps: trace stays out on purpose."""
    assert "trace" not in HONOURED_LOG_LEVELS, "uvicorn's trace has no stdlib severity to sink at"
    assert set(HONOURED_LOG_LEVELS) == {
        "debug",
        "info",
        "warning",
        "warn",
        "error",
        "critical",
        "fatal",
    }
