"""Watch store: registration, due-window, and check-recording contracts.

Every clock in here is injected: the store takes ``now`` on every mutating
call, so no test (and no production path) depends on wall time.
"""

import logging
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.watch_status import WatchStatus
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.vocabulary.taxonomy import CrawlClassification
from safe_url.host_policy import HostPolicy
from tests._policy_factories import canonical

NOW = 1_000_000.0
INTERVAL = 3600


def register(store, url="https://example.com/feed.xml", *, at=NOW, interval=INTERVAL, webhook=None):
    """Create a watch through the production seam, admitted the way production admits."""
    target = None if webhook is None else WebhookTarget.admit(webhook, host_policy=HostPolicy.unrestricted())
    return store.create(canonical(url), webhook_url=target, interval_seconds=interval, now=at)


def claimed_record(
    store,
    watch_id,
    *,
    outcome,
    at=NOW,
    next_at=NOW + INTERVAL,
    token,
    claim_at=None,
    **extra,
):
    """Claim the row (at ``claim_at``, defaulting to ``at``) and record
    ``outcome`` under ``token``; the arrange step every verdict test needs."""
    store.claim_due(claim_at if claim_at is not None else at, token, claim_seconds=300.0)
    return store.record_check(
        watch_id,
        outcome=outcome,
        now=at,
        next_check_at=next_at,
        claimed_by=token,
        **extra,
    )


def test_registration_round_trips_what_was_declared(watch_store):
    state = register(watch_store, webhook="https://example.com/hook")

    assert state.url == canonical("https://example.com/feed.xml").raw
    assert state.webhook_url == "https://example.com/hook"
    assert state.interval_seconds == INTERVAL
    # A watch starts one full interval out, with no check behind it.
    assert state.next_check_at == NOW + INTERVAL
    assert state.last_outcome is None
    assert state.consecutive_failures == 0
    assert state.validators.etag is None

    assert [row.watch_id for row in watch_store.list_watches()] == [state.watch_id]


def test_watch_ids_are_distinct_and_resolve_to_their_own_row(watch_store):
    first = register(watch_store, url="https://example.com/a")
    second = register(watch_store, url="https://example.com/b")

    assert first.watch_id != second.watch_id
    assert watch_store.get(first.watch_id).url == canonical("https://example.com/a").raw
    assert watch_store.get(second.watch_id).url == canonical("https://example.com/b").raw


def test_poll_only_watch_persists_a_missing_webhook(watch_store):
    state = register(watch_store)

    assert state.webhook_url is None
    assert watch_store.get(state.watch_id).webhook_url is None


def test_due_selects_matured_watches_earliest_first(watch_store):
    early = register(watch_store, url="https://example.com/early", interval=60)
    late = register(watch_store, url="https://example.com/late", interval=600)

    # Nothing has matured: a watch is never due before its first interval.
    assert watch_store.due(NOW + 30) == []

    due = watch_store.due(NOW + 120)
    assert [row.watch_id for row in due] == [early.watch_id]

    # due is read-only: a sweep that dies before recording leaves the watch due, so a check is at-least-once
    # rather than silently skipped.
    assert [row.watch_id for row in watch_store.due(NOW + 121)] == [early.watch_id]

    both = watch_store.due(NOW + 700)
    assert [row.watch_id for row in both] == [early.watch_id, late.watch_id]


def test_record_check_moves_the_schedule(watch_store):
    state = register(watch_store)
    checked_at = NOW + INTERVAL
    watch_store.claim_due(checked_at, "sweeper-a", claim_seconds=300.0)
    # A prior successful fetch established the etag; the revalidation below kept it
    # and is the one whose schedule move this test reads.
    claimed_record(
        watch_store,
        state.watch_id,
        token="sweeper-a",
        outcome=CrawlClassification.rendered,
        at=NOW,
        next_at=checked_at,
        etag="v1",
    )
    claimed_record(
        watch_store,
        state.watch_id,
        token="sweeper-a",
        outcome=CrawlClassification.not_modified,
        at=checked_at,
        next_at=checked_at + INTERVAL,
    )

    reloaded = watch_store.get(state.watch_id)
    assert reloaded.last_checked_at == checked_at
    assert reloaded.last_outcome == CrawlClassification.not_modified
    assert reloaded.validators.etag == "v1"
    assert reloaded.next_check_at == checked_at + INTERVAL
    assert watch_store.due(checked_at) == []
    assert [row.watch_id for row in watch_store.due(checked_at + INTERVAL)] == [state.watch_id]


def test_modified_outcome_moves_the_change_clock(watch_store):
    state = register(watch_store)
    first_seen = NOW + INTERVAL

    claimed_record(
        watch_store,
        state.watch_id,
        token="sweeper-a",
        outcome=CrawlClassification.rendered,
        at=first_seen,
        next_at=first_seen + INTERVAL,
        claim_at=first_seen,
    )
    later = first_seen + INTERVAL
    claimed_record(
        watch_store,
        state.watch_id,
        token="sweeper-a",
        outcome=CrawlClassification.not_modified,
        at=later,
        next_at=later + INTERVAL,
        claim_at=later,
    )

    # The change clock holds the last modified check, not the last check.
    assert watch_store.get(state.watch_id).last_changed_at == first_seen


def test_error_outcome_extends_the_failure_streak_and_success_resets_it(watch_store):
    state = register(watch_store)

    claimed_record(
        watch_store,
        state.watch_id,
        token="sweeper-a",
        outcome=CrawlClassification.site_error,
        at=NOW + INTERVAL,
        next_at=NOW + 2 * INTERVAL,
        claim_at=NOW + 2 * INTERVAL,
    )
    claimed_record(
        watch_store,
        state.watch_id,
        token="sweeper-a",
        outcome=CrawlClassification.site_error,
        at=NOW + INTERVAL + 1,
        next_at=NOW + 2 * INTERVAL,
        claim_at=NOW + 2 * INTERVAL,
    )
    assert watch_store.get(state.watch_id).consecutive_failures == 2

    claimed_record(
        watch_store,
        state.watch_id,
        token="sweeper-a",
        outcome=CrawlClassification.not_modified,
        at=NOW + 2 * INTERVAL,
        next_at=NOW + 3 * INTERVAL,
        claim_at=NOW + 3 * INTERVAL,
    )
    assert watch_store.get(state.watch_id).consecutive_failures == 0


def test_a_skipped_check_is_not_a_failure(watch_store):
    """A robots-txt refusal is a deliberate non-attempt, not an error: it must not
    grow the failure streak, so a persistent refusal cannot climb monotonically
    without a deactivation path (#335)."""
    state = register(watch_store)
    claimed_record(
        watch_store,
        state.watch_id,
        token="sweeper-a",
        outcome=CrawlClassification.robots_disallowed,
        at=NOW,
        next_at=NOW + INTERVAL,
    )

    assert watch_store.get(state.watch_id).consecutive_failures == 0


def test_validator_replacement_is_wholesale(watch_store):
    """A 200 whose origin dropped the ETag clears it; no merge resurrects it."""
    state = register(watch_store)
    claimed_record(
        watch_store,
        state.watch_id,
        token="sweeper-a",
        outcome=CrawlClassification.rendered,
        at=NOW,
        next_at=NOW + INTERVAL,
        etag="v1",
    )
    claimed_record(
        watch_store,
        state.watch_id,
        token="sweeper-a",
        outcome=CrawlClassification.rendered,
        at=NOW + INTERVAL,
        next_at=NOW + 2 * INTERVAL,
    )

    assert watch_store.get(state.watch_id).validators.etag is None


def test_delete_reports_whether_the_watch_existed(watch_store):
    state = register(watch_store)

    assert watch_store.delete(state.watch_id) is True
    assert watch_store.get(state.watch_id) is None
    assert watch_store.delete(state.watch_id) is False


def test_count_for_owner_counts_only_active_watches(watch_store):
    """A deactivated watch must not consume the caller's registration cap: the cap
    bounds live scheduling load, and the sweep never runs a deactivated row."""
    watch = watch_store.create(
        canonical("https://example.com/a"), interval_seconds=INTERVAL, now=NOW, owner="caller-1"
    )
    assert watch_store.count_for_owner("caller-1") == 1

    watch_store.deactivate(watch.watch_id, now=NOW, next_check_at=NOW + 10_000 * INTERVAL)

    assert watch_store.count_for_owner("caller-1") == 0


def test_count_for_owner_still_counts_its_owner_and_no_one_else(watch_store):
    """The active-count baseline: ownership filtering stays exactly as it was."""
    register(watch_store, url="https://example.com/a")
    register(watch_store, url="https://example.com/b")

    assert watch_store.count_for_owner("") == 2
    assert watch_store.count_for_owner("caller-x") == 0


def test_a_failed_check_does_not_stop_counting_a_watch(watch_store):
    """A non-terminal failure keeps the watch active and counted; only a
    ``deactivate`` (terminal status) releases the cap slot."""
    watch = register(watch_store, url="https://example.com/a")
    claimed_record(
        watch_store,
        watch.watch_id,
        token="sweeper-a",
        outcome=CrawlClassification.site_error,
        at=NOW,
        next_at=NOW + INTERVAL,
        claim_at=NOW + INTERVAL,
    )

    assert watch_store.count_for_owner("") == 1


def test_get_of_unknown_watch_is_none(watch_store):
    assert watch_store.get("nonexistent") is None


def test_non_positive_interval_is_rejected(watch_store):
    with pytest.raises(ValueError):
        register(watch_store, interval=0)


def test_deactivate_records_the_terminal_reason_it_was_given(watch_store):
    """The stored reason is the terminal classification the caller carries (#368)."""
    state = register(watch_store)

    watch_store.deactivate(
        state.watch_id,
        now=NOW,
        next_check_at=NOW + INTERVAL,
        reason=CrawlClassification.robots_disallowed,
    )

    reloaded = watch_store.get(state.watch_id)
    assert reloaded.status.name == "DEACTIVATED"
    assert reloaded.last_outcome == CrawlClassification.robots_disallowed, (
        "deactivate hardcoded site_error, losing the robots refusal reason"
    )


@pytest.mark.parametrize(
    "token,expected",
    [
        ("sweeper-a", WatchStatus.DEACTIVATED),
        ("sweeper-b", WatchStatus.ACTIVE),
    ],
)
def test_deactivate_respects_the_claim_token(watch_store, token, expected):
    """A deactivate lands under the row's claim token and is refused under a
    foreign one: the store is the claim-ownership chokepoint (#956)."""
    state = register(watch_store)
    watch_store.claim_due(NOW + INTERVAL, "sweeper-a", claim_seconds=300.0)
    watch_store.deactivate(
        state.watch_id,
        now=NOW + INTERVAL,
        next_check_at=NOW + 2 * INTERVAL,
        claimed_by=token,
    )
    assert watch_store.get(state.watch_id).status is expected


def test_due_caps_at_one_sweep_tick(watch_store):
    """due returns at most one sweep batch size: one sweep cannot
    materialize the whole watches table (#1087)."""
    limit = watch_store.sweep_batch_size()
    for i in range(limit + 3):
        watch_store.create(canonical(f"https://example.com/{i}"), interval_seconds=INTERVAL, now=0.0)
    due_now = NOW + INTERVAL

    first = watch_store.due(due_now)
    assert len(first) <= limit

    # due is read-only: the same capped set is still due on the next call.
    second = watch_store.due(due_now)
    assert len(second) == len(first)
    assert [row.watch_id for row in first] == [row.watch_id for row in second]


def test_claim_due_caps_at_one_sweep_tick(watch_store):
    """claim_due returns at most one sweep batch size per pass; the
    remainder stays claimable on the next call (#1087)."""
    limit = watch_store.sweep_batch_size()
    for i in range(limit + 3):
        watch_store.create(canonical(f"https://example.com/{i}"), interval_seconds=INTERVAL, now=0.0)
    due_now = NOW + INTERVAL

    first = watch_store.claim_due(due_now, "sweeper-a", claim_seconds=300.0)
    assert len(first) <= limit

    # A different sweeper's token claims the remainder.
    second = watch_store.claim_due(due_now, "sweeper-b", claim_seconds=300.0)
    assert len(second) > 0
    assert len(first) + len(second) == limit + 3

    # Nothing left to claim.
    third = watch_store.claim_due(due_now, "sweeper-c", claim_seconds=300.0)
    assert third == []


@pytest.mark.parametrize(
    ("raw", "reclaimed", "warned"),
    [
        (float("inf"), True, True),
        (float("-inf"), True, False),
        (float("nan"), True, False),
        ("not-a-time", True, False),
        (NOW + INTERVAL, False, False),
    ],
    ids=["inf", "-inf", "nan", "text", "fresh"],
)
def test_an_undatable_claim_stamp_never_wedges_the_row(watch_store, caplog, raw, reclaimed, warned):
    """SQL sorts infinity and text after every date, so the claim door judges the stamp in Python."""
    state = register(watch_store)
    assert watch_store.claim_due(NOW + INTERVAL, "sweeper-a", claim_seconds=300.0)
    with closing(sqlite3.connect(watch_store.db_path)) as connection:
        connection.execute("UPDATE watches SET claimed_at = ? WHERE watch_id = ?", (raw, state.watch_id))
        connection.commit()

    with caplog.at_level(logging.WARNING):
        second = watch_store.claim_due(NOW + INTERVAL + 1, "sweeper-b", claim_seconds=300.0)

    assert [row.watch_id for row in second] == ([state.watch_id] if reclaimed else [])
    assert [r.getMessage() for r in caplog.records if r.getMessage() == "persisted_numeric_corrupt"] == (
        ["persisted_numeric_corrupt"] if warned else []
    )


def test_sweep_batch_size_is_independent_of_max_batch_size(watch_store, monkeypatch):
    """The sweep batch is engine sizing, not a derivative of the crawl batch:
    moving max_batch_size must not move sweep_batch_size (#1087)."""
    from crawlutron.config import settings_cache

    assert watch_store.sweep_batch_size() == 50, "the sweep batch moved off its pinned value"
    # Every settings door a future derivation could reach: a frozen dataclass
    # ignores a class-attribute patch, so replace the cached accessor itself.
    resized = replace(CrawlerSettings.from_mapping(), max_batch_size=999)
    monkeypatch.setattr(settings_cache, "get_cached_settings", lambda: resized)
    assert settings_cache.get_cached_settings().max_batch_size == 999
    assert watch_store.sweep_batch_size() == 50, "the sweep batch followed the crawl batch"


def test_the_ownerless_webhook_purge_nulls_only_the_anonymous_targets(tmp_path, monkeypatch):
    """#1151: a webhook watch with owner '' is the anonymous relay. The one-shot
    migration clears its target (the row stays an active poll watch), while a
    keyed caller's target and a poll-only row are untouched."""
    from crawlutron.storage.migrations.manifest import MIGRATION_SEQUENCES, StoreSchema
    from crawlutron.storage.watch_store import WatchStore

    db_path = tmp_path / "watches.db"
    target = WebhookTarget.admit("https://example.com/hook", host_policy=HostPolicy.unrestricted())
    pre_purge = tuple(
        migration
        for migration in MIGRATION_SEQUENCES[StoreSchema.WATCHES]
        if migration != "0004_watches_null_ownerless_webhooks"
    )
    with monkeypatch.context() as patch:
        patch.setitem(MIGRATION_SEQUENCES, StoreSchema.WATCHES, pre_purge)
        before = WatchStore(db_path, encryption_key="test-watch-key")
        anonymous = before.create(
            canonical("https://example.com/relay"), webhook_url=target, interval_seconds=INTERVAL, now=NOW
        )
        owned = before.create(
            canonical("https://example.com/owned"),
            webhook_url=target,
            interval_seconds=INTERVAL,
            now=NOW,
            owner="key_a",
        )
        poll_only = before.create(canonical("https://example.com/poll"), interval_seconds=INTERVAL, now=NOW)
        before.close()

    reopened = WatchStore(db_path, encryption_key="test-watch-key")
    try:
        purged = reopened.get(anonymous.watch_id)
        assert purged is not None
        assert purged.webhook_url is None
        # A purge, not a deletion: the anonymous watch survives as a poll watch.
        assert purged.status is WatchStatus.ACTIVE
        owned_after = reopened.get(owned.watch_id)
        assert owned_after is not None
        assert owned_after.webhook_url == "https://example.com/hook"
        poll_after = reopened.get(poll_only.watch_id)
        assert poll_after is not None
        assert poll_after.webhook_url is None
    finally:
        reopened.close()
