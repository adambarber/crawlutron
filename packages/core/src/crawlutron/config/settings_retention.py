"""Retention settings: one window for tombstones and terminal jobs.

One deployment makes one retention promise, so one key declares it; values out
of range are refused rather than silently clamped.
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
    """The retention window, refused when out of range instead of silently clamped.

    The lower bound is one second: a 0 window would erase live audit rows, and a
    tombstone reclaimed immediately is not worth a second spelling.
    """
    return {
        "retention_seconds": get_mapping_int(
            source,
            "CRAWLUTRON_RETENTION_SECONDS",
            cls.retention_seconds,
            lo=1,
            hi=MAX_TOMBSTONE_GRACE_SECONDS,
            validate=in_range(1, MAX_TOMBSTONE_GRACE_SECONDS),
            validate_event="operator_retention_out_of_range",
        ),
    }
