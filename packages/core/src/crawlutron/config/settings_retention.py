"""Retention settings: the tombstone grace and the terminal-job window.

Split out of ``settings`` to keep that module under its file budget; both knobs
read from the ``CRAWLUTRON_RETENTION_*`` family and share one ceiling.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from crawlutron.config.env import get_mapping_int, in_range
from crawlutron.config.settings_shapes import RetentionFields
from crawlutron.vocabulary.limits import MAX_TOMBSTONE_GRACE_SECONDS

if TYPE_CHECKING:
    # Annotation-only: the settings class imports this module, not the reverse.
    from crawlutron.config.settings import CrawlerSettings


def retention_fields(cls: type[CrawlerSettings], source: Mapping[str, str]) -> RetentionFields:
    """Retention windows, refused when out of range instead of silently clamped.

    Grace 0 reclaims already-deleted tombstones now; a 0 terminal window would
    erase live audit rows, so its lower bound is one second.
    """
    return {
        "retention_sweep_grace_seconds": get_mapping_int(
            source,
            "CRAWLUTRON_RETENTION_SWEEP_GRACE_SECONDS",
            cls.retention_sweep_grace_seconds,
            lo=0,
            hi=MAX_TOMBSTONE_GRACE_SECONDS,
            validate=in_range(0, MAX_TOMBSTONE_GRACE_SECONDS),
            validate_event="operator_retention_grace_out_of_range",
        ),
        "terminal_job_retention_seconds": get_mapping_int(
            source,
            "CRAWLUTRON_TERMINAL_JOB_RETENTION_SECONDS",
            cls.terminal_job_retention_seconds,
            lo=1,
            hi=MAX_TOMBSTONE_GRACE_SECONDS,
            validate=in_range(1, MAX_TOMBSTONE_GRACE_SECONDS),
            validate_event="operator_terminal_retention_out_of_range",
        ),
    }
