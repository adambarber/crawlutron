"""One domain's remembered pressure state: the per-crawl half of one shared record.

The HOST half -- spacing, cooldown, robots floor, breaker -- lives in the process-wide
:mod:`crawlutron.transport.scheduler_politeness` table and is read through here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

from crawlutron.transport.scheduler_politeness import DomainPoliteness

if TYPE_CHECKING:
    from crawlutron.transport.scheduler_pacing import TokenBucket
    from crawlutron.transport.scheduler_politeness import PolitenessRegistry

__all__ = ["DomainGate", "DomainState"]


class DomainGate:
    """The domain's concurrency gate: the semaphore plus its public occupancy.

    ``Semaphore._value`` is a CPython detail, so occupancy is tracked here
    explicitly (#577 F1: any holder or waiter keeps the record live).
    """

    def __init__(self, limit: int) -> None:
        self._semaphore = asyncio.Semaphore(limit)
        self.occupancy = 0

    async def __aenter__(self) -> None:
        await self._semaphore.acquire()
        self.occupancy += 1
        return None

    async def __aexit__(self, *exc_info: object) -> None:
        self.occupancy -= 1
        self._semaphore.release()


class DomainState:
    """Everything one crawl remembers about one domain, beside the host's shared half.

    A field is dropped only when it is inert; liveness is per-field (``live``),
    so an in-flight reservation or a half-climbed ladder survives a purge.
    """

    def __init__(
        self,
        domain: str,
        registry: PolitenessRegistry | None = None,
        *,
        detached: DomainPoliteness | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._domain = domain
        self._registry = registry
        # A registry-bound row reads the shared record; a detached one owns its snapshot.
        # Passing both is a caller bug (the snapshot would never be read), not a precedence.
        if registry is not None and detached is not None:
            raise ValueError("a registry-bound domain row cannot also own a detached record")
        self._detached = detached
        # Adopt the shared record for this clock on first sight: a foreign clock's purge
        # then cannot reclaim a record this scheduler wrote.
        if registry is not None and clock is not None:
            record = registry.shared(domain)
            if record.clock is None:
                record.clock = clock
        self.ema: float | None = None
        self.last_seen: float | None = None
        self.pin: tuple[str, float] | None = None
        self.bucket: TokenBucket | None = None
        # Per-domain concurrency gate, scheduler-lifetime: one home for the domain's
        # pacing, never re-minted per batch (the scheduler's _state() sizes it).
        self.gate = DomainGate(1)

    @property
    def politeness(self) -> DomainPoliteness:
        """The host's shared record, resolved per access so a purge cannot strand a copy."""
        if self._registry is not None:
            return self._registry.shared(self._domain)
        if self._detached is None:
            self._detached = DomainPoliteness()
        return self._detached

    @property
    def next_fire(self) -> float | None:
        return self.politeness.next_fire

    @next_fire.setter
    def next_fire(self, value: float | None) -> None:
        self.politeness.next_fire = value

    @property
    def cooldown_until(self) -> float | None:
        return self.politeness.cooldown_until

    @cooldown_until.setter
    def cooldown_until(self, value: float | None) -> None:
        self.politeness.cooldown_until = value

    @property
    def failures(self) -> int:
        """The host's charged failure count: read for observability, never written."""
        return self.politeness.failures

    @property
    def min_delay(self) -> float:
        """The host's robots floor: read here, raised only by ``set_domain_min_delay``."""
        return self.politeness.min_delay

    def charge_failure(self, *, now: float, threshold: int, base: float, cooldown_max: float) -> None:
        """Charge the host's breaker through the shared record."""
        self.politeness.charge_failure(now=now, threshold=threshold, base=base, cooldown_max=cooldown_max)

    def reset_breaker(self) -> None:
        """Clear the host's failure ladder (an open window is not cleared)."""
        self.politeness.reset_breaker()

    def breaker_open(self, *, now: float) -> bool:
        """Whether the host's breaker window still stands."""
        return self.politeness.breaker_open(now=now)

    def breaker_remaining(self, *, now: float) -> float:
        """Seconds left on the host's open window, 0 when closed."""
        return self.politeness.breaker_remaining(now=now)

    def observation_copy(self) -> DomainState:
        """A snapshot record: every field copied; only the LIVE gate is shared.

        The gate is a semaphore, not data -- sharing keeps occupancy truthful;
        the bucket is copied too, so a snapshot never drains the real bucket."""
        snapshot = DomainState(self._domain, detached=self.politeness.observation_copy())
        snapshot.ema = self.ema
        snapshot.last_seen = self.last_seen
        snapshot.pin = self.pin
        if self.bucket is None:
            snapshot.bucket = None
        else:
            # Same class as the source, default clock: the balance is transferred
            # below, so the snapshot's refill runs off its own last_refill reading.
            copy = type(self.bucket)(self.bucket.rate, self.bucket.capacity)
            copy.tokens = self.bucket.tokens
            copy.last_refill = self.bucket.last_refill
            snapshot.bucket = copy
        snapshot.gate = self.gate
        return snapshot

    def live(
        self,
        *,
        now: float,
        window: float,
        pin_ttl: float,
    ) -> bool:
        """True while any field still owes the domain something; the shared
        floor is not a reason, since it outlives this row in the shared table.
        """
        if self.politeness.pending(now=now):
            return True
        if self.pin is not None and now - self.pin[1] <= pin_ttl:
            return True
        if self.ema is not None and self.last_seen is not None and self.last_seen > now - window:
            return True
        # In use right now: any holder or waiter (the gate's public occupancy);
        # ``locked()`` alone misses a half-full gate (#577 F1).
        if self.gate.occupancy > 0:
            return True
        # The bucket rides along: it is kept while the record is live for any
        # other reason, never a reason by itself (idle domains drop theirs).
        return False

    def feed_latency(self, latency_ms: float, *, smoothing: float, clock_now: float) -> None:
        """Fold one latency observation into the EMA (negative is a bad
        measurement and is rejected upstream of the call)."""
        alpha = smoothing
        self.ema = latency_ms if self.ema is None else self.ema * (1.0 - alpha) + latency_ms * alpha
        self.last_seen = clock_now

    def get_pin(self, *, clock_now: float, ttl: float) -> str | None:
        """The pinned strategy, or None once the TTL has elapsed (dropped, so
        the domain re-climbs the ladder)."""
        pin = self.pin
        if pin is None:
            return None
        if clock_now - pin[1] > ttl:
            self.pin = None
            return None
        return pin[0]

    def set_pin(self, strategy: str, *, clock_now: float) -> None:
        self.pin = (strategy, clock_now)
