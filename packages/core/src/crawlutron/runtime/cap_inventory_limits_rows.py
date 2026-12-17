"""Safety bounds promoted from operator knobs: each with the abuse it refuses named."""

from __future__ import annotations

from typing import Final

from crawlutron.runtime.cap_inventory_model import SAFETY, CapRow

PROMOTED_SAFETY_CAPS: Final[tuple[CapRow, ...]] = (
    CapRow(
        "packages/core/src/crawlutron/vocabulary/limits.py",
        "WEBHOOK_MAX_ATTEMPTS",
        SAFETY,
        "attempt budget per webhook delivery; a flapping receiver cannot loop us",
    ),
    CapRow(
        "packages/core/src/crawlutron/vocabulary/limits.py",
        "LOG_BACKUP_COUNT",
        SAFETY,
        "rotated log files kept, bounding disk growth",
    ),
    CapRow(
        "packages/core/src/crawlutron/vocabulary/limits.py",
        "MAX_WATCHES_PER_CALLER",
        SAFETY,
        "per-caller watch allowance so one key cannot fill the watch store",
    ),
    CapRow(
        "packages/core/src/crawlutron/vocabulary/limits.py",
        "WATCH_SWEEP_BATCH_SIZE",
        SAFETY,
        "due watches claimed per sweep tick so one sweep stays short",
    ),
    CapRow(
        "packages/core/src/crawlutron/vocabulary/limits.py",
        "DEFAULT_SEARCH_LIMIT",
        SAFETY,
        "results returned when a caller omits a search limit",
    ),
    CapRow(
        "packages/core/src/crawlutron/vocabulary/limits.py",
        "MAX_CHUNK_CHARS",
        SAFETY,
        "splits one oversized markdown section so a hostile page cannot return one unbounded chunk",
    ),
    CapRow(
        "packages/core/src/crawlutron/vocabulary/limits.py",
        "MAX_CHUNKS_PER_PAGE",
        SAFETY,
        "caps chunks per result so one hostile page cannot fan out unbounded chunk output",
    ),
)
