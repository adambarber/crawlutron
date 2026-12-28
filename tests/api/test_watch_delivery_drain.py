"""Public-door outbox drain tests: transport/status failures must back off or
delete through drain_watch_deliveries without leaving a claimed row stuck.

Each case names the mutant it kills.
"""

from __future__ import annotations

import httpx
import pytest

from crawlutron.service.webhooks import DeliveryFailed
from crawlutron.storage.watch_deliveries import drain_watch_deliveries
from crawlutron.vocabulary.limits import WEBHOOK_MAX_ATTEMPTS
from crawlutron.vocabulary.taxonomy import CrawlClassification
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

NOW = 1_700_000_000.0
INTERVAL = 3600
WEBHOOK = "https://watcher.example.com/hook"


def _target():
    from crawlutron.models.webhook_target import WebhookTarget

    return WebhookTarget.admit(WEBHOOK, host_policy=UNRESTRICTED_HOST_POLICY)


def _seed_delivery(store, *, now: float = NOW):
    """Create a watch and one ready delivery row (rendered outcome)."""
    watch = store.create(
        canonical("https://example.com/"),
        webhook_url=_target(),
        interval_seconds=INTERVAL,
        now=now - INTERVAL,
        owner="key_a",
    )
    token = "claim-tok"
    claimed = store.claim_due(now, token, claim_seconds=300.0)
    assert [w.watch_id for w in claimed] == [watch.watch_id]
    assert store.record_check(
        watch.watch_id,
        outcome=CrawlClassification.rendered,
        now=now,
        next_check_at=now + INTERVAL,
        etag="v1",
        claimed_by=token,
        webhook_target=_target(),
    )
    return watch


def _rows(store):
    with store._lock:
        return store._conn.execute(
            """
            SELECT delivery_id, watch_id, state, attempts, claim_token, claim_at, next_attempt, last_error
            FROM watch_deliveries ORDER BY created_at
            """
        ).fetchall()


async def _drain_one_failure(watch_store, monkeypatch, exc, *, now=NOW):
    """Seed one delivery, make the webhook seam raise exc, drain once, return rows."""
    from crawlutron.storage import watch_deliveries

    _seed_delivery(watch_store)

    async def _boom(*args, **kwargs):
        raise exc

    monkeypatch.setattr(watch_deliveries, "deliver_pinned_webhook", _boom)
    resolved = await drain_watch_deliveries(watch_store, UNRESTRICTED_HOST_POLICY, lambda: now)
    assert resolved == 1
    return _rows(watch_store)


def _assert_backed_off_once(rows, *, now: float = NOW):
    """Common shape: one ready row, one attempt, claim cleared, next_attempt in future."""
    assert len(rows) == 1
    (_id, _watch, state, attempts, claim_token, claim_at, next_attempt, last_error) = rows[0]
    assert state == "ready"
    assert attempts == 1
    assert claim_token is None
    assert claim_at is None
    assert next_attempt > now
    return next_attempt, last_error


@pytest.mark.parametrize(
    ("status", "message"),
    [(500, "transient webhook status 500"), (429, "transient webhook status 429")],
    ids=["5xx", "429"],
)
async def test_transient_retryable_status_backs_off_and_increments_attempts(
    watch_store, monkeypatch, status: int, message: str
):
    """Mutants: treat a retryable 5xx/429 as delivered, drop it, ignore it, or
    classify 429 as permanent => missing row, no attempt advance, or deleted."""
    rows = await _drain_one_failure(
        watch_store,
        monkeypatch,
        DeliveryFailed(message, retryable=True),
    )
    _next_attempt, last_error = _assert_backed_off_once(rows)
    assert str(status) in last_error


async def test_transport_httpx_error_backs_off_and_increments_attempts(watch_store, monkeypatch):
    """Mutant: remove transport catch => httpx.ConnectError propagates, leaving
    the row claimed with attempts=0 and next_attempt unchanged (stuck forever)."""
    rows = await _drain_one_failure(watch_store, monkeypatch, httpx.ConnectError("resolver timeout"))
    next_attempt, last_error = _assert_backed_off_once(rows)
    assert next_attempt == NOW + 0.2  # WEBHOOK_BACKOFF_BASE_MS=200 => 0.2s
    assert "resolver timeout" in last_error


async def test_max_attempts_exhausted_deletes_row(watch_store, monkeypatch):
    """Mutant: keep backing off past max attempts => row never deleted; mutant:
    delete before max => row deleted too early (this row is at final attempt)."""
    from crawlutron.storage import watch_deliveries

    _seed_delivery(watch_store)

    async def _fail(*args, **kwargs):
        raise DeliveryFailed("transient webhook status 503", retryable=True)

    monkeypatch.setattr(watch_deliveries, "deliver_pinned_webhook", _fail)

    for i in range(WEBHOOK_MAX_ATTEMPTS - 1):

        def _now(offset: int = i) -> float:
            return NOW + offset * 100

        resolved = await drain_watch_deliveries(watch_store, UNRESTRICTED_HOST_POLICY, _now)
        assert resolved == 1
        rows = _rows(watch_store)
        assert len(rows) == 1
        assert rows[0][3] == i + 1  # attempts
        assert rows[0][2] == "ready"

    # Final attempt: now at WEBHOOK_MAX_ATTEMPTS-1 attempts, one more failure exhausts.
    rows = _rows(watch_store)
    assert rows[0][3] == WEBHOOK_MAX_ATTEMPTS - 1
    due_at = rows[0][6]
    resolved = await drain_watch_deliveries(watch_store, UNRESTRICTED_HOST_POLICY, lambda: due_at)
    assert resolved == 1
    assert _rows(watch_store) == []


async def test_permanent_4xx_deletes_row(watch_store, monkeypatch):
    """Mutant: treat permanent 4xx as retryable => row backed off instead of deleted."""
    rows = await _drain_one_failure(
        watch_store,
        monkeypatch,
        DeliveryFailed("webhook receiver refused (404)", retryable=False),
    )
    assert rows == []


async def test_stale_claim_recovery_drains_stuck_row(watch_store, monkeypatch):
    """Mutant: stale-claim query ignores claim_at => a previously-claimed stuck row
    is never reclaimed; this proves a stuck-claimed row becomes deliverable after
    the claim window."""
    from crawlutron.storage import watch_deliveries

    watch = _seed_delivery(watch_store)

    # Manually claim the delivery row, simulating a drainer that died mid-flight
    # (the P1 bug left rows in exactly this state on transport error).
    claimed = watch_store.claim_due_deliveries(NOW, "stuck-token", claim_seconds=300.0)
    assert len(claimed) == 1
    row = claimed[0]
    assert row.claim_token == "stuck-token"
    assert row.attempts == 0

    delivered: list[str] = []

    async def _ok(url, payload, *, host_policy=None, delivery_id=None, **_kwargs):
        delivered.append(url)

    monkeypatch.setattr(watch_deliveries, "deliver_pinned_webhook", _ok)

    # Before claim window expires: not reclaimable.
    resolved_early = await drain_watch_deliveries(watch_store, UNRESTRICTED_HOST_POLICY, lambda: NOW + 100)
    assert resolved_early == 0
    assert len(_rows(watch_store)) == 1
    assert _rows(watch_store)[0][4] == "stuck-token"  # still claimed

    # After claim window expires: reclaimed and delivered.
    resolved = await drain_watch_deliveries(watch_store, UNRESTRICTED_HOST_POLICY, lambda: NOW + 301)
    assert resolved == 1
    assert delivered == [WEBHOOK]
    assert _rows(watch_store) == []

    reloaded = await watch_store.aget(watch.watch_id)
    assert reloaded.status.value == "active"


async def test_unexpected_exception_does_not_leave_a_forever_claimed_row(watch_store, monkeypatch):
    """Mutant: catch only DeliveryFailed/HTTPError => unexpected exception
    propagates and leaves the row claimed with attempts=0 (stuck forever)."""
    rows = await _drain_one_failure(watch_store, monkeypatch, RuntimeError("bug"))

    # Not stuck claimed: row is resolved (deleted as terminal failure).
    assert rows == []
