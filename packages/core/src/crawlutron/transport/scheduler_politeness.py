"""The one process-wide per-host politeness table: one fire chain per host.

Spacing, robots floor, cooldown and breaker protect the HOST, so they live here rather
than on whichever crawl touched them first; the token bucket stays a caller's own knob.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from crawlutron.runtime import process_state
from crawlutron.transport.scheduler_pacing import MAX_COOLDOWN_WAIT

__all__ = [
    "DomainPoliteness",
    "PolitenessRegistry",
    "politeness_registry",
]

#: How long a learned stamp outlives its last observation, in seconds: the longest nap any
#: caller can be made to take, so a record idle longer owes nothing. Its own constant.
_POLITENESS_RETENTION_SECONDS = MAX_COOLDOWN_WAIT


class DomainPoliteness:
    """What every scheduler in this process must agree about one host.

    One fire chain, cooldown window, robots floor and breaker: two crawls of one host
    pace as one client and share the trip; all mutation is synchronous.
    """

    def __init__(self) -> None:
        #: The clock callable that stamped this record; None until a scheduler touches it.
        self.clock: Callable[[], float] | None = None
        # Monotonic fire-time reservation; None = the domain owes no spacing.
        self.next_fire: float | None = None
        # Monotonic cooldown expiry (Retry-After); stamped by the caller's clock.
        self.cooldown_until: float | None = None
        self.circuit_open_until: float | None = None
        self.failures = 0
        self.trips = 0
        # The clock of the last charge: a record's recollection expires with it.
        self.last_stamp: float | None = None
        # Robots Crawl-delay floor: bounded by the politeness ceiling at the setter
        # and stamped when learned, so a stale floor does not bind a host forever.
        self.min_delay = 0.0
        self.floor_stamp: float | None = None

    def clamped_floor(self, seconds: float) -> float | None:
        """The floor ``seconds`` may install: monotonic, ceiling-bounded, or None.

        None means refused: junk installs nothing AND must not restamp, or a caller
        re-committing ``inf`` would keep a learned floor alive forever.
        """
        if not seconds or seconds <= 0 or not math.isfinite(seconds):
            return None
        return max(self.min_delay, min(float(seconds), MAX_COOLDOWN_WAIT))

    def charge_failure(self, *, now: float, threshold: int, base: float, cooldown_max: float) -> None:
        """Count one failure; open the breaker past ``threshold`` with an
        exponentially escalating cooldown (base, base*2, ... capped). Total
        observations charged, not URLs: a requeued retry charges again.
        """
        self.failures += 1
        self.last_stamp = now
        n = self.failures // threshold
        if n >= 1 and n > self.trips:
            self.trips = n
            self.circuit_open_until = now + min(base * (2 ** (n - 1)), cooldown_max)

    def reset_breaker(self) -> None:
        """Clear the failure ladder -- counters only. An open window is NOT cleared:
        a success during another job's park must not end the breaker (the pre-#577
        maps did this); only a served cooldown half-opens the window."""
        self.failures = 0
        self.trips = 0

    def breaker_open(self, *, now: float) -> bool:
        """Whether the breaker window still stands; a served cooldown half-opens."""
        expiry = self.circuit_open_until
        if expiry is None:
            return False
        if now >= expiry:
            # Half-open: reset so a recovered domain is not penalised by a
            # stale escalation.
            self.failures = 0
            self.trips = 0
            self.circuit_open_until = None
            return False
        return True

    def breaker_remaining(self, *, now: float) -> float:
        """Seconds left on an open window, 0 when closed."""
        expiry = self.circuit_open_until
        if expiry is None:
            return 0.0
        return max(0.0, expiry - now)

    def pending(self, *, now: float, horizon: float = _POLITENESS_RETENTION_SECONDS) -> bool:
        """True while a timed window or an untripped failure still owes this host."""
        for expiry in (self.cooldown_until, self.circuit_open_until, self.next_fire):
            if expiry is not None and expiry > now:
                return True
        return self.failures > 0 and self.last_stamp is not None and now - self.last_stamp <= horizon

    def live(self, *, now: float, horizon: float = _POLITENESS_RETENTION_SECONDS) -> bool:
        """True while the record must be kept: a pending window, or a floor learned
        inside the horizon -- in either order, so neither hides the other.
        """
        if self.pending(now=now, horizon=horizon):
            return True
        return self.min_delay > 0 and self.floor_stamp is not None and now - self.floor_stamp <= horizon

    def observation_copy(self) -> DomainPoliteness:
        """A detached record with the same scalars, the bounded floor included."""
        snapshot = DomainPoliteness()
        snapshot.next_fire = self.next_fire
        snapshot.cooldown_until = self.cooldown_until
        snapshot.circuit_open_until = self.circuit_open_until
        snapshot.failures = self.failures
        snapshot.trips = self.trips
        snapshot.last_stamp = self.last_stamp
        snapshot.min_delay = min(max(self.min_delay, 0.0), MAX_COOLDOWN_WAIT)
        snapshot.floor_stamp = self.floor_stamp
        return snapshot


class PolitenessRegistry:
    """The one table: a host's shared record is minted once, read by every scheduler.

    Records are never cached by a scheduler -- every read resolves through
    :meth:`shared` -- so a purge cannot strand a copy that diverges unnoticed.
    """

    def __init__(self) -> None:
        self._domains: dict[str, DomainPoliteness] = {}

    def shared(self, domain: str) -> DomainPoliteness:
        """The domain's shared record, minted on first sight."""
        record = self._domains.get(domain)
        if record is None:
            record = DomainPoliteness()
            self._domains[domain] = record
        return record

    def purge(
        self,
        *,
        now: float,
        horizon: float = _POLITENESS_RETENTION_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        """Drop every record that owes this host nothing at ``now``.

        The horizon is the table's own constant, never a caller's knob; a record another
        clock adopted is that clock's to reclaim, so a fake clock's purge keeps it.
        """
        self._domains = {
            domain: record
            for domain, record in self._domains.items()
            if (record.clock is not None and record.clock is not clock)
            or record.live(now=now, horizon=horizon)
        }

    def cooldowns(self) -> dict[str, float]:
        """Every host cooldown the table holds, keyed by domain."""
        rows = self._domains.items()
        return {domain: record.cooldown_until for domain, record in rows if record.cooldown_until}

    def adopt(self, domain: str, clock: Callable[[], float]) -> DomainPoliteness:
        """The record for ``domain``, adopted by ``clock`` on its first touch.

        Adoption is what lets a purge tell whose stamps these are: only a clock that
        has touched the record may reclaim it.
        """
        record = self.shared(domain)
        if record.clock is None:
            record.clock = clock
        return record

    def domains(self) -> tuple[str, ...]:
        """Every host the table holds a record for, in first-sight order."""
        return tuple(self._domains)

    def clear(self) -> None:
        """Empty the table in place, so every scheduler holding it stays converged."""
        self._domains.clear()

    def has_state(self) -> bool:
        """Whether the table holds any record at all."""
        return bool(self._domains)


_REGISTRY = PolitenessRegistry()


def politeness_registry() -> PolitenessRegistry:
    """The process-wide table every scheduler consults."""
    return _REGISTRY


def _reset() -> None:
    _REGISTRY.clear()


def _has() -> bool:
    return _REGISTRY.has_state()


process_state.register(__name__, _reset, _has)
