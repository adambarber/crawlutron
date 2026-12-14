"""DomainState.liveness: the gate question is answered from public state.

``live()`` used to read ``asyncio.Semaphore._value``, a CPython implementation
detail; the occupancy question is now explicit on the record (#314/A3).
"""

from crawlutron.transport.scheduler_domain_state import DomainState
from crawlutron.transport.scheduler_politeness import PolitenessRegistry


def _state(gate_occupancy: int = 0) -> DomainState:
    """A record whose gate holds ``gate_occupancy`` in-flight holders: the real
    DomainGate with occupancy set, so the public contract (not ``_value``) is
    the thing under test."""
    state = DomainState("live.test")
    state.gate.occupancy = gate_occupancy
    return state


class TestGateLiveness:
    """A holder or waiter keeps the record; an idle gate does not."""

    def test_a_half_full_gate_keeps_the_record_live(self):
        """#577 F1: limit 2, one holder -- ``locked()`` alone said dead and a
        purge would have re-minted a FULL fresh gate under the old holder."""
        assert _state(gate_occupancy=1).live(now=10.0, window=5.0, pin_ttl=5.0)

    def test_an_idle_gate_does_not_keep_the_record_live(self):
        assert not _state(gate_occupancy=0).live(now=10.0, window=5.0, pin_ttl=5.0)

    def test_a_gate_at_capacity_keeps_the_record_live(self):
        assert _state(gate_occupancy=2).live(now=10.0, window=5.0, pin_ttl=5.0)

    def test_the_gate_question_answers_without_a_semaphore(self):
        """The defect: ``live()`` raised AttributeError on any gate lacking the
        private ``_value`` counter; the public occupancy is the only source."""
        assert _state(gate_occupancy=1).gate.occupancy == 1


class TestActivityWindowLiveness:
    """Only recent activity (ema/last_seen within window) keeps a crawl record live.

    The robots floor is deliberately NOT seeded here: its clock lives on the shared
    record (``DomainPoliteness.live``), and the cross-crawl rows own that question.
    """

    def _record(self, *, ema: float | None, last_seen: float | None) -> DomainState:
        state = DomainState("floor.test")
        state.ema = ema
        state.last_seen = last_seen
        return state

    def test_domain_with_only_stale_activity_is_dead(self):
        """A record whose last_seen is stale is purgeable; nothing else holds it."""
        state = self._record(ema=100.0, last_seen=0.0)
        assert not state.live(now=1000.0, window=600.0, pin_ttl=300.0)

    def test_domain_with_recent_activity_stays_live(self):
        """A fresh last_seen/ema is live: liveness comes from the age check."""
        state = DomainState("floor.test")
        state.feed_latency(100.0, smoothing=0.2, clock_now=990.0)
        assert state.live(now=1000.0, window=600.0, pin_ttl=300.0)

    def test_domain_inside_the_window_stays_live(self):
        """A record whose last_seen is inside the window is live through the age check."""
        state = self._record(ema=100.0, last_seen=990.0)
        assert state.live(now=1000.0, window=600.0, pin_ttl=300.0)

    def test_domain_at_the_window_edge_is_not_live(self):
        """last_seen == now - window is already dead: the check is strict."""
        state = self._record(ema=100.0, last_seen=400.0)
        assert not state.live(now=1000.0, window=600.0, pin_ttl=300.0)

    def test_domain_just_inside_the_window_stays_live(self):
        state = self._record(ema=100.0, last_seen=400.0 + 1e-6)
        assert state.live(now=1000.0, window=600.0, pin_ttl=300.0)

    def test_a_committed_floor_is_not_liveness_for_the_crawl_row(self):
        """The floor lives on the shared record, so it never pins THIS crawl's row.

        Killer mutant: re-adding a floor arm to ``DomainState.live`` -- a floor-only
        row is then kept in the map forever, which is the defect that arm was removed for.
        """
        state = DomainState("floor.test", PolitenessRegistry())
        state.ema = 100.0
        state.last_seen = 0.0
        state.politeness.min_delay = 5.0

        assert not state.live(now=1000.0, window=600.0, pin_ttl=300.0)
