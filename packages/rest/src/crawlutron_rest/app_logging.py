"""Service startup logging: configure the JSON sink, then emit the configuration records."""

from __future__ import annotations

import logging

from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import ConfigurationSnapshot, emit_configuration_logs
from crawlutron.runtime.logging_config import configure_service_logging
from crawlutron.vocabulary.identity import SERVICE_ID
from crawlutron.vocabulary.limits import LOG_BACKUP_COUNT, LOG_MAX_BYTES


def configure_app_logging(settings: CrawlerSettings, snapshot: ConfigurationSnapshot) -> logging.Logger:
    """Configure the service JSON sink first, then emit the snapshot's startup records."""
    logger = configure_service_logging(
        service_name=SERVICE_ID,
        log_level=settings.log_level,
        log_file_path=settings.log_file,
        log_file_max_bytes=LOG_MAX_BYTES,
        log_file_backup_count=LOG_BACKUP_COUNT,
    )
    emit_configuration_logs(snapshot)
    return logger
