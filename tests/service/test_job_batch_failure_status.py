"""A batch result's status follows its classification, and failure counting
agrees with the domain-health table the breaker reads."""

from __future__ import annotations

import pytest

from crawlutron.admission.admission import JobAdmissionContext
from crawlutron.admission.policy import PolicyTier
from crawlutron.config.settings import CrawlerSettings
from crawlutron.service.job_batch import absorb_batch
from crawlutron.storage.job_store import CrawlJobState, FrontierEntry
from crawlutron.vocabulary.limits import MAX_URL_TRANSIENT_ATTEMPTS
from crawlutron.vocabulary.taxonomy import is_failure_status, status_for_classification
from tests._policy_factories import canonical
from tests._result_builders import engine_result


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


@pytest.mark.parametrize("classification", ["navigation_timeout", "network_error"])
async def test_a_transient_exhausted_result_never_crashes_the_batch(classification: str) -> None:
    failed, job = await _absorb(classification)

    assert job.results[0]["status"] == status_for_classification(classification)
    assert job.results[0]["error"] == "retries_exhausted"
    assert failed == 1


async def test_a_retry_exhausted_result_is_counted_as_a_failure() -> None:
    failed, job = await _absorb("navigation_timeout")

    assert job.results[0]["status"] == "retry_exhausted"
    assert failed == 1
    assert job.stats["total_failed"] == 1


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("failed", True),
        ("retry_exhausted", True),
        ("success", False),
        ("blocked", False),
        ("skipped", False),
        ("disallowed", False),
        (None, False),
    ],
)
def test_failure_status_matches_the_domain_health_verdict(status: object, expected: bool) -> None:
    assert is_failure_status(status) is expected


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
