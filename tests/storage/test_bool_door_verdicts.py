"""The three row-read doors disagree on a bool by design; each verdict is pinned.

Aligning them would be a wire change, not a cleanup, so these rows freeze the
current divergence instead.
"""

from __future__ import annotations

import logging
import math
from typing import cast

import pytest

from crawlutron.storage.job_store import CrawlJobState
from crawlutron.storage.job_store_lease import claim_stamp, stamp_or_warn
from crawlutron.storage.job_store_state import CrawlJobRow
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, deployment_tier
from tests.storage._numeric_corruption import _record, _store_and_job, _update_row, _warnings

#: One complete declared row, so a test varies exactly the field it is about.
_DECLARED_ROW: CrawlJobRow = {
    "job_id": "declared-row",
    "kind": "whole_site",
    "owner": "",
    "root_url": "https://example.test/root",
    "policy": {},
    "status": "pending",
    "frontier": [],
    "visited": [],
    "results": [],
    "created_at": 0.0,
    "updated_at": 0.0,
    "error": None,
    "stats": {},
    "in_flight": [],
    "transient_retries": {},
    "claimed_by": None,
    "claimed_at": None,
    "generation": 0,
}


def _warned(caplog, field: str) -> bool:
    return any(
        r.getMessage() == "persisted_numeric_corrupt" and r.__dict__.get("field") == field
        for r in caplog.records
    )


@pytest.mark.parametrize("value", [True, False], ids=["true", "false"])
def test_the_timestamp_door_repairs_a_bool_to_its_default_with_a_warning(caplog, value):
    """created_at=True is 0.0 + a warning: the timestamp door never admits a bool as 1.0."""
    row = cast(CrawlJobRow, {**_DECLARED_ROW, "created_at": value})

    with caplog.at_level(logging.WARNING):
        state = CrawlJobState.from_json(row, host_policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())

    assert state.created_at == 0.0
    assert _warned(caplog, "created_at")


@pytest.mark.parametrize("value", [True, False], ids=["true", "false"])
def test_the_lease_stamp_door_reads_a_bool_as_undated_and_quiet(caplog, value):
    """claimed_at=True is None with NO warning: a bool is not a numeric stamp to complain about."""
    with caplog.at_level(logging.WARNING):
        stamp = stamp_or_warn(value, field="claimed_at")

    assert stamp is None
    assert _warnings(caplog) == []


@pytest.mark.parametrize("value", [True, False], ids=["true", "false"])
def test_the_count_door_drops_a_bool_with_a_warning(caplog, value):
    """retries/generation=True is a named refusal, logged and dropped -- never a count of 1."""
    row = cast(CrawlJobRow, {**_DECLARED_ROW, "generation": value})

    with caplog.at_level(logging.WARNING):
        state = CrawlJobState.from_json(row, host_policy=UNRESTRICTED_HOST_POLICY, tier=deployment_tier())

    assert state.generation == 0
    assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "generation"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (True, -math.inf),
        (False, -math.inf),
        (1, 1.0),
        (2.5, 2.5),
        (float("inf"), -math.inf),
        ("not-a-time", -math.inf),
    ],
    ids=["true", "false", "one", "real", "inf", "text"],
)
def test_the_lease_stamp_door_reads_a_bool_as_no_instant(raw, expected):
    """The SQL form of the stamp door the lease predicates compare through: a bool
    is infinitely old, never epoch 1s (the ``one``/``real`` rows are the control that
    this is no constant). SQLite binds a bool as INTEGER first, so only this door sees one.
    """
    assert claim_stamp(raw) == expected


@pytest.mark.parametrize("raw", ["true", "false"], ids=["true", "false"])
def test_a_stored_bool_retry_is_dropped_with_a_warning(tmp_path, caplog, raw):
    """round-trip: a bool in the retry column never loads as a count of 1 or 0."""
    store, job = _store_and_job(tmp_path)
    _update_row(store, job.job_id, "transient_retries", '{"https://example.test/child": ' + raw + "}")

    with caplog.at_level(logging.WARNING):
        loaded = store.load(job.job_id)
        store.close()

    assert loaded is not None and loaded.transient_retries == {}
    assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "transient_retries"
