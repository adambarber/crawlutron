"""The test article for the settings seam: a store that re-reads the environment.

The suite installs it per test and restores the production store afterwards.
"""

from __future__ import annotations

from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import (
    ConfigurationSnapshot,
    SettingsStore,
    install_settings_store,
    load_configuration,
)


class EnvSettingsStore:
    """Test article: parse the environment on every read, so nothing is carried over."""

    def configuration(self) -> ConfigurationSnapshot:
        """Return the coherent snapshot parsed from the environment as it stands right now."""
        return load_configuration()

    def get(self) -> CrawlerSettings:
        """Return settings parsed from the environment as it stands right now."""
        return self.configuration().settings


def reset_settings_cache() -> None:
    """Install a fresh environment-reading store for the current test."""
    install_settings_store(EnvSettingsStore())


def restore_production_store() -> None:
    """Put the production article back, so a later import-time read sees the real store."""
    install_settings_store(SettingsStore())
