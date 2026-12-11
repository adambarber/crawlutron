"""Persisted numerics are total: a corrupt number drops its entry and logs, never the read.

A stored document is parsed through the shared numeric hook; a refused document
reads as its column's default, and a live row is never hidden by one bad value.
"""

from __future__ import annotations

import logging

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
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

    def test_a_float_overflow_reads_the_whole_column_as_its_default(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_stats(store, job.job_id, '{"total_crawled": 1e999, "total_failed": 3}')

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.stats == _DEFAULT_STATS
        assert _record(caplog, "job_store_column_corrupt").__dict__["reason"] == "non-finite number"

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

    def test_a_float_overflow_reads_the_whole_column_as_its_default(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_retries(store, job.job_id, '{"' + _CHILD + '": 2, "' + _OTHER + '": 1e999}')

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.transient_retries == {}
        assert _record(caplog, "job_store_column_corrupt").__dict__["reason"] == "non-finite number"

    def test_a_non_numeric_retry_count_keeps_its_historical_quiet_drop(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_retries(store, job.job_id, '{"' + _CHILD + '": {"deep": 1}}')

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.transient_retries == {}
        assert _warnings(caplog) == []

    @pytest.mark.parametrize(
        ("corrupt", "expected_warnings"),
        [
            (float("inf"), ["persisted_numeric_corrupt"]),
            ({"deep": 1}, []),
            (True, ["persisted_numeric_corrupt"]),
        ],
        ids=["non-finite", "not-a-number", "bool"],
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

    @pytest.mark.parametrize("corrupt", [float("inf"), True], ids=["non-finite", "bool"])
    def test_the_second_normalizing_layer_redacts_every_payload_field(self, caplog, monkeypatch, corrupt):
        """Every payload field is pinned: the field name AND the url's redacted form."""
        secret = "https://example.test/child?token=SUPERSECRET"
        job = CrawlJobState(
            job_id="second-layer-payload", root_url=_ROOT, host_policy=UNRESTRICTED_HOST_POLICY
        )
        monkeypatch.setattr(
            job,
            "transient_retries",
            {NormalizedUrl(secret, policy=UNRESTRICTED_HOST_POLICY): corrupt},
        )

        with caplog.at_level(logging.WARNING):
            normalize_job_state(job)

        payload = _record(caplog, "persisted_numeric_corrupt").__dict__
        assert payload["field"] == "transient_retries"
        assert payload["url"] == "https://example.test/child?token=[REDACTED]"


class TestBoolRetries:
    @pytest.mark.parametrize("raw", ["true", "false"], ids=["true", "false"])
    def test_a_bool_retry_count_is_corrupt_not_a_count(self, tmp_path, caplog, raw):
        store, job = _store_and_job(tmp_path)
        _write_retries(store, job.job_id, '{"' + _CHILD + '": ' + raw + "}")

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert loaded.transient_retries == {}
        assert _record(caplog, "persisted_numeric_corrupt").__dict__["field"] == "transient_retries"

    @pytest.mark.parametrize("count", [0, 1, 7])
    def test_a_real_retry_count_loads_unchanged(self, tmp_path, caplog, count):
        store, job = _store_and_job(tmp_path)
        _write_retries(store, job.job_id, '{"' + _CHILD + '": ' + str(count) + "}")

        with caplog.at_level(logging.WARNING):
            loaded = loaded_job(store, job.job_id)

        assert {url.raw: attempts for url, attempts in loaded.transient_retries.items()} == {_CHILD: count}
        assert _warnings(caplog) == []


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
    def test_a_read_only_load_repairs_the_column_on_the_next_persist(self, tmp_path, caplog):
        store, job = _store_and_job(tmp_path)
        _write_in_flight(store, job.job_id, '[{"url": "' + _CHILD + '", "depth": 1e999}]')

        with caplog.at_level(logging.WARNING):
            reloaded = store.reload_state(job.job_id)

        assert reloaded is not None
        assert reloaded.in_flight == []
        assert _warnings(caplog) == ["job_store_column_corrupt"]

        with caplog.at_level(logging.WARNING):
            store.save(reloaded)
            caplog.clear()
            store.reload_state(job.job_id)

        assert _warnings(caplog) == [], "the recorded drop must be repaired by the next persist"
        with raw_job_row(store) as connection:
            stored = connection.execute(
                "SELECT in_flight FROM crawl_jobs WHERE job_id = ?", (job.job_id,)
            ).fetchone()
        assert stored[0] == "[]", "the repair rewrites the in-flight column wholesale"


# --------------------------------------------------------------------------- stored parse


def test_a_nan_json_literal_is_refused_at_the_parse(tmp_path, caplog):
    store, job = _store_and_job(tmp_path)
    _write_in_flight(store, job.job_id, '[{"url": "' + _CHILD + '", "depth": NaN}]')

    with caplog.at_level(logging.WARNING):
        loaded = loaded_job(store, job.job_id)

    assert loaded.in_flight == []
    assert _warnings(caplog) == ["job_store_column_corrupt"]


def test_a_duplicate_entry_keeps_the_shallowest_and_drops_the_deeper():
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


def test_a_non_list_frontier_reads_as_empty():
    entries, dropped = normalize_frontier(
        None, root_url=None, policy=CrawlPolicy(), host_policy=UNRESTRICTED_HOST_POLICY
    )

    assert (entries, dropped) == ([], [])


# --------------------------------------------------------------------------- distinguish


class TestDistinguish:
    def test_a_structural_policy_corruption_keeps_the_row_miss(self, tmp_path, caplog):
        """The row net still owns identity columns: a policy that is not JSON is no job."""
        store, job = _store_and_job(tmp_path)
        _update_row(store, job.job_id, "policy", "{not json")

        with caplog.at_level(logging.WARNING):
            assert store.load(job.job_id) is None

        assert _warnings(caplog) == ["job_store_load_corrupt"]

    def test_a_policy_past_the_parser_stack_is_a_row_miss_not_a_crash(self, tmp_path, caplog):
        """A stored policy is TEXT nothing bounded at write: depth is refused, not raised."""
        store, job = _store_and_job(tmp_path)
        _update_row(store, job.job_id, "policy", "[" * 100_000 + "]" * 100_000)

        with caplog.at_level(logging.WARNING):
            assert store.load(job.job_id) is None

        assert _warnings(caplog) == ["job_store_load_corrupt"]

    def test_a_non_finite_policy_number_is_a_row_miss(self, tmp_path, caplog):
        """Infinity in an identity column is corruption: it never reaches read_policy."""
        store, job = _store_and_job(tmp_path)
        _update_row(store, job.job_id, "policy", '{"limits": {"max_pages": Infinity}}')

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
