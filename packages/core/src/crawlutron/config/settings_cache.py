"""The process-wide settings store: one environment parse per process.

Production composition installs the real store; a test installs its article.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace
from typing import NamedTuple, Protocol

from crawlutron.config.env import get_env_text
from crawlutron.config.env_census import warn_unknown_env_names
from crawlutron.config.env_reader_keys import ENV_KEY_PREFIX
from crawlutron.config.policy_file import PolicyFile, load_policy_file
from crawlutron.config.policy_path import resolve_policy_path
from crawlutron.config.settings import CrawlerSettings, setting_field_keys
from crawlutron.config.settings_diagnostics import DeferredDiagnostic, capture_diagnostics
from crawlutron.console import redacted_text

_logger = logging.getLogger(__name__)


class PolicyFileOverride(NamedTuple):
    """One file value that outranks a differing environment value."""

    env_name: str
    file_value: str


class ConfigurationSnapshot(NamedTuple):
    """Settings parsed from the environment, the policy file merged in, and its overrides."""

    settings: CrawlerSettings
    policy_file: PolicyFile | None
    overrides: tuple[PolicyFileOverride, ...] = ()
    diagnostics: tuple[DeferredDiagnostic, ...] = ()
    unknown_env_names: tuple[str, ...] = ()


class SettingsProvider(Protocol):
    """What ``get_cached_configuration`` reads: the coherent settings snapshot."""

    def configuration(self) -> ConfigurationSnapshot:
        """Return the configuration snapshot for this process."""
        ...


def _configured_policy_file() -> PolicyFile | None:
    """Load the policy file named by CRAWLUTRON_POLICY_FILE, or None when unset/blank."""
    target = resolve_policy_path(get_env_text("CRAWLUTRON_POLICY_FILE"))
    if target is None:
        return None
    return load_policy_file(target)


def _merge_policy_over(
    base: Mapping[str, str], loaded: PolicyFile | None
) -> tuple[dict[str, str], tuple[PolicyFileOverride, ...]]:
    """Merge the policy file mapping over base env text and record differing overrides."""
    merged = dict(base)
    overrides: list[PolicyFileOverride] = []
    if loaded is not None:
        for env_name, value in loaded.mapping.items():
            if env_name in merged and not _same_setting_value(merged[env_name], value):
                overrides.append(PolicyFileOverride(env_name, value))
            merged[env_name] = value
    return merged, tuple(overrides)


def configuration_from_policy(loaded: PolicyFile | None) -> ConfigurationSnapshot:
    """Build the coherent snapshot for an already-loaded policy file without emitting logs."""
    base = {name: value for name in setting_field_keys() if (value := get_env_text(name)) is not None}
    merged, overrides = _merge_policy_over(base, loaded)
    with capture_diagnostics() as diagnostics:
        settings = CrawlerSettings.from_mapping(merged)
    return ConfigurationSnapshot(
        settings,
        loaded,
        overrides,
        tuple(diagnostics),
        warn_unknown_env_names(report=False),
    )


def _field_name(env_name: str) -> str:
    """The CrawlerSettings field name for one CRAWLUTRON_<FIELD> home."""
    return env_name.removeprefix(ENV_KEY_PREFIX).lower()


def _setting_env_text(settings: CrawlerSettings, env_name: str) -> str:
    """The canonical env spelling an explicit settings field contributes for one home."""
    value = getattr(settings, _field_name(env_name))
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def configuration_from_settings(
    settings: CrawlerSettings, loaded: PolicyFile | None
) -> ConfigurationSnapshot:
    """Build the snapshot for explicit settings, merging an optional policy file over them."""
    if loaded is None:
        return ConfigurationSnapshot(settings, None, ())
    base = {env_name: _setting_env_text(settings, env_name) for env_name in loaded.mapping}
    _merged, overrides = _merge_policy_over(base, loaded)
    with capture_diagnostics() as diagnostics:
        parsed = CrawlerSettings.from_mapping(dict(loaded.mapping))
    changes = {_field_name(env_name): getattr(parsed, _field_name(env_name)) for env_name in loaded.mapping}
    merged_settings = settings if not changes else replace(settings, **changes)
    return ConfigurationSnapshot(merged_settings, loaded, overrides, tuple(diagnostics), ())


def load_configuration() -> ConfigurationSnapshot:
    """Read settings from the environment and an optional policy file, emitting no logs."""
    return configuration_from_policy(_configured_policy_file())


def emit_configuration_logs(snapshot: ConfigurationSnapshot) -> None:
    """Emit deferred diagnostics, census, overrides, then the loaded record."""
    for diagnostic in snapshot.diagnostics:
        logging.getLogger(diagnostic.logger_name).log(
            diagnostic.level, diagnostic.message, extra=dict(diagnostic.extra)
        )
    warn_unknown_env_names(names=snapshot.unknown_env_names)
    loaded = snapshot.policy_file
    if loaded is None:
        return
    shown_path = redacted_text(str(loaded.path))
    for override in snapshot.overrides:
        _logger.warning(
            "policy_file_override for %s: %s sets %s=%r, overriding the environment",
            override.env_name,
            shown_path,
            override.env_name,
            override.file_value,
            extra={
                "env_name": redacted_text(override.env_name),
                "policy_file": redacted_text(str(loaded.path)),
            },
        )
    _logger.info(
        "policy_file_loaded",
        extra={
            "policy_file": redacted_text(str(loaded.path)),
            "policy_schema_version": loaded.schema_version,
            "policy_file_sha256": loaded.sha256,
        },
    )


def _same_setting_value(env_value: str, file_value: str) -> bool:
    """Whether an env spelling and the file's canonical value are the same setting value."""
    return env_value.strip().casefold() == file_value.strip().casefold()


class SettingsStore:
    """The production article: one parse of the environment, memoized for the process."""

    __slots__ = ("_snapshot",)

    def __init__(self) -> None:
        self._snapshot: ConfigurationSnapshot | None = None

    def configuration(self) -> ConfigurationSnapshot:
        """Parse once; every later read returns the same coherent snapshot."""
        if self._snapshot is None:
            self._snapshot = load_configuration()
        return self._snapshot

    def get(self) -> CrawlerSettings:
        """Parse once; every later read returns the same settings object."""
        return self.configuration().settings


_STORE: SettingsProvider


def install_settings_store(store: SettingsProvider) -> None:
    """The seam's composition door: production injects ``SettingsStore`` below, a test
    its article.  The only writer of ``_STORE``, so the reset stays out of production."""
    global _STORE
    _STORE = store


def get_cached_configuration() -> ConfigurationSnapshot:
    """Return the configuration snapshot for this process, as the installed store provides it."""
    return _STORE.configuration()


def get_cached_settings() -> CrawlerSettings:
    """Return the settings for this process, as the installed store provides them."""
    return get_cached_configuration().settings


# Production composition: the process-wide store is injected here, not assigned inline.
install_settings_store(SettingsStore())
