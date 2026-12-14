"""A persisted frontier depth the column cannot hold drops one entry, never the read.

The bound is storage-representability, not policy: a huge int is refused by name
like infinity, and only a live entry at that depth is a bug that raises.
"""

from __future__ import annotations

import json
import logging
import pathlib
import sqlite3

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.json_value import JsonValue
from crawlutron.storage.job_store_collections import FrontierEntry, normalize_frontier
from crawlutron.storage.migrations.manifest import INT64_EXCLUSIVE_BOUND
from safe_url.normalized_url import NormalizedUrl
from tests._job_harnesses import loaded_job, make_job_store, raw_job_row
from tests._job_store_doubles import stored_frontier
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

_ROOT = "https://example.test/root"
_CHILD = "https://example.test/child"
_GOOD = "https://example.test/good"
_OTHER = "https://example.test/other"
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


def _write_in_flight_entries(store, job_id: str, entries: list[dict[str, object]]) -> None:
    with raw_job_row(store) as connection:
        connection.execute(
            "UPDATE crawl_jobs SET in_flight = ? WHERE job_id = ?",
            (json.dumps(entries), job_id),
        )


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


@pytest.mark.parametrize("route", ["load", "reload"], ids=["load", "reload-state"])
def test_a_non_numeric_priority_drops_one_entry_not_the_job(tmp_path, caplog, route):
    """A corrupt priority is one refused entry, never an unreadable job.

    Killer mutant: move ``_entry_priority`` outside the arm -- the refusal
    escapes ``normalize_frontier`` and both read routes answer ``None``.
    """
    store, job = _store_and_job(tmp_path)
    _write_in_flight_entries(
        store,
        job.job_id,
        [
            {"url": _GOOD, "depth": 2, "priority": 1.5},
            {"url": _CHILD, "depth": 3, "priority": "not-a-number"},
        ],
    )

    with caplog.at_level(logging.WARNING):
        loaded = store.load(job.job_id) if route == "load" else store.reload_state(job.job_id)

    assert loaded is not None, f"{route} answered no row: the whole job was unreadable"
    entries = {entry.url: entry for entry in loaded.in_flight}
    assert canonical(_CHILD) not in entries, "a refused priority was clamped, not dropped"
    assert entries[canonical(_GOOD)].depth == 2
    assert entries[canonical(_GOOD)].priority == 1.5
    assert _warnings(caplog) == ["frontier_entry_corrupt"]


def test_a_valid_finite_priority_keeps_its_entry(tmp_path, caplog):
    """A finite numeric priority is a score, the widest INTEGER value included.

    Killer mutant: widen the priority refusal to every number -- this row reds
    while the corrupt-priority row still passes.
    """
    store, job = _store_and_job(tmp_path)
    _write_in_flight_entries(store, job.job_id, [{"url": _CHILD, "depth": 1, "priority": _WIDEST}])

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    entry = {item.url: item for item in loaded.in_flight}[canonical(_CHILD)]
    assert entry.priority == float(_WIDEST)
    assert _warnings(caplog) == []


def test_the_two_refusals_and_a_corrupt_document_stay_distinct(tmp_path, caplog):
    """A priority refusal and a depth refusal drop their own entry; one good survives.

    Killer mutant: catch only the depth refusal -- the priority refusal escapes
    the arm and the whole job reads as no row, so the survivor assertion reds.
    """
    store, job = _store_and_job(tmp_path)
    _write_in_flight_entries(
        store,
        job.job_id,
        [
            {"url": _GOOD, "depth": 2, "priority": 1.5},
            {"url": _CHILD, "depth": 3, "priority": "not-a-number"},
            {"url": _OTHER, "depth": 10**30, "priority": 0.5},
        ],
    )

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    entries = {entry.url: entry for entry in loaded.in_flight}
    assert set(entries) == {canonical(_GOOD)}
    assert entries[canonical(_GOOD)].depth == 2
    assert _warnings(caplog) == ["frontier_entry_corrupt", "frontier_entry_corrupt"]


def test_a_genuinely_corrupt_in_flight_document_is_refused_at_the_column(tmp_path, caplog):
    """Invalid JSON is a refused column, distinct from a refused entry.

    Killer mutant: catch ``ValueError`` widely enough around the parse to return
    a half-read list instead of the column's named refusal.
    """
    store, job = _store_and_job(tmp_path)
    with raw_job_row(store) as connection:
        connection.execute(
            "UPDATE crawl_jobs SET in_flight = ? WHERE job_id = ?", ("not a document", job.job_id)
        )

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert loaded.in_flight == []
    assert _warnings(caplog) == ["job_store_column_corrupt"]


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
    """A depth past the column is not a depth: the read drops one entry.

    Killer mutant: clamp at the ceiling -- the entry survives at depth
    9223372036854775807 and ``assert loaded.in_flight == []`` reds.
    """
    store, job = _store_and_job(tmp_path)
    _write_in_flight_depth(store, job.job_id, depth_json)

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert loaded.in_flight == []
    assert _warnings(caplog) == ["frontier_entry_corrupt"]


def test_a_refused_in_flight_depth_never_reaches_the_frontier_write(tmp_path, caplog):
    """The runner's requeue cannot carry an unstorable depth into the next save.

    Killer mutant: drop both depth fences -- ``store.save(loaded)`` then raises
    ``OverflowError: Python int too large to convert to SQLite INTEGER``.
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


def test_the_table_depth_at_the_column_bound_is_dropped(tmp_path, caplog):
    """The table route refuses the first unstorable depth, not only the quiet one.

    Killer mutant: move the ceiling to ``>`` -- the bound-depth row survives the
    table read and this row reds.
    """
    store, job = _store_and_job(tmp_path)
    _write_table_depth(store, job.job_id, float(INT64_EXCLUSIVE_BOUND))

    with caplog.at_level(logging.WARNING):
        loaded = store.load(job.job_id)

    assert loaded is not None
    assert canonical(_CHILD) not in {entry.url for entry in loaded.frontier}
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
    ("depth", "kept"),
    [(INT64_EXCLUSIVE_BOUND - 1, True), (INT64_EXCLUSIVE_BOUND, False)],
    ids=["last-storable", "first-unstorable"],
)
def test_the_normalize_fence_is_symmetric_at_the_column_bound(depth, kept):
    """The storage bound is exact: ``bound - 1`` stays and ``bound`` drops.

    Killer mutant: move the ceiling one way or the other -- ``>`` keeps
    ``bound`` and ``>= bound - 1`` drops ``bound - 1``; exactly one id reds.
    """
    entries, dropped = normalize_frontier(
        [{"url": _CHILD, "depth": depth}],
        root_url=None,
        policy=CrawlPolicy(),
        host_policy=UNRESTRICTED_HOST_POLICY,
    )

    assert bool(entries) is kept
    assert dropped == ([] if kept else [_CHILD])
    if kept:
        assert entries[0].depth == depth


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
