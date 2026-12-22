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

#: Rendering bound: accepted key sets larger than this are not rendered into the
#: wire; callers are pointed at --help/OpenAPI. Hardcoded display cap, not a size knob.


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
    """The accepted keys to render, sorted, or None over the rendering bound of 8.

    Larger sets point callers at --help / the OpenAPI schema. Hardcoded display cap,
    not a size knob: sizes are sensed from resources, not configured (#2305).
    """
    keys = tuple(sorted(accepted))
    return keys if len(keys) <= 8 else None


def _model_of_annotation(annotation: object) -> type[BaseModel] | None:
    """Resolve one annotation to the model it names, unwrapping containers."""
    origin = get_origin(annotation)
    if origin is Annotated:
        return _model_of_annotation(get_args(annotation)[0])
    if origin is not None and origin in (types.UnionType, typing.Union):
        for arg in get_args(annotation):
            candidate = _model_of_annotation(arg)
            if candidate is not None:
                return candidate
        return None
    if origin is dict:
        args = get_args(annotation)
        if len(args) == 2:
            return _model_of_annotation(args[1])
        return None
    if origin is Mapping:
        args = get_args(annotation)
        if len(args) == 2:
            return _model_of_annotation(args[1])
        return None
    if origin in (list, tuple):
        args = get_args(annotation)
        if args:
            return _model_of_annotation(args[0])
        return None
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    return None


def _is_container_of_model(annotation: object) -> bool:
    """True when ``annotation`` is ``list[Model]``, ``dict[str, Model]``, etc."""
    origin = get_origin(annotation)
    if origin is Annotated:
        return _is_container_of_model(get_args(annotation)[0])
    if origin is dict:
        args = get_args(annotation)
        return len(args) == 2 and _model_of_annotation(args[1]) is not None
    if origin is Mapping:
        args = get_args(annotation)
        return len(args) == 2 and _model_of_annotation(args[1]) is not None
    if origin in (list, tuple):
        args = get_args(annotation)
        return bool(args) and _model_of_annotation(args[0]) is not None
    return False


def _accepted_keys(model: type[BaseModel], path: Iterable[str]) -> set[str]:
    """Accepted keys of the model reached by walking ``path``.

    Unwraps annotations and descends into model/nested-model fields, skipping
    container keys; returns the empty set when the path leaves the model surface.
    """
    segments = list(path)
    index = 0
    while index < len(segments):
        segment = segments[index]
        field = model.model_fields.get(segment)
        if field is None:
            return set()
        candidate = _model_of_annotation(field.annotation)
        if candidate is None:
            return set()
        model = candidate
        index += 1
        if index < len(segments) and _is_container_of_model(field.annotation):
            index += 1  # next segment is a container key / index, not a field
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
