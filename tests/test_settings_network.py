"""The service binds loopback by default: unauthenticated by design, the default
bind is 127.0.0.1, and only an explicit ``CRAWLUTRON_HOST=0.0.0.0`` (as the compose
file sets, where the loopback port mapping is the external control) exposes it.
"""

from __future__ import annotations

import logging
from typing import Protocol, cast

from crawlutron.config.settings import CrawlerSettings

GRACE_KNOB = "CRAWLUTRON_RETENTION_SWEEP_GRACE_SECONDS"
TERMINAL_KNOB = "CRAWLUTRON_TERMINAL_JOB_RETENTION_SECONDS"


def test_default_bind_is_loopback():
    assert CrawlerSettings.from_mapping({}).host == "127.0.0.1"


def test_bind_override_from_env():
    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_HOST": "0.0.0.0"})
    assert settings.host == "0.0.0.0"


def test_cache_ttl_knob_zero_is_off_not_forever():
    """The OFF convention (#394): CRAWLUTRON_CACHE_TTL_SECONDS=0 reads as 'no
    content cache', never 'every default-TTL entry is permanent'."""
    zero = CrawlerSettings.from_mapping({"CRAWLUTRON_CACHE_TTL_SECONDS": "0"})
    assert zero.cache_ttl_seconds == 0
    negative = CrawlerSettings.from_mapping({"CRAWLUTRON_CACHE_TTL_SECONDS": "-10"})
    assert negative.cache_ttl_seconds == 0
    huge = CrawlerSettings.from_mapping({"CRAWLUTRON_CACHE_TTL_SECONDS": "999999"})
    assert huge.cache_ttl_seconds == 86_400


def test_webhook_secret_lives_in_settings_not_the_service():
    """CRAWLUTRON_WEBHOOK_SECRET is read in the settings home (repr=False), not
    via a raw os.environ.get in service/webhooks.py."""
    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_WEBHOOK_SECRET": "s3cr3t-webhook-key"})
    assert settings.webhook_secret == "s3cr3t-webhook-key"
    assert "s3cr3t-webhook-key" not in repr(settings)


def test_webhook_secret_defaults_to_empty():
    assert CrawlerSettings.from_mapping({}).webhook_secret == ""


class TestRetentionSweepGraceKnob:
    """The grace period is an env-read knob with bounds at the admission edge,
    not a bare module literal. Out-of-range is refused with a named event.
    """

    def test_default_grace_is_the_stated_24h_retention_promise(self):
        assert CrawlerSettings.from_mapping({}).retention_sweep_grace_seconds == 86400

    def test_env_override_reads_grace_seconds(self):
        settings = CrawlerSettings.from_mapping({GRACE_KNOB: "1800"})
        assert settings.retention_sweep_grace_seconds == 1800

    def test_zero_grace_is_allowed(self):
        """0 is the meaningful "reclaim at the next tick" answer, not a typo."""
        settings = CrawlerSettings.from_mapping({GRACE_KNOB: "0"})
        assert settings.retention_sweep_grace_seconds == 0

    def test_out_of_range_grace_refuses_not_clamps(self, caplog):
        settings = _refused_retention(GRACE_KNOB, "99999999", caplog)
        # Refused: yields the default, not the ceiling.
        assert settings.retention_sweep_grace_seconds == 86400
        # The refusal is visible at startup with the named event.
        refused = _refusals(caplog, "operator_retention_grace_out_of_range")
        assert refused, "a refused deployment value must be visible at startup"
        assert refused[0].env_value == "99999999", "the refused value is named"

    def test_boundary_hi_plus_one_refuses(self, caplog):
        settings = _refused_retention(GRACE_KNOB, "31536001", caplog)
        assert settings.retention_sweep_grace_seconds == 86400
        assert _refusals(caplog, "operator_retention_grace_out_of_range"), (
            "one second past the ceiling must be refused"
        )


class TestTerminalRetentionKnob:
    """A zero terminal window would reclaim every terminal row on the next tick.

    Grace 0 is meaningful because the caller already deleted the row; retention 0
    would erase a cancelled job's audit frontier, so its lower bound is one second.
    """

    def test_zero_retention_is_refused_instead_of_reclaiming_everything(self, caplog):
        settings = _refused_retention(TERMINAL_KNOB, "0", caplog)
        assert settings.terminal_job_retention_seconds == 86400
        refused = _refusals(caplog, "operator_terminal_retention_out_of_range")
        assert refused, "a zero window is a refused value, not a silent window"
        assert refused[0].env_name == TERMINAL_KNOB, "the refused knob is named"
        assert refused[0].env_range == (1, 31536000), "the refused range is named"

    def test_negative_retention_is_refused(self, caplog):
        settings = _refused_retention(TERMINAL_KNOB, "-1", caplog)
        assert settings.terminal_job_retention_seconds == 86400
        assert _refusals(caplog, "operator_terminal_retention_out_of_range")

    def test_one_second_is_the_accepted_floor(self):
        settings = CrawlerSettings.from_mapping({TERMINAL_KNOB: "1"})
        assert settings.terminal_job_retention_seconds == 1

    def test_boundary_hi_plus_one_refuses(self, caplog):
        settings = _refused_retention(TERMINAL_KNOB, "31536001", caplog)
        assert settings.terminal_job_retention_seconds == 86400
        assert _refusals(caplog, "operator_terminal_retention_out_of_range")


class _RefusalRecord(Protocol):
    """A refusal record: the message plus the ``extra=`` fields the loader sets."""

    message: str
    env_name: str
    env_value: str
    env_range: tuple[int | None, int | None]


def _refusals(caplog, event: str) -> list[_RefusalRecord]:
    """The records carrying one named refusal event.

    ``env_name``/``env_value`` arrive through logging's ``extra=``, which
    ``LogRecord`` does not declare; the cast is the one place that fact lives.
    """
    return [cast("_RefusalRecord", record) for record in caplog.records if record.message == event]


def _refused_retention(knob: str, env_value: str, caplog) -> CrawlerSettings:
    """Read a retention value expected to be refused, returning the settings."""
    with caplog.at_level(logging.WARNING, logger="crawlutron.config.settings"):
        return CrawlerSettings.from_mapping({knob: env_value})
