"""EngineCrawlResult.elapsed_ms reads only a real, finite observation.

The diagnostics bag is stored JSON: a bool is an int subclass and a non-finite float
passes an ``isinstance(observed, int | float)`` gate, so ``True`` reported 1 ms and ``inf`` raised.
"""

from __future__ import annotations

import pytest

from crawlutron.models.crawl_diagnostics import CrawlDiagnostics
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt
from crawlutron.models.result_factory import build_engine_result
from crawlutron.models.taxonomy import Classification
from tests._policy_factories import canonical

_ATTEMPT_ELAPSED_MS = 7


def _result(diagnostics: CrawlDiagnostics) -> EngineCrawlResult:
    return build_engine_result(
        original_url="https://example.com/x",
        normalized_url=canonical("https://example.com/x"),
        final_url=canonical("https://example.com/x"),
        attempt=CrawlStrategyAttempt(
            strategy="HTTP_DECLARED_CRAWLER",
            status="success",
            classification=Classification.rendered,
            http_status=200,
            content_type="text/html",
            elapsed_ms=_ATTEMPT_ELAPSED_MS,
        ),
        http_status=200,
        diagnostics=diagnostics,
    )


class TestTheObservationIsRefusedByFieldName:
    @pytest.mark.parametrize("observed", [True, False], ids=["true", "false"])
    def test_a_boolean_observation_is_refused(self, observed: bool) -> None:
        """A yes/no answer is not a duration: the shared numeric door names the refusal."""
        with pytest.raises(ValueError, match="boolean"):
            _ = _result({"runtime": {"elapsed_ms": observed}}).elapsed_ms

    @pytest.mark.parametrize(
        "observed", [float("nan"), float("inf"), float("-inf")], ids=["nan", "inf", "neg-inf"]
    )
    def test_a_non_finite_observation_is_refused_by_field_name(self, observed: float) -> None:
        with pytest.raises(ValueError, match="elapsed_ms"):
            _ = _result({"runtime": {"elapsed_ms": observed}}).elapsed_ms


class TestTheQuietDirections:
    def test_a_fractional_observation_keeps_the_historical_truncation(self) -> None:
        assert _result({"runtime": {"elapsed_ms": 12.5}}).elapsed_ms == 12

    def test_an_absent_observation_falls_back_to_the_attempt(self) -> None:
        assert _result({}).elapsed_ms == _ATTEMPT_ELAPSED_MS

    def test_an_absent_runtime_block_falls_back_to_the_attempt(self) -> None:
        assert _result({"retryable": True}).elapsed_ms == _ATTEMPT_ELAPSED_MS

    def test_a_runtime_block_without_the_observation_falls_back_to_the_attempt(self) -> None:
        assert _result({"runtime": {"final_url": "https://example.com/x"}}).elapsed_ms == _ATTEMPT_ELAPSED_MS
