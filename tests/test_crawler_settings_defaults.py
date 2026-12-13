"""CrawlerSettings defaults tuned for faster parallel single-domain crawls."""

import logging

import pytest

from crawlutron.config.settings import CrawlerSettings


def test_parallelism_defaults():
    s = CrawlerSettings.from_mapping()
    # Faster single-domain crawling without being reckless.
    assert s.per_domain_concurrency == 2
    assert s.per_domain_delay_ms == 500
    # Adaptive throttling band is engine sizing: a slow server cannot serialize
    # crawls to a 30s-per-request crawl.
    from crawlutron.vocabulary.limits import ADAPTIVE_MAX_DELAY_SECONDS

    assert ADAPTIVE_MAX_DELAY_SECONDS == 10.0


class TestFromMappingHardening:
    """From_mapping must absorb garbage env values, never crash, and
    never fail a policy open on a typo'd boolean."""

    def test_garbage_numeric_values_fall_back_to_defaults(self, caplog):
        settings = CrawlerSettings.from_mapping(
            {
                "CRAWLUTRON_GLOBAL_CONCURRENCY": "four",
            }
        )
        assert not hasattr(settings, "host_port")
        # Garbage falls back to the default, which is now this box's derived budget.
        assert settings.global_concurrency == CrawlerSettings.from_mapping().global_concurrency
        assert settings.global_concurrency >= 1

    def test_typo_respect_robots_fails_closed_with_warning(self, caplog):
        with caplog.at_level(logging.WARNING, logger="crawlutron.safety.validation"):
            settings = CrawlerSettings.from_mapping({"CRAWLUTRON_RESPECT_ROBOTS": "ture"})
        assert settings.respect_robots is True  # dataclass default: robots stay respected
        assert any(
            "RESPECT_ROBOTS" in rec.getMessage() or "respect_robots" in str(rec.__dict__)
            for rec in caplog.records
        )

    def test_recognized_bools_still_parse(self):
        settings = CrawlerSettings.from_mapping(
            {
                "CRAWLUTRON_RESPECT_ROBOTS": "no",
                "CRAWLUTRON_ADAPTIVE_THROTTLING": "1",
            }
        )
        assert settings.respect_robots is False
        assert settings.adaptive_throttling is True

    def test_padded_boolean_is_intentionally_accepted_and_declared(self):
        """Padding around a boolean is accepted; the parse is documented to ignore it.

        The behavioral claim is the mapping below; the acceptance was once also
        pinned to ``parse_bool_value``'s docstring, which is not a surface."""
        settings = CrawlerSettings.from_mapping(
            {
                "CRAWLUTRON_RESPECT_ROBOTS": " FALSE ",
                "CRAWLUTRON_ADAPTIVE_THROTTLING": " true ",
            }
        )
        assert settings.respect_robots is False
        assert settings.adaptive_throttling is True

    def test_unknown_mapping_key_raises_instead_of_silently_defaulting(self):
        """A typo'd mapping key must fail loud, not silently fall back to a default."""
        with pytest.raises(ValueError, match="unknown setting"):
            CrawlerSettings.from_mapping(
                {
                    "CRAWLUTRON_HOST": "0.0.0.0",
                    "CRAWLUTRON_TYPO_HOST": "x",
                }
            )


def test_cookie_encryption_key_from_mapping_reaches_the_field():
    """The key is recognized because the field exists, so the reader must carry it;
    acceptance without a read silently discarded the operator's key (#1974)."""
    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_COOKIE_ENCRYPTION_KEY": "operator-secret"})
    assert settings.cookie_encryption_key == "operator-secret"


class TestBatchSizeLoBound:
    """A negative or zero batch size must clamp to the lo bound like the sibling knobs
    (per_domain_concurrency, global_concurrency): a typo'd negative silently refuses every batch
    through batch_size_exceeded, so the read is bounded at the settings read, not at each door.
    """

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("-3", 1), ("0", 1), ("1", 1), ("2", 2)],
        ids=["negative-floor", "zero-boundary", "lo-passes", "first-above-lo"],
    )
    def test_batch_size_clamps_at_the_lo_boundary(self, raw, expected):
        # Kills the mutant deleting ``lo=1``: every <=0 shape must read 1.
        settings = CrawlerSettings.from_mapping({"CRAWLUTRON_MAX_BATCH_SIZE": raw})
        assert settings.max_batch_size == expected

    def test_unparseable_batch_size_falls_back_to_the_default(self):
        # Kills a mutant widening the clamp into a raise: garbage parses to the
        # dataclass default like every sibling knob, never an exception.
        settings = CrawlerSettings.from_mapping({"CRAWLUTRON_MAX_BATCH_SIZE": "fifty"})
        assert settings.max_batch_size == 50

    def test_positive_batch_size_passes_through(self):
        settings = CrawlerSettings.from_mapping({"CRAWLUTRON_MAX_BATCH_SIZE": "50"})
        assert settings.max_batch_size == 50


def test_the_extraction_deadlines_are_engine_constants_not_settings():
    """The extraction deadlines are module constants, and env keys for them are refused.

    Kills the mutant that turns either number into a settings field: the env key
    would then be accepted instead of refused as unknown.
    """
    from crawlutron.vocabulary.limits import (
        DEFAULT_EXTRACTION_DOC_ACQUIRE_FRACTION,
        DEFAULT_EXTRACTION_DOC_TIMEOUT,
    )

    assert DEFAULT_EXTRACTION_DOC_TIMEOUT == 10.0
    assert DEFAULT_EXTRACTION_DOC_TIMEOUT * DEFAULT_EXTRACTION_DOC_ACQUIRE_FRACTION == 8.0
    assert DEFAULT_EXTRACTION_DOC_ACQUIRE_FRACTION < 1.0, (
        "the acquire ceiling must bind first: admission and the parse share one budget"
    )

    for key in ("CRAWLUTRON_EXTRACTION_DOC_TIMEOUT", "CRAWLUTRON_EXTRACTION_DOC_ACQUIRE_TIMEOUT"):
        with pytest.raises(ValueError, match="unknown setting"):
            CrawlerSettings.from_mapping({key: "0.25"})


def test_the_pool_knobs_are_refused_as_unknown_keys():
    """The pool ceilings are derived, so the old override keys are unknown settings."""
    for key in ("CRAWLUTRON_HTTP_MAX_CONNECTIONS", "CRAWLUTRON_HTTP_MAX_KEEPALIVE"):
        with pytest.raises(ValueError, match="unknown setting"):
            CrawlerSettings.from_mapping({key: "200"})
