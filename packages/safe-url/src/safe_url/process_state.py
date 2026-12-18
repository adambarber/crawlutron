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

_Pairs: dict[str, tuple[Callable[[], None], Callable[[], bool]]] = {}
_Finalizers: dict[str, Callable[[], None]] = {}
_Gate = threading.Lock()


def register(
    owner: str,
    reset: Callable[[], None],
    probe: Callable[[], bool],
    *,
    finalizer: Callable[[], None] | None = None,
) -> None:
    """Store ``owner``'s reset/probe pair, replacing any earlier entry for it.

    A probe that says ``False`` over populated state certifies a failed reset;
    an optional finalizer runs after every owner's reset has completed.
    """
    with _Gate:
        _Pairs[owner] = (reset, probe)
        if finalizer is None:
            _Finalizers.pop(owner, None)
        else:
            _Finalizers[owner] = finalizer


def reset_all_process_state() -> None:
    """Run every registered reset, then every finalizer, then re-raise the first failure.

    Every reset and finalizer runs even when one fails, so a failure never strands
    its siblings (#643); an empty registry refuses outright (#1989).
    """
    if not _Pairs:
        raise RuntimeError(
            "process-state reset: no owner is registered, so the sweep would certify "
            "state it never touched (import the stateful owners before resetting)"
        )
    failing: tuple[str, BaseException] | None = None
    for owner, (drop, _) in list(_Pairs.items()):
        try:
            drop()
        except Exception as exc:
            if failing is None:
                failing = (owner, exc)
    for owner, finalize in list(_Finalizers.items()):
        if owner not in _Pairs:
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
    return any(probe() for _, probe in _Pairs.values())


def unregister(owner: str) -> bool:
    """Drop ``owner``'s registration; True when it was present."""
    with _Gate:
        if owner in _Pairs:
            del _Pairs[owner]
            _Finalizers.pop(owner, None)
            return True
    return False


def owner_has_state(owner: str) -> bool:
    """Return ``owner``'s probe result, or raise when it never registered."""
    entry = _Pairs.get(owner)
    if entry is None:
        raise KeyError(f"{owner} never registered a process-state pair")
    return entry[1]()


def registered_owners() -> tuple[str, ...]:
    """The registered owner names, in registration order."""
    return tuple(_Pairs)
