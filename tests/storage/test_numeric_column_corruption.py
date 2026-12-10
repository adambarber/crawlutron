"""Persisted numerics are total: a corrupt number drops its entry and logs, never the read.

The stored parse refuses the non-finite constants stdlib admits; every int coercion
refuses what still gets through (``1e999``, a REAL infinity column) by name.
"""

from __future__ import annotations

import logging

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.safety.json_safe import refuse_non_finite
from crawlutron.storage.job_store import CrawlJobState
from crawlutron.storage.job_store_collections import FrontierEntry, normalize_frontier
from crawlutron.storage.job_store_read import normalize_job_state
from safe_url.normalized_url import NormalizedUrl
from tests._job_harnesses import loaded_job, raw_job_row, seed_frontier
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical
from tests._policy_factories import job_store as make_store
from tests.storage._numeric_corruption import (
    _CHILD,
    _DEFAULT_STATS,
    _DEPTH,
    _HUGE,
    _OTHER,
    _ROOT,
    _record,
    _store_and_job,
    _update_row,
    _warnings,
)


def _write_stats(store, job_id: str, text: str) -> None:
    _update_row(store, job_id, "stats", text)


def _write_retries(store, job_id: str, text: str) -> None:
    _update_row(store, job_id, "transient_retries", text)


def _write_generation(store, job_id: str, value: object) -> None:
    _update_row(store, job_id, "generation", value)


def _write_in_flight(store, job_id: str, entries: str) -> None:
    _update_row(store, job_id, "in_flight", entries)


def _write_table_depth(store, job_id: str, depth: object) -> None:
    with raw_job_row(store) as connection:
        connection.execute(
            'INSERT INTO "crawl_job_frontier" (job_id, url, pos, depth) VALUES (?, ?, ?, ?)',
            (job_id, _CHILD, 99, depth),
        )


# --------------------------------------------------------------------------- the parse door


@pytest.mark.parametrize("token", ["Infinity", "-Infinity", "NaN"])
def test_the_parse_hook_refuses_every_non_finite_constant(token):
    with pytest.raises(ValueError, match="non-finite JSON number"):
        refuse_non_finite(token)


# --------------------------------------------------------------------------- stats


class TestNonFiniteStats:
    @pytest.mark.parametrize("token", ["Infinity", "-Infinity", "NaN"])
    def test_a_non_finite_token_does_not_crash_the_load(self, tmp_path, caplog, token):
        store, job = _store_and_job(tmp_path)
        _write_stats(store, job.job_id, '{"total_crawled": ' + token + "}")

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.stats == _DEFAULT_STATS
        assert _warnings(caplog) == ["job_store_column_corrupt"]

    def test_a_float_overflow_drops_only_its_own_key(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_stats(store, job.job_id, '{"total_crawled": 1e999, "total_failed": 3}')

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.stats["total_crawled"] == 0
        assert loaded.stats["total_failed"] == 3
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "stats.total_crawled"

    def test_a_text_spelling_keeps_its_historical_quiet_fallback(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_stats(store, job.job_id, '{"total_crawled": "not-a-number"}')

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.stats == _DEFAULT_STATS
        assert _warnings(caplog) == []

    def test_a_non_mapping_stats_column_reads_as_its_defaults(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_stats(store, job.job_id, "[1, 2]")

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.stats == _DEFAULT_STATS
        assert _warnings(caplog) == []

    @pytest.mark.parametrize("raw", ["true", '{"deep": 1}'], ids=["bool", "mapping"])
    def test_a_non_numeric_stat_keeps_its_historical_quiet_fallback(self, tmp_path, caplog, raw):
        store, job = _store_and_job(tmp_path)
        _write_stats(store, job.job_id, '{"total_crawled": ' + raw + "}")

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.stats == _DEFAULT_STATS
        assert _warnings(caplog) == []

    def test_the_status_projection_drops_a_non_finite_token_too(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_stats(store, job.job_id, '{"total_crawled": Infinity}')

        with caplog.at_level(logging.WARNING):
            status = store.status_row(job.job_id)

        assert status is not None
        assert status["stats"] == _DEFAULT_STATS
        assert _warnings(caplog) == ["job_store_column_corrupt"]


# --------------------------------------------------------------------------- transient retries


class TestNonFiniteRetries:
    def test_a_non_finite_token_does_not_crash_the_load(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_retries(store, job.job_id, '{"' + _CHILD + '": Infinity}')

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.transient_retries == {}
        assert _warnings(caplog) == ["job_store_column_corrupt"]

    def test_a_float_overflow_drops_only_its_own_entry(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_retries(store, job.job_id, '{"' + _CHILD + '": 2, "' + _OTHER + '": 1e999}')

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert {url.raw: count for url, count in loaded.transient_retries.items()} == {_CHILD: 2}
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "transient_retries"

    def test_a_non_numeric_retry_count_keeps_its_historical_quiet_drop(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_retries(store, job.job_id, '{"' + _CHILD + '": {"deep": 1}}')

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.transient_retries == {}
        assert _warnings(caplog) == []

    @pytest.mark.parametrize(
        ("corrupt", "expected_warnings"),
        [(float("inf"), ["persisted_numeric_corrupt"]), ({"deep": 1}, [])],
        ids=["non-finite", "not-a-number"],
    )
    def test_the_second_normalizing_layer_refuses_a_corrupt_retry(
        self, caplog, monkeypatch, corrupt, expected_warnings
    ):
        """A retry map built past the store read (the sibling construction site)."""
        job = CrawlJobState(job_id="second-layer", root_url=_ROOT, host_policy=UNRESTRICTED_HOST_POLICY)
        monkeypatch.setattr(
            job,
            "transient_retries",
            {NormalizedUrl(_CHILD, policy=UNRESTRICTED_HOST_POLICY): corrupt},
        )

        with caplog.at_level(logging.WARNING):
            normalized = normalize_job_state(job)

        assert normalized.transient_retries == {}
        assert _warnings(caplog) == expected_warnings


# --------------------------------------------------------------------------- generation


class TestNonFiniteGeneration:
    @pytest.mark.parametrize(
        "value",
        [float("inf"), float("-inf"), "Infinity", "NaN"],
        ids=["inf", "-inf", "inf-text", "nan-text"],
    )
    def test_a_non_finite_generation_reads_as_zero_not_a_crash(self, tmp_path, caplog, value):
        store, job = _store_and_job(tmp_path)
        _write_generation(store, job.job_id, value)

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.generation == 0
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "generation"


# --------------------------------------------------------------------------- in-flight record


class TestNonFiniteInFlight:
    def test_a_read_only_load_records_the_drop_for_the_next_persist(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_in_flight(store, job.job_id, '[{"url": "' + _CHILD + '", "depth": 1e999}]')

        with caplog.at_level(logging.WARNING):
            reloaded = store.reload_state(job.job_id)

        assert reloaded is not None
        assert reloaded.in_flight == []
        assert [url.raw for url in reloaded.frontier_removed] == [canonical(_CHILD).raw]
        assert _warnings(caplog) == ["frontier_entry_corrupt"]

        with caplog.at_level(logging.WARNING):
            store.save(reloaded)
            caplog.clear()
            store.reload_state(job.job_id)

        assert _warnings(caplog) == [], "the recorded drop must be repaired by the next persist"


# --------------------------------------------------------------------------- frontier depth


class TestFrontierDepth:
    @pytest.mark.parametrize("depth", [float("inf"), float("-inf")], ids=["inf", "-inf"])
    def test_a_non_finite_table_depth_is_dropped_not_raised(self, tmp_path, caplog, depth):
        store, job = _store_and_job(tmp_path)
        _write_table_depth(store, job.job_id, depth)

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert canonical(_CHILD) not in {entry.url for entry in loaded.frontier}
        assert _warnings(caplog) == ["frontier_entry_corrupt"]

    def test_a_nan_spelling_in_the_depth_column_is_refused_not_fallen_back(self, tmp_path, caplog):
        """NaN is the same non-finite class as infinity: it must not read as max_depth."""
        store, job = _store_and_job(tmp_path)
        _write_table_depth(store, job.job_id, "NaN")

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert canonical(_CHILD) not in {entry.url for entry in loaded.frontier}
        assert _warnings(caplog) == ["frontier_entry_corrupt"]

    def test_a_nan_json_literal_is_refused_at_the_parse(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_in_flight(store, job.job_id, '[{"url": "' + _CHILD + '", "depth": NaN}]')

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.in_flight == []
        assert _warnings(caplog) == ["job_store_column_corrupt"]

    @pytest.mark.parametrize(
        ("depth_json", "expected"),
        [
            ("2", 2),
            ("2.9", 2),
            ("-3", 0),
            ("true", _DEPTH),
            ("null", _DEPTH),
            ("1000", 1000),
            (str(_HUGE), _HUGE),
            ('"deep"', _DEPTH),
        ],
        ids=["int", "truncated-float", "negative", "bool", "null", "deep-valid", "huge-int", "text"],
    )
    def test_every_finite_depth_keeps_its_path(self, tmp_path, caplog, depth_json, expected):
        store, job = _store_and_job(tmp_path)
        _write_in_flight(store, job.job_id, '[{"url": "' + _CHILD + '", "depth": ' + depth_json + "}]")

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert {entry.url: entry.depth for entry in loaded.in_flight}[canonical(_CHILD)] == expected
        assert _warnings(caplog) == []

    def test_a_duplicate_entry_keeps_the_shallowest_and_drops_the_deeper(self):
        entries, dropped = normalize_frontier(
            [
                {"url": _CHILD, "depth": 5},
                {"url": _CHILD, "depth": 2},
                {"url": _CHILD, "depth": 9},
            ],
            root_url=None,
            policy=CrawlPolicy(),
            host_policy=UNRESTRICTED_HOST_POLICY,
        )

        assert [(entry.url.raw, entry.depth) for entry in entries] == [(_CHILD, 2)]
        assert dropped == [_CHILD]

    def test_a_non_list_frontier_reads_as_empty(self):
        entries, dropped = normalize_frontier(
            None, root_url=None, policy=CrawlPolicy(), host_policy=UNRESTRICTED_HOST_POLICY
        )

        assert (entries, dropped) == ([], [])


# --------------------------------------------------------------------------- distinguish


class TestDistinguish:
    def test_structural_json_corruption_keeps_the_row_miss(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_stats(store, job.job_id, "{not json")

        with caplog.at_level(logging.WARNING):
            assert store.load(job.job_id) is None

        assert _warnings(caplog) == ["job_store_load_corrupt"]

    def test_an_unrelated_type_error_propagates(self, tmp_path):
        """A read-path bug is not row corruption: the net must not swallow it."""

        def _boom(_row, _to_job, *, with_accumulators):
            raise TypeError("unrelated read-path bug")

        store = make_store(tmp_path / "jobs.db", row_to_job=_boom)
        job = store.create(_ROOT, CrawlPolicy())

        with pytest.raises(TypeError, match="unrelated read-path bug"):
            store.load(job.job_id)


# --------------------------------------------------------------------------- quiet


class TestQuiet:
    def test_a_normal_row_loads_with_no_storage_warning(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.stats == _DEFAULT_STATS
        assert _warnings(caplog) == []

    def test_a_valid_frontier_still_round_trips(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        seed_frontier(
            job,
            [
                FrontierEntry(url=canonical(_CHILD), depth=1),
                FrontierEntry(url=canonical(_OTHER), depth=_DEPTH),
            ],
        )
        store.save(job)

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert {entry.url.raw: entry.depth for entry in loaded.frontier} == {_CHILD: 1, _OTHER: _DEPTH}
        assert _warnings(caplog) == []
