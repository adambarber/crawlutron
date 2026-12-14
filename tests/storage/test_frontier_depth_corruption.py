"""A persisted frontier depth the column cannot hold drops one entry, never the read.

The bound is storage-representability, not policy: a huge int is refused by name
like infinity, and only a live entry at that depth is a bug that raises.
"""

from __future__ import annotations

import logging
import pathlib
import sqlite3

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.json_value import JsonValue
from crawlutron.storage.job_store_collections import FrontierEntry, normalize_frontier
from safe_url.normalized_url import NormalizedUrl
from tests._job_harnesses import loaded_job, make_job_store, raw_job_row
from tests._job_store_doubles import stored_frontier
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

_ROOT = "https://example.test/root"
_CHILD = "https://example.test/child"
_DEPTH = 4
_HUGE = 10**400
_WIDEST = 2**63 - 1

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


def test_a_non_finite_in_flight_depth_is_refused_at_the_parse(tmp_path, caplog):
    store, job = _store_and_job(tmp_path)
    _write_in_flight_depth(store, job.job_id, "Infinity")

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert loaded.in_flight == []
    assert _warnings(caplog) == ["job_store_column_corrupt"]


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
        ('"deep"', _DEPTH),
        ("true", _DEPTH),
        ("null", _DEPTH),
        ("2", 2),
        ("2.9", 2),
        ("-3", 0),
        (str(_WIDEST), _WIDEST),
    ],
    ids=["text", "bool", "null", "int", "truncated-float", "negative", "widest-int"],
)
def test_every_other_depth_keeps_its_existing_path(tmp_path, caplog, depth_json, expected):
    """The quiet matrix: a depth the column holds keeps its existing path.

    Killer mutant: make the ceiling exclusive at ``_WIDEST`` -- the widest
    storable depth is the off-by-one this row pins and must stay quiet."""
    store, job = _store_and_job(tmp_path)
    _write_in_flight_depth(store, job.job_id, depth_json)

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert _depths(loaded.in_flight)[canonical(_CHILD)] == expected
    assert _warnings(caplog) == []


@pytest.mark.parametrize("route", ["table", "in-flight"], ids=["table", "in-flight"])
def test_a_negative_zero_depth_is_kept_at_zero_on_both_routes(tmp_path, caplog, route):
    """-0.0 is falsy but finite: it stays an entry at depth 0, never the fallback."""
    store, job = _store_and_job(tmp_path)
    with caplog.at_level(logging.WARNING):
        if route == "table":
            # INTEGER affinity stores -0.0 as integer 0; only in-flight carries the true float.
            _write_table_depth(store, job.job_id, -0.0)
            loaded = store.load(job.job_id)
            assert loaded is not None
            depths = _depths(loaded.frontier)
        else:
            _write_in_flight_depth(store, job.job_id, "-0.0")
            depths = _depths(loaded_job(store, job.job_id).in_flight)

    assert depths[canonical(_CHILD)] == 0
    assert _warnings(caplog) == []


@pytest.mark.parametrize("depth", [float("nan"), None], ids=["nan", "null"])
def test_a_null_table_depth_is_refused_by_the_not_null_column(tmp_path, depth):
    """SQLite stores NaN as NULL and the depth column refuses NULL, so the type
    guard is reached only by a JSON null (the [null] row above), never a table."""
    store, job = _store_and_job(tmp_path)

    with pytest.raises(sqlite3.IntegrityError):
        _write_table_depth(store, job.job_id, depth)


def test_an_overflowing_in_flight_depth_is_refused_at_the_parse(tmp_path, caplog):
    """1e400 is a non-finite literal: the shared hook refuses the document by name."""
    store, job = _store_and_job(tmp_path)
    _write_in_flight_depth(store, job.job_id, "1e400")

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert loaded.in_flight == []
    assert _warnings(caplog) == ["job_store_column_corrupt"]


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


@pytest.mark.parametrize(
    "depth_json",
    [str(10**30), "9" * 40, "1e30", str(2**63), str(_HUGE)],
    ids=["big-int", "digit-string", "float-literal", "first-unstorable", "past-int64"],
)
def test_an_in_flight_depth_past_the_column_is_refused_by_name(tmp_path, caplog, depth_json):
    """A huge int is not a depth: the read drops one entry and names the refusal.

    Killer mutant: drop the ceiling from ``_entry_depth`` -- every shape here
    survives the load and the crash moves to the next save.
    """
    store, job = _store_and_job(tmp_path)
    _write_in_flight_depth(store, job.job_id, depth_json)

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert loaded.in_flight == []
    assert _warnings(caplog) == ["frontier_entry_corrupt"]


def test_a_refused_in_flight_depth_never_reaches_the_frontier_write(tmp_path, caplog):
    """The runner's requeue cannot carry an unstorable depth into the next save.

    Killer mutant: drop the ceiling from ``_entry_depth`` -- the save then raises
    the untyped ``OverflowError`` instead of naming ``frontier_entry_corrupt``.
    """
    store, job = _store_and_job(tmp_path)
    _write_in_flight_depth(store, job.job_id, str(10**30))

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    loaded.frontier.extend(loaded.in_flight)
    loaded.frontier.append(FrontierEntry(url=canonical(_CHILD), depth=0))
    store.save(loaded)

    assert stored_frontier(store, job.job_id) == [canonical(_ROOT).raw, canonical(_CHILD).raw]
    assert _warnings(caplog) == ["frontier_entry_corrupt"]


def test_the_widest_storable_table_depth_loads_unchanged(tmp_path, caplog):
    """2**63 - 1 is the last depth the column holds, and it is a real entry.

    Killer mutant: make the ceiling strict at ``_WIDEST`` -- this row reds
    while every smaller depth still passes.
    """
    store, job = _store_and_job(tmp_path)
    _write_table_depth(store, job.job_id, _WIDEST)

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert _depths(loaded.frontier)[canonical(_CHILD)] == _WIDEST
    assert _warnings(caplog) == []


@pytest.mark.parametrize(
    "depth",
    [10**30, 2**63, "9" * 40, 2.9, -1, True],
    ids=["big-int", "first-unstorable", "digit-string", "float", "negative", "bool"],
)
def test_a_live_entry_at_an_unstorable_depth_is_a_named_bug(depth):
    """A persisted huge depth is dropped; a live one is a bug and must raise.

    Killer mutant: fence only ``priority`` in ``__post_init__`` -- the entry
    builds with an unstorable depth and the crash lands on the next save.
    """
    with pytest.raises(ValueError, match="depth"):
        FrontierEntry(url=canonical(_CHILD), depth=depth)


@pytest.mark.parametrize("depth", [0, 20, _WIDEST], ids=["zero", "policy-ceiling", "widest"])
def test_a_live_entry_at_a_storable_depth_is_kept(depth):
    """The live fence accepts exactly what the read path accepts.

    Killer mutant: fence the constructor at the policy ceiling (20) -- the
    widest row reds with a ``ValueError`` where the read path keeps the entry.
    """
    assert FrontierEntry(url=canonical(_CHILD), depth=depth).depth == depth


@pytest.mark.parametrize("depth", [10**30, 2**63], ids=["big-int", "first-unstorable"])
def test_a_normalize_call_refuses_a_depth_past_the_column_by_name(depth):
    """The refusal is per entry: the two usable rows survive a huge sibling."""
    entries, dropped = normalize_frontier(
        [
            {"url": "https://example.test/a", "depth": 1},
            {"url": "https://example.test/b", "depth": depth},
            {"url": "https://example.test/c", "depth": 2},
        ],
        root_url=None,
        policy=CrawlPolicy(),
        host_policy=UNRESTRICTED_HOST_POLICY,
    )

    assert [entry.depth for entry in entries] == [1, 2]
    assert dropped == ["https://example.test/b"]
