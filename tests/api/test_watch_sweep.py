"""The origin is a real HTTP server answering genuine ``304``s, so revalidation is answered by the wire; the
delivery call is the one stub here (the sweeper's scheduling/announcement decisions), while the funnel is
``webhooks``' contract. Terminal-refusal deactivations live in test_watch_refusal_deactivation.py.
"""

import asyncio

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.watch_state import WatchState
from crawlutron.models.watch_status import WatchStatus
from crawlutron.service import watch_sweep
from crawlutron.service.caller_concurrency import CallerConcurrencyTracker
from crawlutron.service.watch_sweep import WatchSweeper, sweep_watches_forever
from crawlutron.storage.caller_key_store import CallerKeyStore
from crawlutron.storage.result_store import CrawlSpillStore
from crawlutron.storage.watch_deliveries import drain_watch_deliveries
from crawlutron.vocabulary.taxonomy import CrawlClassification
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical
from tests._watch_harnesses import (
    DEFAULT_TARGET,
    WATCH_INTERVAL,
    WATCH_WEBHOOK,
    capture_announcements,
    default_sweeper,
    loopback_url,
    register_watch,
    stub_transient_failure,
)
from tests.helpers.server import EtagHandler

NOW = 1_700_000_000.0
INTERVAL = WATCH_INTERVAL
WEBHOOK = WATCH_WEBHOOK
DEAD_ORIGIN = "http://127.0.0.1:9/"


async def _sweep(watch_store, stop: asyncio.Event, clock):
    """Drive the sweeper to shutdown under a hard wait_for: the bounded-run call
    shape every infinite-sweep test needs, so its timeout can never hang a suite."""
    await asyncio.wait_for(
        sweep_watches_forever(
            watch_store,
            host_policy=UNRESTRICTED_HOST_POLICY,
            settings=CrawlerSettings.from_mapping(),
            shutdown_event=stop,
            interval_seconds=0.0,
            clock=clock,
            spill_store=CrawlSpillStore(":memory:"),
        ),
        timeout=30,
    )


@pytest.fixture
def sweeper(watch_store):
    """A sweeper over this test's store; its in-memory spill store closes at teardown."""
    spill = CrawlSpillStore(":memory:")
    try:
        yield default_sweeper(watch_store, spill_store=spill)
    finally:
        spill.close()


@pytest.fixture
def announced(monkeypatch):
    """The announcements a pass handed the delivery funnel, in order."""
    return capture_announcements(monkeypatch)


@pytest.fixture
def origin_content():
    """Change the origin's representation for one test, restored afterwards."""
    saved = (EtagHandler.etag, EtagHandler.body)

    def change(etag: str, body: bytes) -> None:
        EtagHandler.etag = etag
        EtagHandler.body = body

    yield change
    EtagHandler.etag, EtagHandler.body = saved


_UNSET = object()


def register(
    watch_store,
    url,
    *,
    at: float = 0.0,
    target=_UNSET,
    owner: str = "key_a",
):
    """The suite's register; omit ``target`` for the standard webhook target,
    pass None for a poll-only watch. Webhook watches are owned by default now that
    an ownerless target is the anonymous relay (#1151); pass owner="" for it."""
    resolved = DEFAULT_TARGET if target is _UNSET else target
    return register_watch(watch_store, url, at=at, target=resolved, owner=owner)


async def _prime(sweeper, watch_store, server, announced) -> WatchState:
    """Register a watch against ``server``, run its first conditional check, and
    clear the announcement buffer so the follow-up check reports a fresh outcome.
    """
    watch = register(watch_store, canonical(origin_url(server)))
    await sweeper.sweep_once(now=NOW)
    # Deliver the enqueued outbox row so the follow-up starts with a clean ledger.
    await drain_watch_deliveries(watch_store, UNRESTRICTED_HOST_POLICY, lambda: NOW)
    announced.clear()
    return watch


def origin_url(server) -> str:
    """The loopback URL of a served fixture."""
    return loopback_url(server)


def _stub_transient_failure(monkeypatch) -> None:
    return stub_transient_failure(monkeypatch)


def _sweeper_for(watch_store, *, spill_store, keys=None, tracker=None):
    return WatchSweeper(
        watch_store,
        host_policy=UNRESTRICTED_HOST_POLICY,
        settings=CrawlerSettings.from_mapping(),
        spill_store=spill_store,
        key_store=keys,
        concurrency_tracker=tracker,
        job_store=None,
    )


async def test_a_first_check_records_what_the_origin_returned_and_announces_it(
    sweeper, watch_store, etag_server, announced
):
    watch = register(watch_store, canonical(origin_url(etag_server)))

    outcomes = await sweeper.sweep_once(now=NOW)
    # Deliver the enqueued outbox row through the captured transport double.
    await drain_watch_deliveries(watch_store, UNRESTRICTED_HOST_POLICY, lambda: NOW)

    assert outcomes == [CrawlClassification.rendered]
    reloaded = await watch_store.aget(watch.watch_id)
    assert reloaded.validators.etag == EtagHandler.etag
    assert reloaded.last_changed_at == NOW
    assert reloaded.next_check_at == NOW + INTERVAL
    assert len(announced) == 1
    delivered_url, payload = announced[0]
    assert delivered_url == WEBHOOK
    assert payload["watch_id"] == watch.watch_id
    assert payload["outcome"] == CrawlClassification.rendered


async def test_an_unchanged_origin_is_revalidated_conditionally_and_announces_nothing(
    sweeper, watch_store, etag_server, announced
):
    watch = await _prime(sweeper, watch_store, etag_server, announced)

    outcomes = await sweeper.sweep_once(now=NOW + INTERVAL)

    # A 304 is the whole point of the validators: the check cost a request and no body, and nothing downstream
    # heard about it.
    assert outcomes == [CrawlClassification.not_modified]
    reloaded = await watch_store.aget(watch.watch_id)
    assert reloaded.validators.etag == EtagHandler.etag
    assert reloaded.consecutive_failures == 0
    assert reloaded.next_check_at == NOW + 2 * INTERVAL
    assert announced == []


async def test_a_changed_origin_is_announced_again_with_the_new_validators(
    sweeper, watch_store, etag_server, announced, origin_content
):
    watch = await _prime(sweeper, watch_store, etag_server, announced)
    origin_content("v2", b"<html><body>changed</body></html>")

    outcomes = await sweeper.sweep_once(now=NOW + INTERVAL)
    # Deliver the enqueued outbox row through the captured transport double.
    await drain_watch_deliveries(watch_store, UNRESTRICTED_HOST_POLICY, lambda: NOW + INTERVAL)

    assert outcomes == [CrawlClassification.rendered]
    assert (await watch_store.aget(watch.watch_id)).validators.etag == "v2"
    assert len(announced) == 1
    assert announced[0][1]["url"] == watch.url


async def test_a_delivery_time_transport_failure_leaves_the_recorded_outcome_intact(
    sweeper, watch_store, etag_server, monkeypatch
):
    """A transport failure during outbox drain must not turn a good check into a
    failed one (#450, #2218): the outcome ``arecord_check`` already wrote stands,
    and the drain's failure handling never touches the watch row.

    Mutant: a drain delivery failure that corrupts/deactivates the watch row, or a
    transport exception that escapes the drain, would fail this assertion.
    """
    import httpx

    from crawlutron.storage import watch_deliveries

    watch = register(watch_store, canonical(origin_url(etag_server)))

    async def _transport_blip(*args, **kwargs):
        raise httpx.ConnectError("resolver timeout")

    monkeypatch.setattr(watch_deliveries, "deliver_pinned_webhook", _transport_blip)

    outcomes = await sweeper.sweep_once(now=NOW)
    assert outcomes == [CrawlClassification.rendered], outcomes

    # Drain attempts delivery; transport failure must back off the outbox row and
    # never touch the recorded watch outcome.
    await drain_watch_deliveries(watch_store, UNRESTRICTED_HOST_POLICY, lambda: NOW)

    reloaded = await watch_store.aget(watch.watch_id)
    assert (
        reloaded.validators.etag,
        reloaded.consecutive_failures,
        reloaded.next_check_at,
        reloaded.status,
    ) == (EtagHandler.etag, 0, NOW + INTERVAL, WatchStatus.ACTIVE)


async def test_an_ownerless_webhook_watch_is_deactivated_and_never_announced(
    sweeper, watch_store, etag_server, announced
):
    """#1151: a webhook watch with no owner is the anonymous relay. The sweep
    deactivates it exactly like a revoked owner's watch, and delivers nothing."""
    watch = register(watch_store, canonical(origin_url(etag_server)), owner="")

    outcomes = await sweeper.sweep_once(now=NOW)
    # A delivery would be a spawned task; yield once so it would land before reading.
    await asyncio.sleep(0)

    assert outcomes == [CrawlClassification.site_error], outcomes
    reloaded = await watch_store.aget(watch.watch_id)
    assert reloaded.status is WatchStatus.DEACTIVATED
    # The check never ran: no verdict was recorded and no target was delivered to.
    assert reloaded.last_checked_at is None
    assert announced == []


async def test_a_poll_only_watch_is_checked_and_announces_to_nobody(
    sweeper, watch_store, etag_server, announced
):
    register(watch_store, canonical(origin_url(etag_server)), target=None)

    outcomes = await sweeper.sweep_once(now=NOW)

    assert outcomes == [CrawlClassification.rendered]
    assert announced == []


async def test_a_failed_check_keeps_what_it_knew_and_announces_nothing(
    sweeper, watch_store, announced, monkeypatch
):
    """A check that reached no verdict is a failure, not a change: the stored validators survive and the
    streak grows, but it is not announced and is not deactivated (that is for a terminal refusal, #335).
    The crawl is stubbed so the failure is genuinely transient -- no admission verdict at all.
    """
    watch = register(watch_store, canonical(DEAD_ORIGIN))
    watch_store.claim_due(INTERVAL, "sweeper-a", claim_seconds=300.0)
    watch_store.record_check(
        watch.watch_id,
        outcome=CrawlClassification.rendered,
        now=0.0,
        next_check_at=INTERVAL,
        etag='"v1"',
        claimed_by="sweeper-a",
    )

    _stub_transient_failure(monkeypatch)
    outcomes = await sweeper.sweep_once(now=INTERVAL)

    assert outcomes == [CrawlClassification.unknown_error]
    reloaded = await watch_store.aget(watch.watch_id)
    assert reloaded.validators.etag == '"v1"'
    assert reloaded.consecutive_failures == 1
    assert reloaded.status is WatchStatus.ACTIVE
    assert announced == []


async def test_a_pass_with_nothing_due_checks_nothing(sweeper, watch_store, etag_server, announced):
    register(watch_store, canonical(origin_url(etag_server)), at=NOW)

    assert await sweeper.sweep_once(now=NOW - 1) == []
    assert announced == []


async def test_the_sweep_loop_passes_on_the_injected_clock_and_stops_on_the_event(
    watch_store, announced, monkeypatch
):
    """The loop ends when the deployment is told to, not when a timer happens to expire.
    The watch fails transiently (not a terminal refusal) so the streak drives
    the injected clock to the stop event (#335)."""
    watch = register(watch_store, canonical(DEAD_ORIGIN))

    _stub_transient_failure(monkeypatch)
    stop = asyncio.Event()

    passes = {"n": 0}

    def clock() -> float:
        """Three passes' worth of time, the last one raising the shutdown flag."""
        passes["n"] += 1
        # clock() runs once in sweep_watches_forever, once in _one_watch per pass,
        # and once in the spawned outbox drain; stop after three full passes.
        if passes["n"] >= 9:
            stop.set()
        return passes["n"] * INTERVAL

    await _sweep(watch_store, stop, clock)

    assert (await watch_store.aget(watch.watch_id)).consecutive_failures == 3


async def test_a_pass_that_raises_does_not_end_the_sweep(watch_store, monkeypatch):
    """One watch that makes the crawl raise must not silently stop the registry."""
    register(watch_store, canonical(DEAD_ORIGIN))
    attempts: list[int] = []
    stop = asyncio.Event()

    async def _explode(*args, **kwargs):
        attempts.append(1)
        if len(attempts) >= 3:
            stop.set()
        raise RuntimeError("the crawl raised")

    monkeypatch.setattr(watch_sweep, "execute_crawl", _explode)

    await _sweep(
        watch_store,
        stop,
        # Each pass advances past the rescheduled ``next_check_at`` of a
        # raising watch, so the clock follows the attempt counter to stay due.
        clock=lambda: (len(attempts) + 1) * INTERVAL,
    )

    assert len(attempts) == 3
    # The per-watch isolation rescheduled and flagged the raising watch rather than
    # leaving it due forever; a transient raise is not a refusal, so it stays active.
    reloaded = await watch_store.aget((await watch_store.alist_watches())[0].watch_id)
    assert (reloaded.consecutive_failures, reloaded.status) == (3, WatchStatus.ACTIVE)


async def test_a_raising_watch_does_not_starve_a_co_scheduled_watch(sweeper, watch_store, monkeypatch):
    """One due watch whose check raises must not prevent the watch sorted after it
    from being checked in the same pass (#228 / #207)."""
    blocking = register(watch_store, canonical(DEAD_ORIGIN), owner="key_alice")
    # A healthy watch -- the origin really answers, but the crawl raises first.
    healthy = register(watch_store, canonical(WEBHOOK))

    calls: list[str] = []

    async def _explode(payload, *, settings, shutdown_event, urls=None, spill_store=None):
        calls.append(payload.url)
        if payload.url == blocking.url:
            raise RuntimeError("blocking watch flow crashed")
        return {"request_id": "x", "submitted_count": 1, "policy_schema_version": "", "results": []}

    monkeypatch.setattr(watch_sweep, "execute_crawl", _explode)

    outcomes = await sweeper.sweep_once(now=NOW)

    # Both due watches were reached -- the raising one did not cut the pass short.
    assert set(calls) == {blocking.url, healthy.url}
    # The isolated failure is recorded as an error; the survivor is rescheduled.
    assert CrawlClassification.unknown_error in outcomes
    blocked_after = await watch_store.aget(blocking.watch_id)
    assert blocked_after.consecutive_failures == 1
    # The isolated failure was rescheduled to its next natural check, not hot-looped.
    assert blocked_after.next_check_at == NOW + INTERVAL


async def test_a_revoked_owner_watch_is_deactivated_by_the_sweep(watch_store, tmp_path, monkeypatch):
    """A watch whose owner key is gone stops issuing checks: the sweep deactivates
    it rather than running it under a dead identity forever (#207). The anonymous
    watch keeps checking and fails transiently, so it stays active (#335)."""
    keys = CallerKeyStore(tmp_path / "keys.db")
    issued = await keys.aissue_key("alice")
    secret = issued.secret
    record = await keys.averify_key(secret)
    assert record is not None
    owned = register(watch_store, canonical(DEAD_ORIGIN), owner=record.key_id)
    # The anonymous watch, by contrast, has no key to revoke and keeps checking.
    anonymous = register(watch_store, canonical(DEAD_ORIGIN), target=None, owner="")
    await keys.arevoke_key(record.key_id)
    _stub_transient_failure(monkeypatch)
    sweeper = _sweeper_for(watch_store, spill_store=CrawlSpillStore(":memory:"), keys=keys)

    outcomes = await sweeper.sweep_once(now=NOW)

    assert CrawlClassification.site_error in outcomes
    revoked = await watch_store.aget(owned.watch_id)
    assert revoked.status is WatchStatus.DEACTIVATED
    # The anonymous watch has no key to revoke: it was checked just like before.
    anonymous_after = await watch_store.aget(anonymous.watch_id)
    assert anonymous_after.status is WatchStatus.ACTIVE
    assert anonymous_after.last_checked_at is not None


async def _keyed_sweeper(watch_store, tmp_path, monkeypatch, *, capture: list[str] | None = None):
    """A sweeper over a keyed owner (``max_concurrency=1``) with its register and
    a recording ``execute_crawl``; returns ``(tracker, record, sweeper)``.
    """
    keys = CallerKeyStore(tmp_path / "keys.db")
    record = await keys.averify_key((await keys.aissue_key("agent-a", max_concurrency=1)).secret)
    assert record is not None
    register(watch_store, canonical(DEAD_ORIGIN), owner=record.key_id)
    tracker = CallerConcurrencyTracker()

    async def _exec(payload, *, settings, shutdown_event, urls=None, spill_store=None):
        if capture is not None:
            capture.append(payload.url)
        return {"request_id": "x", "submitted_count": 1, "policy_schema_version": "", "results": []}

    monkeypatch.setattr(watch_sweep, "execute_crawl", _exec)
    sweeper = _sweeper_for(
        watch_store,
        spill_store=CrawlSpillStore(":memory:"),
        keys=keys,
        tracker=tracker,
    )
    return tracker, record, sweeper


async def test_a_owner_at_quota_watch_check_skips_the_row_without_a_failure_record(
    watch_store, tmp_path, monkeypatch
):
    """A due watch whose owner is at their concurrency cap never ran: the row is
    skipped (no arecord_check, no streak growth, next_check_at untouched) and
    the next sweep retries -- a full parking lot does not make the car broken."""
    calls: list[str] = []
    tracker, record, sweeper = await _keyed_sweeper(watch_store, tmp_path, monkeypatch, capture=calls)
    await tracker.reserve(record.key_id)  # the owner's one slot is already taken
    watch = (await watch_store.alist_watches())[0]
    before = await watch_store.aget(watch.watch_id)

    outcomes = await sweeper.sweep_once(now=NOW)

    # The check never ran: the owner's quota refusal is not the site's health.
    assert calls == []
    assert outcomes == []
    after = await watch_store.aget(watch.watch_id)
    assert (after.consecutive_failures, after.next_check_at, after.last_checked_at) == (
        before.consecutive_failures,
        before.next_check_at,
        before.last_checked_at,
    )


async def test_a_owner_watch_check_releases_the_slot_after_a_check(watch_store, tmp_path, monkeypatch):
    """The concurrency slot a watch check reserves is released on completion (#325)."""
    tracker, record, sweeper = await _keyed_sweeper(watch_store, tmp_path, monkeypatch)

    await sweeper.sweep_once(now=NOW)

    # A check that completed released its owner slot rather than leaking it.
    assert await tracker.sync_in_flight(record.key_id) == 0
