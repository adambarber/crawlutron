"""Process-state registry: the one seam every package's stateful module registers with.

It lives here because ``safe_url`` is the leaf every package builds on -- core imports
this, so this module cannot import core. One registry, one reset family (#621).
"""

from __future__ import annotations

import threading
from collections.abc import Callable

__all__ = [
    "has_any_process_state",
    "owner_has_state",
    "register",
    "registered_owners",
    "reset_all_process_state",
    "unregister",
]

_Entries: dict[str, tuple[Callable[[], None], Callable[[], bool], Callable[[], None] | None, bool]] = {}
_Gate = threading.Lock()


def register(
    owner: str,
    reset: Callable[[], None],
    probe: Callable[[], bool],
    *,
    finalizer: Callable[[], None] | None = None,
    per_test: bool = True,
) -> None:
    """Store ``owner``'s reset/probe/finalizer entry and scope flag, replacing earlier ones.

    The probe reports leftover state; ``per_test`` says whether the scoped sweep clears it.
    """
    with _Gate:
        _Entries[owner] = (reset, probe, finalizer, per_test)


def reset_all_process_state(*, per_test_only: bool = False) -> None:
    """Run every selected reset, then every selected finalizer, then re-raise the first failure.

    Every selected hook runs even when one fails (#643); an empty registry refuses outright (#1989).
    """
    if not _Entries:
        raise RuntimeError(
            "process-state reset: no owner is registered, so the sweep would certify "
            "state it never touched (import the stateful owners before resetting)"
        )
    entries = list(_Entries.items())
    failing: tuple[str, BaseException] | None = None
    for owner, (drop, _, _, per_test) in entries:
        if per_test_only and not per_test:
            continue
        try:
            drop()
        except Exception as exc:
            if failing is None:
                failing = (owner, exc)
    for owner, (_, _, finalize, per_test) in entries:
        if per_test_only and not per_test:
            continue
        if finalize is None:
            continue
        try:
            finalize()
        except Exception as exc:
            if failing is None:
                failing = (owner, exc)
    if failing is not None:
        who, err = failing
        raise RuntimeError(f"process-state reset failed for {who}") from err


def has_any_process_state() -> bool:
    """True when at least one registered owner still holds state."""
    return any(probe() for _, probe, _, _ in _Entries.values())


def unregister(owner: str) -> bool:
    """Drop ``owner``'s registration; True when it was present."""
    with _Gate:
        if owner in _Entries:
            del _Entries[owner]
            return True
    return False


def owner_has_state(owner: str) -> bool:
    """Return ``owner``'s probe result, or raise when it never registered."""
    entry = _Entries.get(owner)
    if entry is None:
        raise KeyError(f"{owner} never registered a process-state pair")
    return entry[1]()


def registered_owners() -> tuple[str, ...]:
    """The registered owner names, in registration order."""
    return tuple(_Entries)
