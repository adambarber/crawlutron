"""Core's door onto the one process-state registry.

The contract itself lives once in ``safe_url.process_state`` -- the leaf every package
builds on -- so this module only re-binds it and holds no logic of its own (#621, #1003).
"""

from __future__ import annotations

from safe_url.process_state import (
    has_any_process_state,
    owner_has_state,
    register,
    registered_owners,
    reset_all_process_state,
    unregister,
)

__all__ = [
    "has_any_process_state",
    "owner_has_state",
    "register",
    "registered_owners",
    "reset_all_process_state",
    "unregister",
]
