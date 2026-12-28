"""A refused webhook is one named class, counted on the row and logged as a literal.

Only the live-policy arms and the secret-parameter door reach the drain: a stored
target passed the constructor's own admission once, before the policy changed.
"""

from __future__ import annotations

import logging

import pytest

from crawlutron.storage.watch_deliveries import drain_watch_deliveries
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from tests._log_payloads import emitted
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical
from tests._watch_harnesses import (
    WATCH_INTERVAL,
    CrawlClassification,
    WebhookTarget,
    capture_announcements,
    default_sweeper,
    loopback_url,
    register_watch,
)
from tests.helpers.server import EtagHandler

NOW = 1_700_000_000.0
REFUSED_SINK = "watch_webhook_admission_failed"

#: (planted webhook, the policy it was once admitted under, the live sweep policy,
#: the literal that policy's refusal must render).
_POLICY_REFUSALS = (
    (
        "https://watcher.example.com/hook",
        UNRESTRICTED_HOST_POLICY,
        HostPolicy.from_strings("", "watcher.example.com"),
        "host_denied",
    ),
    (
        "https://watcher.example.com/hook",
        UNRESTRICTED_HOST_POLICY,
        HostPolicy.from_strings("127.0.0.1", ""),
        "host_not_allowed",
    ),
    (
        "https://watcher.example.com:9200/hook",
        HostPolicy.from_strings("", "", allowed_ports="9200"),
        HostPolicy.from_strings("", ""),
        "port_denied",
    ),
)
_POLICY_IDS = ["host-denied", "host-not-allowed", "port-denied"]


def _refused_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """Only the admission-failure sink lines: the sweep's other sinks share the logger."""
    return [record for record in caplog.records if record.getMessage() == REFUSED_SINK]


def _sole_refusal(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    refused = _refused_records(caplog)
    assert len(refused) == 1, caplog.records
    return refused[0]


def _plant(watch_store, origin, webhook: str, *, plant_policy: HostPolicy):
    """One watch over a live origin whose webhook text was admitted under ``plant_policy``."""
    target = WebhookTarget(target=NormalizedUrl(webhook, policy=plant_policy))
    return register_watch(watch_store, canonical(loopback_url(origin)), at=NOW, target=target, owner="key_a")


@pytest.mark.parametrize(
    ("webhook", "plant_policy", "sweep_policy", "expected"), _POLICY_REFUSALS, ids=_POLICY_IDS
)
async def test_a_live_policy_refusal_renders_its_own_literal(
    caplog, watch_store, etag_server, webhook, plant_policy, sweep_policy, expected
):
    """Each arm of the re-admission door names itself: a collapsed catch-all reds here."""
    planted = _plant(watch_store, etag_server, webhook, plant_policy=plant_policy)
    with caplog.at_level(logging.WARNING, logger="crawlutron.service.watch_sweep"):
        outcomes = await default_sweeper(watch_store).sweep_once(now=NOW + WATCH_INTERVAL)
        await drain_watch_deliveries(watch_store, sweep_policy, lambda: NOW + WATCH_INTERVAL)

    assert outcomes == [CrawlClassification.rendered]
    refused = _sole_refusal(caplog)
    assert refused.__dict__["reason"] == expected
    assert (await watch_store.aget(planted.watch_id)).webhook_refusals == 1


async def test_a_credential_shaped_parameter_is_its_own_class_and_never_echoes_its_value(
    caplog, watch_store, etag_server
):
    """The foreign secret-law message maps to one literal; neither name nor value survives it.

    Kills the mutant that logs ``str(exc)`` as the reason (the message carries the
    parameter name) and the mutant that drops the fallback (it becomes ``invalid_url``).
    """
    planted = _plant(
        watch_store,
        etag_server,
        "https://watcher.example.com/hook?token=SECRETVALUE",
        plant_policy=UNRESTRICTED_HOST_POLICY,
    )
    with caplog.at_level(logging.WARNING, logger="crawlutron.service.watch_sweep"):
        await default_sweeper(watch_store).sweep_once(now=NOW + WATCH_INTERVAL)
        await drain_watch_deliveries(watch_store, UNRESTRICTED_HOST_POLICY, lambda: NOW + WATCH_INTERVAL)

    refused = _sole_refusal(caplog)
    reason = refused.__dict__["reason"]
    assert reason == "credential_shaped_param"
    assert "token" not in reason and "SECRETVALUE" not in emitted(refused), emitted(refused)
    assert (await watch_store.aget(planted.watch_id)).webhook_refusals == 1


async def test_each_refused_pass_counts_one_more_and_leaves_the_failure_streak_alone(
    caplog, watch_store, etag_server, monkeypatch
):
    """Two refusals count two, not one per pass of the row: the counter is monotone.

    The origin's content changes between passes, so the second check is a real
    delivery and not a ``not_modified`` skip that would never reach the refusal.
    """
    planted = _plant(
        watch_store,
        etag_server,
        "https://watcher.example.com/hook",
        plant_policy=UNRESTRICTED_HOST_POLICY,
    )
    sweep_policy = HostPolicy.from_strings("", "watcher.example.com")
    sweeper = default_sweeper(watch_store)
    with caplog.at_level(logging.WARNING, logger="crawlutron.service.watch_sweep"):
        await sweeper.sweep_once(now=NOW + WATCH_INTERVAL)
        await drain_watch_deliveries(watch_store, sweep_policy, lambda: NOW + WATCH_INTERVAL)
        monkeypatch.setattr(EtagHandler, "etag", "v2")
        await sweeper.sweep_once(now=NOW + 2 * WATCH_INTERVAL)
        await drain_watch_deliveries(watch_store, sweep_policy, lambda: NOW + 2 * WATCH_INTERVAL)

    row = await watch_store.aget(planted.watch_id)
    assert (row.webhook_refusals, row.consecutive_failures) == (2, 0)
    assert len(_refused_records(caplog)) == 2, caplog.records


async def test_an_admitted_target_counts_nothing_and_still_announces(watch_store, etag_server, monkeypatch):
    """The counter is refusal-only: a delivered change announces and the row stays at zero."""
    calls = capture_announcements(monkeypatch)
    planted = register_watch(watch_store, canonical(loopback_url(etag_server)), at=NOW, owner="key_a")

    outcomes = await default_sweeper(watch_store).sweep_once(now=NOW + WATCH_INTERVAL)
    await drain_watch_deliveries(watch_store, UNRESTRICTED_HOST_POLICY, lambda: NOW + WATCH_INTERVAL)

    assert outcomes == [CrawlClassification.rendered]
    assert len(calls) == 1, calls
    assert (await watch_store.aget(planted.watch_id)).webhook_refusals == 0


def test_a_refusal_for_a_watch_that_vanished_is_a_noop(watch_store):
    """The increment never creates a row: an id deleted mid-pass writes nothing."""
    assert watch_store.record_webhook_refusal("no-such-watch") is False
