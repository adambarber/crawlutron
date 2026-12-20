"""Sitemap seed fetches: pipeline seed consumers fail soft; admission raises
FAILURE/CRASHED and returns no candidates on TIMED_OUT (#2404, #2410)."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import replace

import pytest

from crawlutron.admission import admission as admission_module
from crawlutron.admission.admission import JobAdmissionContext, fetch_job_sitemap_candidates
from crawlutron.admission.policy import PolicyTier
from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.json_value import JsonValue
from crawlutron.orchestration import request_pipeline as rp
from crawlutron.orchestration.request_pipeline import PipelineState
from crawlutron.service import effects, job_runner
from crawlutron.service.effects import EffectContainer
from crawlutron.service.errors import DomainError
from crawlutron.transport.content_cache import ContentCache
from tests._fetch_doubles import FetcherDouble
from tests._job_drivers import _seed_job, drive_job
from tests._job_harnesses import ScriptedExecute, make_job_store
from tests._policy_factories import canonical
from tests._recursive_harnesses import _allowed_url as _allows
from tests._recursive_harnesses import drive_recursive_crawl, make_crawl_task
from tests._result_builders import engine_result
from tests._sitemap_pipeline_harness import build_pipeline_state

_SEEDED_POLICY: dict[str, JsonValue] = {
    "limits": {"max_depth": 1, "max_pages": 10, "respect_robots": False},
    "discovery": {"sitemaps": True},
}


def _job_context(*, timeout_seconds: float | None = None) -> JobAdmissionContext:
    context = JobAdmissionContext.create(
        CrawlPolicy(), PolicyTier.model_defaults(), CrawlerSettings.from_mapping({})
    )
    return context if timeout_seconds is None else replace(context, timeout_seconds=timeout_seconds)


def _state(tmp_path, urls: list[str]) -> PipelineState:
    jobs = [make_crawl_task(index, url) for index, url in enumerate(urls)]
    return build_pipeline_state(
        payload_url=jobs[0].normalized_url.raw,
        url_pairs=[(job.original_url, job.normalized_url) for job in jobs],
        policy=CrawlPolicy.model_validate(_SEEDED_POLICY),
        settings=CrawlerSettings.from_mapping({}),
        fetcher=FetcherDouble(lambda *_: (200, b"<html>ok</html>", "text/html")),
        content_cache=ContentCache(tmp_path / "content-cache"),
    )


def _crawled_urls(envelope) -> set[str]:
    return {result.normalized_url.raw for result in envelope["results"] if result.normalized_url is not None}


async def test_one_failing_seed_fetch_returns_the_other_jobs_seeds(tmp_path, monkeypatch, caplog):
    """Mutant: removing the catch in _seeds_for_job aborts the two-job seed gather."""
    state = _state(tmp_path, ["site.example", "other.example"])
    other_seed = canonical("http://other.example/seed")

    async def fake_fetch(fetcher, sitemap_url, timeout_seconds, *, host_policy, **_kwargs):
        if sitemap_url.host == "site.example":
            raise RuntimeError("sitemap fetch exploded")
        return {(other_seed, None)}

    monkeypatch.setattr(rp, "fetch_sitemap_urls", fake_fetch)
    with caplog.at_level("WARNING"):
        envelope = await rp.run_crawl_request(state)
    crawled = _crawled_urls(envelope)
    assert other_seed.raw in crawled
    assert any(record.getMessage() == "sitemap_seed_fetch_failed" for record in caplog.records)


async def test_seed_gather_suppresses_one_jobs_exception_and_keeps_siblings(tmp_path, monkeypatch):
    """Mutant: gather without return_exceptions raises the sibling job's exception."""
    state = _state(tmp_path, ["site.example", "other.example"])
    other_seed = canonical("http://other.example/seed")
    real_admit = rp.admit_or_none

    def flaky_admit(url: str, *, policy):
        if "site.example/sitemap.xml" in url:
            raise RuntimeError("one job failed")
        return real_admit(url, policy=policy)

    async def fake_fetch(fetcher, sitemap_url, timeout_seconds, *, host_policy, **_kwargs):
        return {(other_seed, None)}

    monkeypatch.setattr(rp, "admit_or_none", flaky_admit)
    monkeypatch.setattr(rp, "fetch_sitemap_urls", fake_fetch)
    envelope = await rp.run_crawl_request(state)
    assert other_seed.raw in _crawled_urls(envelope)


async def test_seed_gather_propagates_cancellation(tmp_path, monkeypatch):
    """Mutant: catching BaseException swallows CancelledError instead of re-raising it."""
    state = _state(tmp_path, ["site.example"])

    async def cancelled_fetch(*_args, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(rp, "fetch_sitemap_urls", cancelled_fetch)
    with pytest.raises(asyncio.CancelledError):
        await rp.run_crawl_request(state)


async def test_successful_sitemap_seed_is_returned_unchanged(tmp_path, monkeypatch):
    """Quiet: a successful seed fetch still returns its admitted seed."""
    state = _state(tmp_path, ["site.example"])
    seed = canonical("http://site.example/page")

    async def fake_fetch(fetcher, sitemap_url, timeout_seconds, *, host_policy, **_kwargs):
        return {(seed, None)}

    monkeypatch.setattr(rp, "fetch_sitemap_urls", fake_fetch)
    envelope = await rp.run_crawl_request(state)
    assert seed.raw in _crawled_urls(envelope)


async def test_seed_filter_failure_logs_its_own_event_and_keeps_candidates(tmp_path, monkeypatch, caplog):
    """Mutant: borrowing the fetch event hides a freshness failure and drops its seeds."""
    state = _state(tmp_path, ["site.example"])
    seed = canonical("http://site.example/filter-failed")

    async def fake_fetch(fetcher, sitemap_url, timeout_seconds, *, host_policy, **_kwargs):
        return {(seed, "2024-01-01T00:00:00Z")}

    def raising_filter(*_args, **_kwargs):
        raise RuntimeError("freshness cache read exploded")

    state.dependencies = replace(state.dependencies, fresh_seeds=raising_filter)
    monkeypatch.setattr(rp, "fetch_sitemap_urls", fake_fetch)
    with caplog.at_level("WARNING"):
        envelope = await rp.run_crawl_request(state)
    assert seed.raw in _crawled_urls(envelope), "filter failure dropped every candidate seed"
    messages = [record.getMessage() for record in caplog.records]
    assert "sitemap_seed_filter_failed" in messages
    assert "sitemap_seed_fetch_failed" not in messages


async def test_empty_sitemap_result_still_crawls_the_root_without_seeds(tmp_path, monkeypatch):
    """Quiet: an empty sitemap answer adds no seeds and leaves the root crawl intact."""
    state = _state(tmp_path, ["site.example"])
    fetched: list[str] = []

    async def fake_fetch(fetcher, sitemap_url, timeout_seconds, *, host_policy, **_kwargs):
        fetched.append(sitemap_url.raw)
        return set()

    monkeypatch.setattr(rp, "fetch_sitemap_urls", fake_fetch)
    envelope = await rp.run_crawl_request(state)
    assert fetched == ["http://site.example/sitemap.xml"]
    assert "http://site.example/page0" in _crawled_urls(envelope)


async def test_job_candidates_raise_effect_crash_error_when_the_sitemap_fetch_raises(monkeypatch):
    """Mutant: dropping raise_for_effect_failure turns a CRASHED fetch into empty success."""
    failure = RuntimeError("sitemap fetch failed")

    async def failing_fetch(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(admission_module, "fetch_sitemap_urls", failing_fetch)
    with pytest.raises(effects.EffectCrashError) as excinfo:
        await fetch_job_sitemap_candidates("https://example.test/root", _job_context(), EffectContainer())
    assert str(excinfo.value) == "sitemap fetch failed"
    assert excinfo.value.code == "effect_crashed"
    assert excinfo.value.__cause__ is failure


async def test_job_candidates_return_empty_on_timed_out_outcome(monkeypatch):
    """The real container deadline returns TIMED_OUT and the door returns no candidates."""

    async def hanging_fetch(*_args, **_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(admission_module, "fetch_sitemap_urls", hanging_fetch)
    assert (
        await fetch_job_sitemap_candidates(
            "https://example.test/root",
            _job_context(timeout_seconds=0.01),
            EffectContainer(),
        )
        == []
    )


async def test_job_candidates_raise_effect_failure_refusal_identity(monkeypatch):
    """Mutant: dropping raise_for_effect_failure turns a FAILURE fetch into empty success."""
    refusal = DomainError(410, "sitemap_gone", "sitemap removed", {"status": 410})

    async def refusing_fetch(*_args, **_kwargs):
        raise refusal

    monkeypatch.setattr(admission_module, "fetch_sitemap_urls", refusing_fetch)
    with pytest.raises(DomainError) as excinfo:
        await fetch_job_sitemap_candidates("https://example.test/root", _job_context(), EffectContainer())
    assert excinfo.value is refusal


async def test_job_candidates_propagate_cancellation(monkeypatch):
    """Mutant: catching BaseException in fetch_job_sitemap_candidates swallows cancellation."""

    async def cancelled_fetch(*_args, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(admission_module, "fetch_sitemap_urls", cancelled_fetch)
    with pytest.raises(asyncio.CancelledError):
        await fetch_job_sitemap_candidates("https://example.test/root", _job_context(), EffectContainer())


async def test_recursive_crawl_continues_when_sitemap_seeds_raises():
    """Mutant: removing the catch in _start_recursive_state aborts the whole crawl."""

    async def raising_seeds():
        raise RuntimeError("sitemap fetch failed")

    async def worker(job):
        return engine_result(job.normalized_url, "rendered")

    spill, _scheduler, _gate = await drive_recursive_crawl(
        [make_crawl_task(0, "a")],
        worker,
        allows=_allows,
        sitemap_seeds=raising_seeds,
        seed_sitemaps=True,
        max_depth=1,
        respect_robots=False,
    )
    assert len(spill.writes) == 1


async def test_recursive_crawl_propagates_sitemap_seed_cancellation():
    """Mutant: catching BaseException in _start_recursive_state swallows cancellation."""

    async def cancelled_seeds():
        raise asyncio.CancelledError

    async def worker(job):
        return engine_result(job.normalized_url, "rendered")

    with pytest.raises(asyncio.CancelledError):
        await drive_recursive_crawl(
            [make_crawl_task(0, "a")],
            worker,
            allows=_allows,
            sitemap_seeds=cancelled_seeds,
            seed_sitemaps=True,
            max_depth=1,
            respect_robots=False,
        )


@contextmanager
def _installed_engine(engine):
    job_runner.install_execute_crawl(engine)
    try:
        yield
    finally:
        job_runner.reset_execute_crawl()


async def test_seed_job_sitemaps_survives_a_failing_candidate_fetch(tmp_path, monkeypatch):
    """Mutant: removing the catch in _seed_job_sitemaps fails the job attempt."""
    store = make_job_store(tmp_path)
    root = "http://example.test/root"
    try:
        job = _seed_job(store, root, _SEEDED_POLICY)

        async def raising_candidates(*_args, **_kwargs):
            raise RuntimeError("sitemap failed")

        monkeypatch.setattr(job_runner, "fetch_job_sitemap_candidates", raising_candidates)
        engine = ScriptedExecute(results=[engine_result(canonical(root), "rendered")])
        with _installed_engine(engine):
            await drive_job(job.job_id, store)
        finished = await store.aload(job.job_id)
        assert finished is not None
        assert finished.status.value == "completed"
    finally:
        store.close()
