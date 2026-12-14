"""Every accepted setting key lands on its field, or is refused by name (#2275).

The sentinel is derived from each field's type and default, so a builder line omitted for a
field keeps that field's default and reds this row instead of accepting the key silently.
"""

from __future__ import annotations

import dataclasses
import logging

import pytest

from crawlutron.config.settings import CrawlerSettings

_FIELDS = {f"CRAWLUTRON_{item.name.upper()}": item for item in dataclasses.fields(CrawlerSettings)}
#: One string sentinel that survives every str field's own parse (a URL names a URL field).
_STR_SENTINEL = "http://127.0.0.1:9"


def _default(item: dataclasses.Field[object]) -> object:
    """The field's own default; a non-literal default_factory is called for its value."""
    if item.default is not dataclasses.MISSING:
        return item.default
    factory = item.default_factory
    if factory is dataclasses.MISSING:
        raise AssertionError(f"{item.name} has neither a default nor a factory")
    return factory()


def _sentinel(default: object) -> str:
    """A value no default equals, chosen from the default's own type and kept in range.

    An int steps down toward zero (a bounded knob refuses a value above its ceiling just as
    readily as below its floor), and a tuple is two comma-separated tokens.
    """
    if isinstance(default, bool):
        return str(not default).lower()
    if isinstance(default, int):
        return str(default - 1 if default > 1 else default + 1)
    if isinstance(default, float):
        return str(default + 1.0)
    if isinstance(default, tuple):
        return "seed-a,seed-b"
    return _STR_SENTINEL


def _expected(sentinel: str, default: object) -> object:
    """What the field must hold when its sentinel parsed: the sentinel read as the field's type."""
    if isinstance(default, bool):
        return sentinel == "true"
    if isinstance(default, int):
        return int(sentinel)
    if isinstance(default, float):
        return float(sentinel)
    if isinstance(default, tuple):
        return tuple(sentinel.split(","))
    return sentinel


@pytest.mark.parametrize("key", sorted(_FIELDS))
def test_the_key_lands_on_its_field_or_is_refused_by_name(key, caplog, monkeypatch):
    """Kills a builder that accepts the key and stores anything but the parsed sentinel.

    A refused sentinel (out-of-set level, out-of-range bound) must leave the field at its
    default and log the key by name: a silent drop never passes this row.
    """
    item = _FIELDS[key]
    default = _default(item)
    sentinel = _sentinel(default)
    monkeypatch.setenv(key, sentinel)
    with caplog.at_level(logging.WARNING):
        settings = CrawlerSettings.from_mapping()
    landed = getattr(settings, item.name)
    refused = [record for record in caplog.records if record.__dict__.get("env_name") == key]
    if landed == default:
        assert refused, f"{key} was accepted but {item.name!r} kept its default with no record"
        return
    assert landed == _expected(sentinel, default), f"{key} did not land on {item.name!r}"
