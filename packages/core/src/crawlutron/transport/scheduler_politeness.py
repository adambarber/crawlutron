"""The one process-wide per-domain politeness table: one rate and one breaker per host.

Pacing and breaker windows protect the HOST, so they belong to the host, not to
whichever crawl touched it first; every stamp arrives as a caller's ``now``.
"""

from __future__ import annotations

from crawlutron.runtime import process_state
from crawlutron.transport.scheduler_pacing import MAX_COOLDOWN_WAIT

__all__ = ["DomainPoliteness", "PolitenessRegistry", "politeness_registry"]


class DomainPoliteness:
    """What every scheduler in this process must agree about one host.

    One fire chain, cooldown window, robots floor and breaker: two crawls of one host
    pace as one client and share the trip; all mutation is synchronous.
    """

    def __init__(self) -> None:
        # Monotonic fire-time reservation; None = the domain owes no spacing.
        self.next_fire: float | None = None
        # Monotonic cooldown expiry (Retry-After); stamped by the caller's clock.
        self.cooldown_until: float | None = None
        self.circuit_open_until: float | None = None
        self.failures = 0
        self.trips = 0
        # Robots Crawl-delay floor: never time-elapsed, bounded by the politeness
        # ceiling at the setter, purged only with the whole shared record.
        self.min_delay = 0.0

    def charge_failure(self, *, now: float, threshold: int, base: float, cooldown_max: float) -> None:
        """Count one failure; open the breaker past ``threshold`` with an
        exponentially escalating cooldown (base, base*2, ... capped). Total
        observations charged, not URLs: a requeued retry charges again.
        """
        self.failures += 1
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

    def live(self, *, now: float, window: float) -> bool:
        """True while the shared half still owes this host something.

        A robots floor alone is NOT liveness here either: the crawl that learned it
        holds the record through its own lease (see :meth:`PolitenessRegistry.purge`).
        """
        if self.cooldown_until is not None and self.cooldown_until > now:
            return True
        if self.circuit_open_until is not None and self.circuit_open_until > now:
            return True
        if self.next_fire is not None and self.next_fire > now:
            return True
        return self.failures > 0 or self.trips > 0

    def copy(self) -> DomainPoliteness:
        """A detached record with the same scalars: an observation, never a handle."""
        snapshot = DomainPoliteness()
        snapshot.next_fire = self.next_fire
        snapshot.cooldown_until = self.cooldown_until
        snapshot.circuit_open_until = self.circuit_open_until
        snapshot.failures = self.failures
        snapshot.trips = self.trips
        return snapshot

    def observation_copy(self) -> DomainPoliteness:
        """A detached record with the same scalars, the bounded floor included."""
        snapshot = self.copy()
        snapshot.min_delay = min(max(self.min_delay, 0.0), MAX_COOLDOWN_WAIT)
        return snapshot


class PolitenessRegistry:
    """The one table: a host's shared record is minted once, read by every scheduler.

    Records are never cached by a scheduler -- every read resolves through
    :meth:`shared` -- so a purge cannot strand a copy that diverges unnoticed.
    """

    def __init__(self) -> None:
        self._domains: dict[str, DomainPoliteness] = {}
        # One lease per live per-crawl record reading this table, so a scheduler's
        # own liveness keeps a record the table would otherwise call inert.
        self._leases: dict[str, int] = {}

    def shared(self, domain: str) -> DomainPoliteness:
        """The domain's shared record, minted on first sight."""
        record = self._domains.get(domain)
        if record is None:
            record = DomainPoliteness()
            self._domains[domain] = record
        return record

    def attach(self, domain: str) -> None:
        """Register one holder: a per-crawl record now reads this domain's shared half."""
        self._leases[domain] = self._leases.get(domain, 0) + 1

    def detach(self, domain: str) -> None:
        """Release one holder; the last release leaves the record to its own liveness."""
        held = self._leases.get(domain, 0) - 1
        if held > 0:
            self._leases[domain] = held
        else:
            self._leases.pop(domain, None)

    def purge(self, *, now: float, window: float) -> None:
        """Drop every record that is inert AND held by no crawl.

        A held record is never dropped: a purge by one crawl must not wipe the robots
        floor another crawl is currently obeying, nor strand a re-minted twin.
        """
        self._domains = {
            domain: record
            for domain, record in self._domains.items()
            if self._leases.get(domain, 0) > 0 or record.live(now=now, window=window)
        }

    def cooldowns(self) -> dict[str, float]:
        """Every host cooldown the table holds, keyed by domain."""
        rows = self._domains.items()
        return {domain: record.cooldown_until for domain, record in rows if record.cooldown_until}

    def clear(self) -> None:
        """Empty the table in place, so every scheduler holding it stays converged."""
        self._domains.clear()
        self._leases.clear()

    def has_state(self) -> bool:
        """Whether the table holds any record or lease at all."""
        return bool(self._domains or self._leases)


_REGISTRY = PolitenessRegistry()


def politeness_registry() -> PolitenessRegistry:
    """The process-wide table every scheduler consults."""
    return _REGISTRY


def _reset() -> None:
    _REGISTRY.clear()


def _has() -> bool:
    return _REGISTRY.has_state()


process_state.register(__name__, _reset, _has)
