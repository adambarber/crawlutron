"""The process-wide settings store: one environment parse per process.

Production composition installs the real store; a test installs its article.
"""

from __future__ import annotations

from typing import Protocol

from crawlutron.config.settings import CrawlerSettings


class SettingsProvider(Protocol):
    """What ``get_cached_settings`` reads: a store that parses the environment on demand."""

    def get(self) -> CrawlerSettings:
        """Return settings for this process."""
        ...


class SettingsStore:
    """The production article: one parse of the environment, memoized for the process."""

    __slots__ = ("_value",)

    def __init__(self) -> None:
        self._value: CrawlerSettings | None = None

    def get(self) -> CrawlerSettings:
        """Parse once; every later read returns the same settings object."""
        if self._value is None:
            self._value = CrawlerSettings.from_mapping()
        return self._value


_STORE: SettingsProvider


def install_settings_store(store: SettingsProvider) -> None:
    """The seam's composition door: production injects ``SettingsStore`` below, a test
    its article.  The only writer of ``_STORE``, so the reset stays out of production."""
    global _STORE
    _STORE = store


def get_cached_settings() -> CrawlerSettings:
    """Return the settings for this process, as the installed store provides them."""
    return _STORE.get()


# Production composition: the process-wide store is injected here, not assigned inline.
install_settings_store(SettingsStore())
