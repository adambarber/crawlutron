"""Bounds on env reads at the admission edge (settings.py): out-of-range knobs
refuse at construction, never silently accepted. One bound per knob, each
derived from a model, a documented limit, or a stated default.
"""

from __future__ import annotations

import logging

import pytest

from crawlutron.config.settings import CrawlerSettings

_DEFAULT_CHALLENGE_WAIT = 15  # DEFAULT_CHALLENGE_WAIT_SECONDS in vocabulary.limits


class TestHttpPoolKeysAreNotKnobs:
    """The pool ceiling and keepalive are derived (config.pool_sizing): the old
    override keys are unknown settings, refused rather than silently ignored."""

    @pytest.mark.parametrize(
        "key",
        ["CRAWLUTRON_HTTP_MAX_CONNECTIONS", "CRAWLUTRON_HTTP_MAX_KEEPALIVE"],
        ids=["connections", "keepalive"],
    )
    def test_the_old_env_keys_are_refused(self, key):
        with pytest.raises(ValueError, match="unknown setting"):
            CrawlerSettings.from_mapping({key: "100"})


class TestHttpKeepaliveExpiryIsNotAKnob:
    """The idle keep-alive window is engine sizing: the old key is unknown now."""

    def test_the_old_env_key_is_refused(self):
        with pytest.raises(ValueError, match="unknown setting"):
            CrawlerSettings.from_mapping({"CRAWLUTRON_HTTP_KEEPALIVE_EXPIRY": "120.5"})


class TestChallengeWaitSecondsBounds:
    """100000 parks a pooled renderer for ~27.8h while the model caps at 120s;
    the read refuses and falls back to the 15s default. Bounds are derived
    from CrawlPolicyLimits.model_fields, not retyped literals."""

    @pytest.mark.parametrize(
        ("raw", "expect_refusal"),
        [
            ("-5", True),
            ("0", False),
            ("120", False),
            ("121", True),
        ],
        ids=["challenge-lo-refused", "challenge-lo", "challenge-hi", "challenge-hi-refused"],
    )
    def test_boundary_table(self, raw, expect_refusal, caplog):
        with caplog.at_level(logging.WARNING):
            settings = CrawlerSettings.from_mapping({"CRAWLUTRON_CHALLENGE_WAIT_SECONDS": raw})
        expected = _DEFAULT_CHALLENGE_WAIT if expect_refusal else int(raw)
        assert settings.challenge_wait_seconds == expected
        if expect_refusal:
            refused = [r for r in caplog.records if r.message == "challenge_wait_seconds_out_of_range"]
            assert refused, "a refused value must be visible at startup"
            assert refused[0].env_name == "CRAWLUTRON_CHALLENGE_WAIT_SECONDS"
            assert refused[0].env_value == "[REDACTED]"
