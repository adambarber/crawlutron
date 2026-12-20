"""Effect batch and claim carriers: metadata propagation and renewal timing."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import cast

from crawlutron.service.effects import (
    EffectContainer,
    EffectKind,
    EffectOutcome,
    run_collect_batch,
    run_crawl_with_claim,
)
from crawlutron.service.errors import DomainError
from crawlutron.storage.job_store import JobStore


class _ClaimCounter:
    """Counts claim renewals; stays zero when a failed outcome returns before renew."""

    def __init__(self) -> None:
        self.renewals = 0

    async def arenew_job_claim(self, job_id: str, token: str, *, now: float) -> bool:
        del job_id, token, now
        self.renewals += 1
        return True


def _container() -> EffectContainer:
    return EffectContainer(concurrency_per_kind={EffectKind.FETCH: 1})


async def _run_claim(op: Callable[[], Awaitable[object]], store: _ClaimCounter, *, timeout: float = 1.0):
    return await run_crawl_with_claim(
        _container(),
        op,
        "https://example.test/",
        timeout,
        cast("JobStore", store),
        "job",
        "token",
    )


async def test_run_collect_batch_carries_failure_and_crash_metadata_without_items() -> None:
    """Mutant: dropping refusal/cause carriers on CollectedBatch."""
    refusal = DomainError(422, "bad_site", "not crawlable", {"field": "url"})

    async def _failing() -> object:
        raise refusal

    failed = await run_collect_batch(_container(), _failing, "https://example.test/", 1.0, 1.0)
    assert failed.outcome is EffectOutcome.FAILURE
    assert failed.items == ()
    assert failed.error == "not crawlable"
    assert failed.error_code == "bad_site"
    assert failed.refusal is refusal
    assert failed.cause is None
    crash = ValueError("kaboom")

    async def _crashing() -> object:
        raise crash

    crashed = await run_collect_batch(_container(), _crashing, "https://example.test/", 1.0, 1.0)
    assert crashed.outcome is EffectOutcome.CRASHED
    assert crashed.items == ()
    assert crashed.error == "kaboom"
    assert crashed.error_code == "effect_crashed"
    assert crashed.refusal is None
    assert crashed.cause is crash


async def test_run_collect_batch_carries_timed_out_metadata() -> None:
    """Mutant: clearing TIMED_OUT error/error_code/refusal/cause on the carrier path."""

    async def _hang() -> object:
        await asyncio.Event().wait()
        return None

    batch = await run_collect_batch(_container(), _hang, "https://example.test/", 0.01, 0.01)
    assert batch.outcome is EffectOutcome.TIMED_OUT
    assert batch.items == ()
    assert batch.error == "effect timed out"
    assert batch.error_code == "effect_timeout"
    assert batch.refusal is None
    assert batch.cause is None


async def test_run_collect_batch_returns_items_and_empty_metadata_on_success() -> None:
    """Quiet control: SUCCESS keeps output and carries no failure metadata."""

    async def _op() -> object:
        return "collected"

    batch = await run_collect_batch(_container(), _op, "https://example.test/", 1.0, 1.0)
    assert batch.outcome is EffectOutcome.SUCCESS
    assert batch.items == ("collected",)
    assert (batch.error, batch.error_code, batch.refusal, batch.cause) == (None, None, None, None)


async def test_run_crawl_with_claim_failure_skips_renewal_and_carries_refusal() -> None:
    """Mutant: renewing the claim or parsing items after a FAILURE outcome."""
    refusal = DomainError(409, "claim_conflict", "claim moved", {"job": "j"})
    store = _ClaimCounter()

    async def _op() -> object:
        raise refusal

    claim = await _run_claim(_op, store)
    assert claim.outcome is EffectOutcome.FAILURE
    assert claim.items == ()
    assert claim.still_owned is False
    assert claim.policy_manifest is None
    assert claim.error == "claim moved"
    assert claim.error_code == "claim_conflict"
    assert claim.refusal is refusal
    assert claim.cause is None
    assert store.renewals == 0


async def test_run_crawl_with_claim_crash_skips_renewal_and_carries_cause() -> None:
    """Mutant: renewing the claim or dropping cause after a CRASHED outcome."""
    crash = ValueError("crawl crashed")
    store = _ClaimCounter()

    async def _op() -> object:
        raise crash

    claim = await _run_claim(_op, store)
    assert claim.outcome is EffectOutcome.CRASHED
    assert claim.items == ()
    assert claim.still_owned is False
    assert claim.policy_manifest is None
    assert claim.error == "crawl crashed"
    assert claim.error_code == "effect_crashed"
    assert claim.refusal is None
    assert claim.cause is crash
    assert store.renewals == 0


async def test_run_crawl_with_claim_carries_timed_out_metadata_and_renews() -> None:
    """Mutant: clearing TIMED_OUT carrier metadata or skipping renewal on timeout."""
    store = _ClaimCounter()

    async def _hang() -> object:
        await asyncio.Event().wait()
        return None

    claim = await _run_claim(_hang, store, timeout=0.01)
    assert claim.outcome is EffectOutcome.TIMED_OUT
    assert claim.items == ()
    assert claim.still_owned is True
    assert claim.policy_manifest is None
    assert claim.error == "effect timed out"
    assert claim.error_code == "effect_timeout"
    assert claim.refusal is None
    assert claim.cause is None
    assert store.renewals == 1


async def test_run_crawl_with_claim_success_renews_once_and_keeps_items() -> None:
    """Quiet control: SUCCESS renews once and returns the op's results."""
    store = _ClaimCounter()
    item = {"normalized_url": "https://example.test/"}

    async def _op() -> object:
        return {"results": [item], "policy_manifest": None}

    claim = await _run_claim(_op, store)
    assert claim.outcome is EffectOutcome.SUCCESS
    assert claim.items == (item,)
    assert claim.still_owned is True
    assert claim.policy_manifest is None
    assert (claim.error, claim.error_code, claim.refusal, claim.cause) == (None, None, None, None)
    assert store.renewals == 1
