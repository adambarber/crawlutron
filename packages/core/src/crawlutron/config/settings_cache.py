"""The process-wide settings store: one environment parse per process.

Production composition installs the real store; a test installs its article.
"""

from __future__ import annotations

import logging
from typing import NamedTuple, Protocol

from crawlutron.config import policy_file
from crawlutron.config.env import get_env_text
from crawlutron.config.env_census import warn_unknown_env_names
from crawlutron.config.policy_file import PolicyFile
from crawlutron.config.settings import CrawlerSettings, setting_field_keys
from safe_url.url_redaction import redact_urls_in_text

_logger = logging.getLogger(__name__)


class ConfigurationSnapshot(NamedTuple):
    """Settings parsed from the environment plus the policy file merged into them."""

    settings: CrawlerSettings
    policy_file: PolicyFile | None


class SettingsProvider(Protocol):
    """What ``get_cached_settings`` reads: settings and the policy file they came from."""

    def get(self) -> CrawlerSettings:
        """Return settings for this process."""
        ...

    def get_policy_file(self) -> PolicyFile | None:
        """Return the policy file this process loaded, or None when none is configured."""
        ...


def _configured_policy_file() -> PolicyFile | None:
    """Load the policy file named by CRAWLUTRON_POLICY_FILE, or None when unset/blank."""
    raw_path = get_env_text("CRAWLUTRON_POLICY_FILE")
    if raw_path is None or not raw_path.strip():
        return None
    return policy_file.load_policy_file(raw_path.strip())


def load_configuration() -> ConfigurationSnapshot:
    """Read settings from the environment and an optional policy file, file winning by name."""
    loaded = _configured_policy_file()
    if loaded is None:
        return ConfigurationSnapshot(CrawlerSettings.from_mapping(), None)
    warn_unknown_env_names()
    merged = {name: value for name in setting_field_keys() if (value := get_env_text(name)) is not None}
    for env_name, value in loaded.mapping.items():
        if env_name in merged and not _same_setting_value(merged[env_name], value):
            _logger.warning(
                "policy_file_override for %s: %s sets %s=%r, overriding the environment",
                env_name,
                loaded.path,
                env_name,
                value,
                extra={
                    "env_name": redact_urls_in_text(env_name),
                    "policy_file": redact_urls_in_text(str(loaded.path)),
                },
            )
        merged[env_name] = value
    settings = CrawlerSettings.from_mapping(merged)
    _logger.info(
        "policy_file_loaded",
        extra={
            "policy_file": redact_urls_in_text(str(loaded.path)),
            "policy_schema_version": loaded.schema_version,
            "policy_file_sha256": loaded.sha256,
        },
    )
    return ConfigurationSnapshot(settings, loaded)


def settings_from_environment() -> CrawlerSettings:
    """Read settings from the environment and an optional policy file, file winning by name."""
    return load_configuration().settings


def policy_file_from_environment() -> PolicyFile | None:
    """Read only the configured policy file, refusing with its named error."""
    return _configured_policy_file()


def _same_setting_value(env_value: str, file_value: str) -> bool:
    """Whether an env spelling and the file's canonical value are the same setting value."""
    return env_value.strip().casefold() == file_value.strip().casefold()


class SettingsStore:
    """The production article: one parse of the environment, memoized for the process."""

    __slots__ = ("_policy_file", "_value")

    def __init__(self) -> None:
        self._value: CrawlerSettings | None = None
        self._policy_file: PolicyFile | None = None

    def get(self) -> CrawlerSettings:
        """Parse once; every later read returns the same settings object."""
        if self._value is None:
            snapshot = load_configuration()
            self._policy_file = snapshot.policy_file
            self._value = snapshot.settings
        return self._value

    def get_policy_file(self) -> PolicyFile | None:
        """The policy file loaded beside the settings, or None when none is configured."""
        if self._value is None:
            self.get()
        return self._policy_file


_STORE: SettingsProvider


def install_settings_store(store: SettingsProvider) -> None:
    """The seam's composition door: production injects ``SettingsStore`` below, a test
    its article.  The only writer of ``_STORE``, so the reset stays out of production."""
    global _STORE
    _STORE = store


def get_cached_settings() -> CrawlerSettings:
    """Return the settings for this process, as the installed store provides them."""
    return _STORE.get()


def get_cached_policy_file() -> PolicyFile | None:
    """Return the policy file this process loaded, or None when none is configured."""
    return _STORE.get_policy_file()


def get_cached_policy_file_sha256() -> str | None:
    """The recorded sha256 of the loaded policy file, or None when none is loaded."""
    loaded = _STORE.get_policy_file()
    return None if loaded is None else loaded.sha256


# Production composition: the process-wide store is injected here, not assigned inline.
install_settings_store(SettingsStore())
