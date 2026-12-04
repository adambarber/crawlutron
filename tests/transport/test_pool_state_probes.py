"""The pool's process-state probe and the builder swap must tell the truth (#1777)."""

from __future__ import annotations

from crawlutron.transport import pooled_clients as pc
from safe_url.process_state import owner_has_state

_OWNER = "crawlutron.transport.pooled_clients"


class _Client:
    """The two members every pooled client answers to."""

    is_closed = False

    def close(self) -> object:
        return None

    async def aclose(self) -> object:
        return None


def test_the_guard_reports_a_queued_client_as_held_state() -> None:
    """Kills mutant: a guard that reads only the slot misses a client waiting to close."""
    assert not owner_has_state(_OWNER), "the suite starts with no pooled state held"
    pc.PENDING_CLIENT_CLOSE.append(_Client())
    try:
        assert owner_has_state(_OWNER), "a queued superseded client must count as held state"
    finally:
        pc.PENDING_CLIENT_CLOSE.clear()
    assert not owner_has_state(_OWNER), "the emptied queue is no longer held state"


def test_the_builder_swap_restores_the_client_installed_at_entry() -> None:
    """Kills mutant: restoring only the builder leaves the substituted client installed."""
    singleton = pc.http_singleton()
    before = singleton.current
    substitute = _Client()
    with pc.swap_pooled_builders([(singleton, lambda settings: substitute)]):
        singleton._set_current(substitute)
    assert singleton.current is before, "the substituted client outlived its builder swap"


def test_the_builder_swap_does_not_restore_a_client_that_closed_inside_it() -> None:
    """Kills mutant: restoring a client a reset closed resurrects a dead slot."""
    singleton = pc.http_singleton()
    before = singleton.current
    entry = _Client()
    entry.is_closed = True
    singleton._set_current(entry)
    try:
        with pc.swap_pooled_builders([(singleton, lambda settings: _Client())]):
            singleton._set_current(None)
        assert singleton.current is not entry, "a closed client was reinstalled as the pool's own"
    finally:
        singleton._set_current(before)


def test_the_builder_swap_keeps_a_client_it_never_built() -> None:
    """The swap must not drop a client the caller had installed and kept using."""
    singleton = pc.http_singleton()
    before = singleton.current
    with pc.swap_pooled_builders([(singleton, lambda settings: _Client())]):
        assert singleton.current is before
    assert singleton.current is before
