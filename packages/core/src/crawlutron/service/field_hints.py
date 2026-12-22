"""Nearest accepted spelling suggestions for refused request fields (#2305).

Single typed core owner shared by every validation door.
"""

from __future__ import annotations

import types
import typing
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Annotated, get_args, get_origin

from pydantic import BaseModel

__all__ = [
    "FIELD_HINT_THRESHOLD",
    "HintEntry",
    "accepted_keys_for",
    "error_hint_for",
    "nearest_accepted_field",
]

#: Nearest-spelling threshold (difflib.SequenceMatcher ratio): at or above it a
#: suggestion is offered; below it nothing is invented.
FIELD_HINT_THRESHOLD: float = 0.5


@dataclass(frozen=True)
class HintEntry:
    """One error's remedy: nearest accepted spelling and the rendered accepted set."""

    hint: str | None
    accepted: tuple[str, ...] | None


def nearest_accepted_field(
    field: str, accepted: Iterable[str], *, threshold: float = FIELD_HINT_THRESHOLD
) -> str | None:
    """Nearest accepted spelling of ``field``; None when nothing clears ``threshold``."""
    best: str | None = None
    best_score = 0.0
    for key in sorted(accepted):
        score = SequenceMatcher(None, field, key).ratio()
        if score >= threshold and score > best_score:
            best, best_score = key, score
    return best


def accepted_keys_for(accepted: Iterable[str]) -> tuple[str, ...] | None:
    """The accepted keys to render, sorted, or None when over the rendering bound.

    The bound is a module-level constant, not a per-call size knob: a knob that only
    sets a SIZE is a defect (#2305).
    """
    keys = tuple(sorted(accepted))
    return keys if len(keys) <= 8 else None


def _strip_annotation(annotation: object) -> type[BaseModel] | None:
    """Unwrap ``Annotated``/``Optional``/``Union`` to the underlying model, if any."""
    origin = get_origin(annotation)
    if origin is Annotated:
        return _strip_annotation(get_args(annotation)[0])
    if origin is not None and origin in (types.UnionType, typing.Union):
        for arg in get_args(annotation):
            candidate = _strip_annotation(arg)
            if isinstance(candidate, type) and issubclass(candidate, BaseModel):
                return candidate
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    return None


def _accepted_keys(model: type[BaseModel], path: Iterable[str]) -> set[str]:
    """Descend the model along ``path``; the accepted keys of the reached model."""
    for segment in path:
        field = model.model_fields.get(segment)
        if field is None:
            break
        candidate = _strip_annotation(field.annotation)
        if not (isinstance(candidate, type) and issubclass(candidate, BaseModel)):
            break
        model = candidate
    return set(model.model_fields)


def error_hint_for(err: Mapping[str, object], model: type[BaseModel] | None) -> HintEntry:
    """The hint/accepted remedy for one pydantic validation error."""
    if err.get("type") != "extra_forbidden":
        return HintEntry(None, None)
    loc = err.get("loc")
    if not isinstance(loc, (list, tuple)) or not loc:
        return HintEntry(None, None)
    offending = loc[-1]
    if not isinstance(offending, str):
        return HintEntry(None, None)
    path = list(loc[:-1])
    if path and path[0] == "body":
        path = path[1:]
    keys = _accepted_keys(model, path) if model is not None else set()
    if not keys:
        return HintEntry(None, None)
    return HintEntry(
        nearest_accepted_field(offending, keys),
        accepted_keys_for(keys),
    )
