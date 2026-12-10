"""A persisted frontier depth that cannot be coerced drops one entry, never the read.

Priority refuses the whole row; depth is entry-local, so it logs and drops the row.
NaN, text and finite depths keep the fallback path, and a huge int is not infinity.
"""

from __future__ import annotations

import logging
import pathlib

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.json_value import JsonValue
from crawlutron.storage.job_store_collections import normalize_frontier
from safe_url.normalized_url import NormalizedUrl
from tests._job_harnesses import loaded_job, make_job_store, raw_job_row
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

_ROOT = "https://example.test/root"
_CHILD = "https://example.test/child"
_DEPTH = 4
_HUGE = 10**400

#: A depth bound so a fallback is a policy value, not the default 0.
_DEPTH_POLICY: dict[str, JsonValue] = {"limits": {"max_depth": _DEPTH}}


def _store_and_job(tmp_path: pathlib.Path):
    store = make_job_store(str(tmp_path))
    return store, store.create(_ROOT, _DEPTH_POLICY)


def _write_table_depth(store, job_id: str, depth: object) -> None:
    """A frontier row with an arbitrary depth: the write path refuses this shape."""
    with raw_job_row(store) as connection:
        connection.execute(
            'INSERT INTO "crawl_job_frontier" (job_id, url, pos, depth) VALUES (?, ?, ?, ?)',
            (job_id, _CHILD, 99, depth),
        )


def _write_in_flight_depth(store, job_id: str, depth_json: str) -> None:
    payload = f'[{{"url": "{_CHILD}", "depth": {depth_json}}}]'
    with raw_job_row(store) as connection:
        connection.execute("UPDATE crawl_jobs SET in_flight = ? WHERE job_id = ?", (payload, job_id))


def _warnings(caplog) -> list[str]:
    """The storage layer's warnings: ambient deployment warnings are not this test's subject."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and record.name.startswith("crawlutron.storage")
    ]


def _depths(entries) -> dict[NormalizedUrl, int]:
    return {entry.url: entry.depth for entry in entries}


@pytest.mark.parametrize("depth", [float("inf"), float("-inf")], ids=["inf", "-inf"])
def test_a_non_finite_table_depth_is_dropped_not_raised(tmp_path, caplog, depth):
    store, job = _store_and_job(tmp_path)
    _write_table_depth(store, job.job_id, depth)

    with caplog.at_level(logging.WARNING):
        loaded = store.load(job.job_id)

    assert loaded is not None
    assert canonical(_CHILD) not in {entry.url for entry in loaded.frontier}
    assert _warnings(caplog) == ["frontier_entry_corrupt"]


def test_a_non_finite_in_flight_depth_is_dropped_and_logged(tmp_path, caplog):
    store, job = _store_and_job(tmp_path)
    _write_in_flight_depth(store, job.job_id, "Infinity")

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert loaded.in_flight == []
    assert _warnings(caplog) == ["frontier_entry_corrupt"]


def test_the_dropped_entry_is_deleted_from_the_table_on_the_next_save(tmp_path, caplog):
    store, job = _store_and_job(tmp_path)
    _write_table_depth(store, job.job_id, float("inf"))
    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    store.save(loaded)

    with raw_job_row(store) as connection:
        urls = [
            row[0]
            for row in connection.execute(
                'SELECT url FROM "crawl_job_frontier" WHERE job_id = ?', (job.job_id,)
            )
        ]
    assert _CHILD not in urls


@pytest.mark.parametrize(
    ("depth_json", "expected"),
    [
        ("NaN", _DEPTH),
        ('"deep"', _DEPTH),
        ("true", _DEPTH),
        ("null", _DEPTH),
        ("2", 2),
        ("2.9", 2),
        ("-3", 0),
        (str(_HUGE), _HUGE),
    ],
    ids=["nan", "text", "bool", "null", "int", "truncated-float", "negative", "huge-int"],
)
def test_every_other_depth_keeps_its_existing_path(tmp_path, caplog, depth_json, expected):
    """The quiet matrix: only infinity is refused; a huge int is a valid depth."""
    store, job = _store_and_job(tmp_path)
    _write_in_flight_depth(store, job.job_id, depth_json)

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert _depths(loaded.in_flight)[canonical(_CHILD)] == expected
    assert _warnings(caplog) == []


def test_a_normalize_call_refuses_infinity_by_name_and_still_keeps_the_siblings():
    """The refusal is per entry: the two usable rows survive it."""
    entries, dropped = normalize_frontier(
        [
            {"url": "https://example.test/a", "depth": 1},
            {"url": "https://example.test/b", "depth": float("inf")},
            {"url": "https://example.test/c", "depth": 2},
        ],
        root_url=None,
        policy=CrawlPolicy(),
        host_policy=UNRESTRICTED_HOST_POLICY,
    )

    assert [entry.depth for entry in entries] == [1, 2]
    assert dropped == ["https://example.test/b"]
