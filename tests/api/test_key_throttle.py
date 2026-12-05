"""Key-verification metering (#653): the pre-auth PBKDF2 amplifier is throttled.

N consecutive failed verifies from the same presented key id trip a fail-closed
cooldown at the single chokepoint (get_caller_identity's wrapper), not per-door.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from crawlutron.service.errors import KeyVerifyThrottled
from crawlutron.storage.caller_key_store import CallerKeyStore
from crawlutron_rest.api.throttle import Throttle
from tests._clocks import arrange_clock

_UNKNOWN_KEY = "not-even-a-key"


def test_consecutive_failed_verifies_trip_cooldown(tmp_path):
    """N consecutive misses from one presented key id refuse BEFORE the PBKDF2
    burns again; a hit path (different key id) is untouched."""
    store = CallerKeyStore(tmp_path / "keys.db")
    throttle = Throttle()
    good = store.issue_key("agent-a")
    other = store.issue_key("agent-b")
    bad_id = "ck_0123456789abcdef.wrong-body"

    for _ in range(Throttle.MAX_FAILURES):
        assert store.verify_key(bad_id) is None
        throttle.record_failure(bad_id)

    # The cooldown is fail-closed: even the LIVE secret for that id is refused.
    refused = store.verify_key(good.secret)
    assert refused is not None  # the store itself is not the meter
    with pytest.raises(KeyVerifyThrottled) as raised:
        throttle.check(bad_id)
    assert raised.value.status == 429
    assert raised.value.code == "key_verify_throttled"

    # A different key id has its own bucket and stays clean.
    throttle.check(other.secret)


def test_an_in_memory_unordered_reading_cools_instead_of_admitting():
    """The unbound path is fail-closed too: an unordered reading cannot expire a
    cooldown early, mirroring the store's ``not (cooldown_until <= now)``."""
    readings = [0.0]
    throttle = Throttle(clock=lambda: readings[0])
    for _ in range(Throttle.MAX_FAILURES):
        throttle.record_failure(_UNKNOWN_KEY)
    readings[0] = float("nan")
    with pytest.raises(KeyVerifyThrottled):
        throttle.check(_UNKNOWN_KEY)


def test_throttle_is_per_entry_point_not_per_door():
    """The meter lives at the verification chokepoint: one instance answers for
    every auth-bearing door, keyed by the presented credential, not by route."""
    throttle = Throttle()
    garbage = "not-even-a-key"

    for _ in range(Throttle.MAX_FAILURES):
        throttle.record_failure(garbage)

    # The same instance refuses on any door's behalf once the bucket is full.
    with pytest.raises(KeyVerifyThrottled) as raised:
        throttle.check(garbage)
    assert raised.value.status == 429


def test_successful_verify_resets_the_counter(tmp_path):
    """A hit clears the bucket: a caller who fat-fingers once then succeeds is
    not on a hair-trigger ladder."""
    store = CallerKeyStore(tmp_path / "keys.db")
    throttle = Throttle()
    issued = store.issue_key("agent-a")

    for _ in range(Throttle.MAX_FAILURES - 1):
        throttle.record_failure(issued.secret)
    assert store.verify_key(issued.secret) is not None
    throttle.record_success(issued.secret)
    # Zero failures left: one more miss does not trip the cooldown.
    throttle.record_failure(issued.secret)
    throttle.check(issued.secret)


def _flood_remote(throttle: Throttle, remote: str, failures: int) -> None:
    """Record ``failures`` distinct bad secrets from one remote IP."""
    for i in range(failures):
        throttle.record_failure(f"ck_{i:016x}.secret-{i}", remote)


def _assert_ip_refuses(throttle: Throttle, presented: str, remote: str) -> None:
    """The presented credential from ``remote`` refuses with the 429 shape."""
    with pytest.raises(KeyVerifyThrottled) as raised:
        throttle.check(presented, remote)
    assert raised.value.status == 429


def test_per_ip_cap_aggregates_distinct_secrets():
    """Distinct secrets from one IP share one IP bucket; a different IP is clean."""
    throttle = Throttle()
    remote = "203.0.113.9"
    other_ip = "203.0.113.10"

    _flood_remote(throttle, remote, Throttle.IP_MAX_FAILURES)
    # The per-IP cap is hit even though THIS secret's own bucket is not full:
    # each secret fails alone, but the IP ledger aggregates them.
    _assert_ip_refuses(throttle, "ck_feedface00000000.a-fresh-secret", remote)
    throttle.check("ck_feedface00000000.a-fresh-secret", other_ip)


def test_success_does_not_launder_an_ips_failure_count():
    """A valid secret's success clears its own bucket, never the remote IP's."""
    throttle = Throttle()
    remote = "203.0.113.11"
    _flood_remote(throttle, remote, Throttle.IP_MAX_FAILURES - 1)
    throttle.record_success("ck_cafebabe00000000.good", remote)
    # One more bad secret reaches the cap and cools the IP bucket despite the hit.
    throttle.record_failure("ck_0123456789abcdef.last-bad", remote)
    _assert_ip_refuses(throttle, "ck_9999999900000000.any-secret", remote)


def test_throttle_state_is_registered_process_state():
    """The meter is process state like every other holder (#621): it registers
    a reset/probe pair with the registry."""
    import crawlutron_rest.api.throttle as throttle_mod
    from crawlutron.runtime import process_state

    process_state.reset_all_process_state()
    assert process_state.owner_has_state("crawlutron_rest.api.throttle") is False
    throttle = throttle_mod.shared_throttle()
    throttle.record_failure("ck_0123456789abcdef.x")
    assert process_state.owner_has_state("crawlutron_rest.api.throttle") is True


def _assert_429(exc: BaseException) -> None:
    """The meter's one refusal shape, as every #659 refusal reads it."""
    assert isinstance(exc, KeyVerifyThrottled), exc
    assert exc.status == 429, exc


def _refuses(throttle: Throttle, presented: str) -> None:
    """The presented credential's next verify raises the 429 refusal."""
    with pytest.raises(Exception) as raised:
        throttle.check(presented)
    _assert_429(raised.value)


async def _crawl_key_refusals(
    client, secrets: list[str], last: str
) -> tuple[list[httpx.Response], httpx.Response]:
    """POST each garbage secret to /v1/crawl; return the 401s then one 429."""
    responses = []
    for secret in secrets:
        responses.append(
            await client.post(
                "/v1/crawl",
                headers={"X-API-Key": secret},
                json={"url": "http://example.com/", "async_mode": True},
            )
        )
    final = await client.post(
        "/v1/crawl",
        headers={"X-API-Key": last},
        json={"url": "http://example.com/", "async_mode": True},
    )
    return responses, final


def _assert_all_401_then_429(responses, throttled) -> None:
    """Every key-verify miss is a 401; the capped one is a key_verify 429."""
    assert all(r.status_code == 401 for r in responses), [r.status_code for r in responses]
    assert throttled.status_code == 429, throttled.text
    assert throttled.json()["code"] == "key_verify_throttled"


async def test_door_refuses_throttled_key_without_pbkdf2(tmp_path):
    """Over HTTP: N garbage keys from one bucket hit 401 PBKDF2 cost then 429;
    the meter refuses without running another PBKDF2."""
    from crawlutron.storage import caller_key_store
    from tests.factories.client import isolation_client

    garbage = "ck_0123456789abcdef.wrong-body"
    async with isolation_client(tmp_path) as (client, _store, _results, _keys):
        calls_before = caller_key_store.pbkdf2_calls
        responses, throttled = await _crawl_key_refusals(client, [garbage] * Throttle.MAX_FAILURES, garbage)
        _assert_all_401_then_429(responses, throttled)
        after = caller_key_store.pbkdf2_calls - calls_before
        assert after == Throttle.MAX_FAILURES, f"burned {after} PBKDF2 calls"


async def test_rotating_garbage_secrets_hits_per_ip_cap(tmp_path):
    """Rotating DISTINCT garbage secrets from one IP trips the per-IP key-verify
    cap -- the (IP_MAX_FAILURES+1)th distinct secret is refused 429."""
    from tests.factories.client import isolation_client

    async with isolation_client(tmp_path) as (client, _store, _results, _keys):
        rotations = [f"ck_{i:016x}.rotating-{i}" for i in range(Throttle.IP_MAX_FAILURES)]
        responses, throttled = await _crawl_key_refusals(
            client, rotations, "ck_faceb00c00000000.rotating-last"
        )
        _assert_all_401_then_429(responses, throttled)


def test_cooldown_survives_a_capacity_flood():
    """#675: an active cooldown survives the LRU cap -- a flood cannot launder
    a cooldown victim's ledger (the surviving owner of the #663 retention pin,
    whose sweep mechanism was deleted with the mint budget)."""
    state, clock = arrange_clock(start=100.0)
    throttle = Throttle(clock=clock)
    victim = "ck_0123456789abcdef.victim"
    for _ in range(Throttle.MAX_FAILURES):
        throttle.record_failure(victim)
    _refuses(throttle, victim)

    for i in range(1200):
        throttle.record_failure(f"ck_{i:016x}.flood-{i}")
    _refuses(throttle, victim)


def test_cooldown_expiry_rearms_the_bucket():
    """#661: after a cooldown elapses, ONE wrong guess must not re-trip an
    instant re-cooldown -- the expired cooldown clears the failure ladder, so
    the next MAX_FAILURES guesses are needed before cooling again."""
    state, clock = arrange_clock(start=100.0)
    throttle = Throttle(clock=clock)
    presented = "dummy_key_throttle_dummy_key_throttle_dummy"

    for _ in range(Throttle.MAX_FAILURES):
        throttle.record_failure(presented)
    _refuses(throttle, presented)

    state["now"] += 61.0
    # The cooldown has expired; one wrong guess must NOT re-arm it...
    throttle.record_failure(presented)
    throttle.check(presented)
    # ...and the full ladder must survive: MAX_FAILURES-1 more guesses stay
    # admitted, the MAX_FAILURES-th re-cools.
    for _ in range(Throttle.MAX_FAILURES - 2):
        throttle.record_failure(presented)
        throttle.check(presented)
    throttle.record_failure(presented)
    _refuses(throttle, presented)


class _RacyThrottle(Throttle):
    """Pre-fix shape: bucket resolved under the lock, mutation outside it --
    the lost-update window #703 closed. A gate barrier makes every worker
    read before any worker stores; the lock is released first: no deadlock."""

    def __init__(self, *, clock, gate):
        super().__init__(clock=clock)
        self._read_gate = gate

    def record_failure(self, presented: str, remote: str | None = None) -> None:
        # Pre-fix shape: resolve under the lock, then mutate outside it.
        with self._lock:
            bucket = self._kv_get_or_mint(presented, self._clock(), self.MAX_FAILURES)
        self._kv_record_into(bucket, self._clock())

    def _kv_record_into(self, bucket, now):
        current = bucket.failures
        # Rendezvous: every worker reads before any worker stores.
        self._read_gate.wait()
        bucket.failures = current + 1


def _run_concurrent(throttle: Throttle, key: str, count: int) -> None:
    """Run `count` concurrent record_failure calls on `key`, asserting every
    worker completes without raising; the caller-provided throttle's gate
    drives the interleaving under test."""
    outcomes: list[Exception | None] = []

    def worker() -> None:
        try:
            throttle.record_failure(key)
        except Exception as exc:
            outcomes.append(exc)
        else:
            outcomes.append(None)

    with ThreadPoolExecutor(max_workers=count) as pool:
        [pool.submit(worker) for _ in range(count)]
    assert len(outcomes) == count, outcomes
    assert not any(outcomes), outcomes


def test_concurrent_record_failure_loses_increments_without_lock():
    """#703 bug class, deterministic: without the lock every worker reads
    failures == 0 and stores 1, so the counter ends at 1, never reaching
    MAX_FAILURES or cooling; no deadlock, no sleeps, no GIL timing."""
    count = Throttle.MAX_FAILURES
    key = "test-key-throttle-abc"
    state, clock = arrange_clock(start=100.0)
    gate = threading.Barrier(count)
    throttle = _RacyThrottle(clock=clock, gate=gate)

    _run_concurrent(throttle, key, count)

    # Barriered reads all see 0, so exactly one increment survives; no cooldown.
    throttle.check(key)


def test_concurrent_failures_reach_cooldown_threshold():
    """N concurrent failures on one credential serialize under the lock and
    reach the cooldown threshold; no increment is lost. The fix makes it."""
    count = Throttle.MAX_FAILURES
    key = "ck_0123456789abcdef.concurrent"
    state, clock = arrange_clock(start=100.0)
    throttle = Throttle(clock=clock)

    _run_concurrent(throttle, key, count)

    # All N failures landed: bucket at threshold, fail-closed.
    with pytest.raises(KeyVerifyThrottled) as raised:
        throttle.check(key)
    assert raised.value.status == 429


def test_a_proven_key_is_not_locked_out_by_a_cotenants_guesses(tmp_path):
    """A key already proved valid from one IP still checks after a stranger
    behind that IP burns the shared guess-ledger with its own failures (#1342)."""
    store = CallerKeyStore(tmp_path / "keys.db")
    throttle = Throttle()
    good = store.issue_key("good-tenant")
    remote = "198.51.100.44"

    assert store.verify_key(good.secret) is not None
    throttle.record_success(good.secret, remote)
    _flood_remote(throttle, remote, Throttle.IP_MAX_FAILURES)

    # The stranger's own guess still trips the shared IP cap.
    _assert_ip_refuses(throttle, "ck_0000000000000000.guess", remote)
    # The proven key is a verified identity, not another guess.
    throttle.check(good.secret, remote)


async def test_a_verified_key_still_answers_from_a_poisoned_ip(tmp_path):
    """Contract gate (#1034): through the real /v1/crawl door, a key proved
    from one address still crawls after junk guesses cool that same address."""
    from tests.factories.client import isolation_client

    async with isolation_client(tmp_path) as (client, _store, _results, keys):
        good = (await keys.aissue_key("co-tenant")).secret
        body = {"url": "http://example.com/", "async_mode": True}
        first = await client.post("/v1/crawl", headers={"X-API-Key": good}, json=body)
        assert first.status_code == 202, first.text

        for i in range(Throttle.IP_MAX_FAILURES):
            refused = await client.post(
                "/v1/crawl",
                headers={"X-API-Key": f"ck_{i:016x}.junk-{i}"},
                json=body,
            )
            assert refused.status_code == 401, refused.text

        still = await client.post("/v1/crawl", headers={"X-API-Key": good}, json=body)
        assert still.status_code == 202, still.text
