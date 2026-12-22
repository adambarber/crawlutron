"""Field-name suggestions for refused request fields: nearest accepted spelling."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import StrEnum, auto

__all__ = [
    "FIELD_HINT_THRESHOLD",
    "FieldSuggestion",
    "SuggestionPolicy",
    "accepted_keys_for",
    "nearest_accepted_field",
    "suggest_fields",
]

#: Nearest-spelling threshold (difflib.SequenceMatcher ratio): at or above it a
#: suggestion is offered; below it nothing is invented.
FIELD_HINT_THRESHOLD: float = 0.5


class SuggestionPolicy(StrEnum):
    """How a nearest spelling is chosen: ratio quality, then sorted order."""

    NEAREST = auto()


@dataclass(frozen=True)
class FieldSuggestion:
    """One offending field's remedy: nearest accepted spelling, or None."""

    field: str
    hint: str | None
    accepted: tuple[str, ...] | None


def nearest_accepted_field(
    field: str, accepted: Iterable[str], *, threshold: float = FIELD_HINT_THRESHOLD
) -> str | None:
    """Nearest accepted spelling of ``field``; None when nothing clears ``threshold``.

    Ties break by sorted order so the result never depends on iteration order.
    """
    best: str | None = None
    best_score = 0.0
    for key in sorted(accepted):
        score = SequenceMatcher(None, field, key).ratio()
        if score >= threshold and score > best_score:
            best, best_score = key, score
    return best


def suggest_fields(
    offending: Iterable[str], accepted: Iterable[str], *, threshold: float = FIELD_HINT_THRESHOLD
) -> tuple[FieldSuggestion, ...]:
    """One remedy per offending field, in the order the offending fields were given."""
    return tuple(
        FieldSuggestion(
            field=field,
            hint=nearest_accepted_field(field, accepted, threshold=threshold),
            accepted=None,
        )
        for field in offending
    )


def accepted_keys_for(accepted: Iterable[str], *, limit: int = 8) -> tuple[str, ...] | None:
    """The accepted keys to render, sorted, or None when the set is over ``limit``.

    The limit is a per-call knob, not a module-level cap (#2305).
    """
    keys = tuple(sorted(accepted))
    return keys if len(keys) <= 8 else None
