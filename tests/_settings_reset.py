"""The test article for the settings seam: a store that re-reads the environment.

The suite installs it per test and restores the production store afterwards.
"""

from __future__ import annotations

from crawlutron.config.policy_file import PolicyFile
from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import (
    SettingsStore,
    install_settings_store,
    policy_file_from_environment,
    settings_from_environment,
)


class EnvSettingsStore:
    """Test article: parse the environment on every read, so nothing is carried over."""

    def get(self) -> CrawlerSettings:
        """Return settings parsed from the environment as it stands right now."""
        return settings_from_environment()

    def get_policy_file(self) -> PolicyFile | None:
        """Return the policy file the environment names right now, if any."""
        return policy_file_from_environment()


def reset_settings_cache() -> None:
    """Install a fresh environment-reading store for the current test."""
    install_settings_store(EnvSettingsStore())


def restore_production_store() -> None:
    """Put the production article back, so a later import-time read sees the real store."""
    install_settings_store(SettingsStore())
