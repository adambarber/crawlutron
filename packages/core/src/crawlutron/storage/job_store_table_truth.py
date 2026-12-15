"""Table truth: a stored row as the item shape the live collection holds.

The digest seam compares a live batch against these rows, so every stored value
reads through the same JSON door the load uses and both sides digest one domain.
"""

from __future__ import annotations

import logging
import sqlite3

from crawlutron.models.json_value import JsonValue
from crawlutron.safety.json_safe import ParseRefused, parse_stored_json
from safe_url.host_policy import HostPolicy, allow_private_targets

from .job_store_collections import (
    FrontierEntryDict,
    _entry_priority,
    _finite_priority,
    _frontier_item,
    _FrontierPriorityRefused,
)
from .url_admission_memo import admit_url

_logger = logging.getLogger(__name__)


def _stored_object(text: str, column: str) -> dict[str, JsonValue]:
    """One stored object column through the JSON door, or a refusal naming the column."""
    payload = parse_stored_json(text)
    if not isinstance(payload, dict):
        raise ValueError(f"stored {column} payload is not an object")
    return payload


def _stored_table_item(text: str) -> dict[str, JsonValue] | str:
    """A stored results row for table truth; a refused payload keeps its raw text.

    Raw text digests unlike any live result, so the mismatch resyncs the table
    from the live history instead of crashing the save (the pre-door shape).
    """
    try:
        return _stored_object(text, "results")
    except (ParseRefused, ValueError) as exc:
        _logger.warning("job_store_save_corrupt", extra={"error": str(exc)})
        return text


def _table_row_items(
    collection: str, row: sqlite3.Row, host_policy: HostPolicy
) -> FrontierEntryDict | dict[str, JsonValue] | str:
    """One DB row as the same item shape the live collection holds, so
    digest comparison across the table boundary is exact."""
    if collection == "results":
        return _stored_table_item(row["payload"])
    if collection == "visited":
        return row["url"]
    return _stored_frontier_table_item(row, host_policy)


def _stored_frontier_table_item(row: sqlite3.Row, host_policy: HostPolicy) -> FrontierEntryDict | str:
    """A stored frontier row for table truth; a refused priority keeps its raw text.

    Raw text digests unlike any live entry, so the mismatch resyncs the frontier
    from the live queue instead of crashing the save (the results branch's shape).
    """
    try:
        item = _stored_frontier_item(row, host_policy)
        _entry_priority(item)
        return item
    except _FrontierPriorityRefused as exc:
        _logger.warning("job_store_save_corrupt", extra={"error": str(exc)})
        return f"{row['url']!r} depth={row['depth']!r} priority={row['priority']!r}"


def _stored_frontier_item(row: sqlite3.Row, host_policy: HostPolicy) -> FrontierEntryDict:
    """One stored row as the shared item shape; a refused priority stays raw.

    The URL is re-admitted through the same memoized door the load uses, while
    a refused priority reaches ``normalize_frontier``'s per-entry drop arm.
    """
    url = admit_url(row["url"], host_policy, allow_private_targets())
    if url is None:
        return {"url": row["url"], "depth": row["depth"]}
    try:
        priority = _finite_priority(row["priority"])
    except _FrontierPriorityRefused:
        return {"url": url.raw, "depth": row["depth"], "priority": row["priority"]}
    return _frontier_item(url, row["depth"], priority)
