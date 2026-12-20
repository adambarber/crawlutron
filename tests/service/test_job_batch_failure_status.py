"""A batch result's status follows its classification, and failure counting
agrees with the domain-health table the breaker reads."""

from __future__ import annotations

from typing import NamedTuple, get_args

import pytest

from crawlutron.admission.admission import JobAdmissionContext
from crawlutron.admission.policy import PolicyTier
from crawlutron.config.settings import CrawlerSettings
from crawlutron.service.job_batch import absorb_batch
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry
from crawlutron.vocabulary.limits import MAX_URL_TRANSIENT_ATTEMPTS
from crawlutron.vocabulary.taxonomy import (
    DOMAIN_HEALTH_BY_STATUS,
    TRANSIENT_CLASSIFICATIONS,
    DomainHealth,
    ResultStatus,
    is_failure_status,
    status_for_classification,
)
from tests._policy_factories import canonical
from tests._result_builders import engine_result


class _StatusVerdict(NamedTuple):
    """One independent expected (ResultStatus, DomainHealth) row."""

    status: ResultStatus
    health: DomainHealth


_PINNED_VERDICTS: tuple[_StatusVerdict, ...] = (
    _StatusVerdict("success", "success"),
    _StatusVerdict("blocked", "success"),
    _StatusVerdict("failed", "failure"),
    _StatusVerdict("retry_exhausted", "failure"),
    _StatusVerdict("skipped", "none"),
    _StatusVerdict("disallowed", "none"),
)
_EXPECTED_DOMAIN_HEALTH: dict[ResultStatus, DomainHealth] = {
    verdict.status: verdict.health for verdict in _PINNED_VERDICTS
}


def _context() -> JobAdmissionContext:
    return JobAdmissionContext.create(None, PolicyTier.model_defaults(), CrawlerSettings())


async def _absorb(*classifications: str) -> tuple[int, CrawlJobState]:
    """Absorb one result per classification, each with transient retries spent."""
    urls = [canonical(f"https://example.test/page/{index}") for index in range(len(classifications))]
    job = CrawlJobState(job_id="job", root_url=urls[0].raw)
    resolved = {}
    batch = []
    for url, classification in zip(urls, classifications, strict=True):
        job.transient_retries[url] = MAX_URL_TRANSIENT_ATTEMPTS - 1
        resolved[url] = engine_result(url.raw, classification)
        batch.append(FrontierEntry(url=url, depth=0))
    failed = await absorb_batch(job, batch, resolved, _context(), set())
    return failed, job


@pytest.mark.parametrize("classification", sorted(TRANSIENT_CLASSIFICATIONS))
async def test_a_transient_exhausted_result_never_crashes_the_batch(classification: str) -> None:
    """Every transient label is refused cleanly and counted as the failure it becomes."""
    failed, job = await _absorb(classification)

    assert job.results[0]["status"] == status_for_classification(classification)
    assert job.results[0]["error"] == "retries_exhausted"
    assert failed == 1
    assert job.stats["total_failed"] == 1


async def test_a_success_status_whose_shaping_fails_counts_the_persisted_failure(monkeypatch) -> None:
    """Shaping failure persists a ``failed`` row; the count follows that row, not ``item.status``."""

    async def _explode(_item: object) -> None:
        raise ValueError("shaping failed")

    monkeypatch.setattr("crawlutron.service.job_batch.abuild_unified_result", _explode)
    url = canonical("https://example.test/page/0")
    job = CrawlJobState(job_id="job", root_url=url.raw)
    resolved = {url: engine_result(url.raw, "rendered")}

    failed = await absorb_batch(job, [FrontierEntry(url=url, depth=0)], resolved, _context(), set())

    assert job.results[0]["status"] == "failed"
    assert failed == 1
    assert job.stats["total_failed"] == 1


@pytest.mark.parametrize(("status", "health"), _EXPECTED_DOMAIN_HEALTH.items())
def test_the_domain_health_table_matches_the_pinned_verdict(
    status: ResultStatus, health: DomainHealth
) -> None:
    assert DOMAIN_HEALTH_BY_STATUS[status] == health


@pytest.mark.parametrize(("status", "health"), _EXPECTED_DOMAIN_HEALTH.items())
def test_failure_status_matches_the_domain_health_verdict(status: str, health: str) -> None:
    assert is_failure_status(status) is (health == "failure")


def test_the_pinned_verdict_covers_exactly_the_declared_result_statuses() -> None:
    """A status added to the literal taxonomy must force the pinned table to grow."""
    declared = set(get_args(ResultStatus))
    assert len(_PINNED_VERDICTS) == len(_EXPECTED_DOMAIN_HEALTH), "duplicate status rows in the pin"
    assert {verdict.health for verdict in _PINNED_VERDICTS} == set(get_args(DomainHealth))
    assert set(_EXPECTED_DOMAIN_HEALTH) == declared, "the pinned verdict table drifted from ResultStatus"
    assert set(DOMAIN_HEALTH_BY_STATUS) == declared, "the production table drifted from ResultStatus"


def test_failure_status_of_none_is_false() -> None:
    assert is_failure_status(None) is False


async def test_a_rendered_result_is_not_counted_as_a_failure() -> None:
    failed, job = await _absorb("rendered")

    assert job.results[0]["status"] == "success"
    assert failed == 0
    assert job.stats.get("total_failed", 0) == 0


async def test_each_network_error_is_counted_once() -> None:
    failed, job = await _absorb("network_error", "network_error", "network_error")

    assert failed == 3
    assert job.stats["total_failed"] == 3
    assert [row["status"] for row in job.results] == ["failed"] * 3
