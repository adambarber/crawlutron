"""The process-wide settings store: one environment parse per process.

Production composition installs the real store; a test installs its article.
"""

from __future__ import annotations

import logging
from typing import Protocol

from crawlutron.config import policy_file
from crawlutron.config.env import get_env_text
from crawlutron.config.env_census import warn_unknown_env_names
from crawlutron.config.settings import CrawlerSettings, setting_field_keys
from safe_url.url_redaction import redact_urls_in_text


class SettingsProvider(Protocol):
    """What ``get_cached_settings`` reads: a store that parses the environment on demand."""

    def get(self) -> CrawlerSettings:
        """Return settings for this process."""
        ...


def settings_from_environment() -> CrawlerSettings:
    """Read settings from the environment and an optional policy file, file winning by name."""
    raw_path = get_env_text("CRAWLUTRON_POLICY_FILE")
    if raw_path is None or not raw_path.strip():
        return CrawlerSettings.from_mapping()
    policy = policy_file.load_policy_file(raw_path.strip())
    warn_unknown_env_names()
    merged = {name: value for name in setting_field_keys() if (value := get_env_text(name)) is not None}
    for env_name, value in policy.mapping.items():
        if env_name in merged and not _same_setting_value(merged[env_name], value):
            logging.getLogger(__name__).warning(
                "policy_file_override for %s: %s sets %s=%r, overriding the environment",
                env_name,
                policy.path,
                env_name,
                value,
                extra={
                    "env_name": redact_urls_in_text(env_name),
                    "policy_file": redact_urls_in_text(str(policy.path)),
                },
            )
        merged[env_name] = value
    return CrawlerSettings.from_mapping(merged)


def _same_setting_value(env_value: str, file_value: str) -> bool:
    """Whether an env spelling and the file's canonical value are the same setting value."""
    return env_value.strip().casefold() == file_value.strip().casefold()


class SettingsStore:
    """The production article: one parse of the environment, memoized for the process."""

    __slots__ = ("_value",)

    def __init__(self) -> None:
        self._value: CrawlerSettings | None = None

    def get(self) -> CrawlerSettings:
        """Parse once; every later read returns the same settings object."""
        if self._value is None:
            self._value = settings_from_environment()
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
