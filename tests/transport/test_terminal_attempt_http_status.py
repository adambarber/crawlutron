"""Terminal attempts: one builder pins http_status from its source layer."""

from crawlutron.models.crawl_strategy_attempt import CrawlStrategyAttempt
from crawlutron.models.result_factory import build_engine_result, terminal_attempt
from crawlutron.models.taxonomy import Classification
from crawlutron.transport.results import (
    TerminalResult,
    crawl_result_from_engine_result,
    terminal_engine_result,
)
from tests._policy_factories import canonical


class TestTerminalAttemptHttpStatus:
    def test_terminal_attempt_accepts_http_status(self) -> None:
        attempt = terminal_attempt(
            strategy="HTTP_DECLARED_CRAWLER",
            status="failed",
            classification=Classification.unknown_error,
            elapsed_ms=7,
            error=Classification.unknown_error,
            http_status=202,
        )
        assert attempt.http_status == 202

    def test_terminal_engine_result_attempt_matches_terminal_attempt(self) -> None:
        result = TerminalResult(
            original_url="https://example.com/x",
            normalized_url=canonical("https://example.com/x"),
            strategy="HTTP_DECLARED_CRAWLER",
            classification=Classification.unknown_error,
            error=Classification.unknown_error,
            http_status=202,
            attempt_elapsed_ms=7,
        )
        engine = terminal_engine_result(result, status="failed")
        direct = terminal_attempt(
            strategy=result.strategy,
            status="failed",
            classification=result.classification,
            http_status=result.http_status,
            elapsed_ms=result.attempt_elapsed_ms,
            error=result.error,
        )
        assert engine.attempted_strategies[0] == direct
        assert engine.attempted_strategies[0].http_status == 202

    def test_terminal_attempt_defaults_http_status_to_none(self) -> None:
        attempt = terminal_attempt(
            strategy=None,
            status="success",
            classification=Classification.rendered,
            elapsed_ms=1,
            error=None,
        )
        assert attempt.http_status is None

    def test_crawl_result_from_engine_result_carries_http_status(self) -> None:
        """The render adapter must forward the engine's real http_status."""
        attempt = CrawlStrategyAttempt(
            strategy="HTTP_DECLARED_CRAWLER",
            status="failed",
            classification=Classification.unknown_error,
            http_status=202,
            content_type=None,
            elapsed_ms=7,
            error=None,
        )
        engine = build_engine_result(
            original_url="http://a/",
            normalized_url=canonical("http://a/"),
            final_url=canonical("http://a/final"),
            attempt=attempt,
            http_status=202,
        )
        result = crawl_result_from_engine_result(engine, url=canonical("http://a/"))
        assert result.attempt.http_status == 202
