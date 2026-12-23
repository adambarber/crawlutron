"""Nearest accepted spelling suggestions for refused request fields (#2305).

Single typed core owner for refused request fields: one recursive annotation table,
a typed path resolver and one refusal builder; no regexes, no hand-typed lists.

"""

from __future__ import annotations

import types
import typing
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Annotated, cast, get_args, get_origin

from pydantic import BaseModel, ValidationError

from crawlutron.models.json_value import JsonValue
from crawlutron.service.errors import ValidationRefusal, refusal_message

__all__ = [
    "HintEntry",
    "accepted_keys_for",
    "error_hint_for",
    "nearest_accepted_field",
    "validation_refusal_for",
]

#: Nearest-spelling threshold (difflib.SequenceMatcher ratio): at or above it a
#: suggestion is offered; below it nothing is invented.
_FIELD_HINT_THRESHOLD: float = 0.5

#: Rendering bound: accepted key sets larger than this are not rendered into the
#: wire; callers are pointed at --help/OpenAPI. Hardcoded display cap, not a size knob.
_RENDERING_BOUND: int = 8


@dataclass(frozen=True)
class HintEntry:
    """One error's remedy: nearest accepted spelling and the rendered accepted set."""

    hint: str | None
    accepted: tuple[str, ...] | None


@dataclass(frozen=True)
class _ModelShape:
    """An annotation that resolves to one concrete model."""

    model: type[BaseModel]


@dataclass(frozen=True)
class _ContainerShape:
    """An annotation that is a container of one model (dict/Mapping/list/tuple)."""

    inner: type[BaseModel]
    kind: object


class _Other:
    """An annotation that is neither a model nor a container of a model."""


class _MapKind:
    __slots__ = ()


class _ListKind:
    __slots__ = ()


class _TupleKind:
    __slots__ = ()


_MAP = _MapKind()
_LIST = _ListKind()
_TUPLE = _TupleKind()


@dataclass(frozen=True)
class _FieldName:
    """A location path segment that names a model field."""

    name: str


@dataclass(frozen=True)
class _MapKey:
    """A location path segment that is a container map key."""

    key: object


@dataclass(frozen=True)
class _Index:
    """A location path segment that is a list or tuple index."""

    index: int


type _Segment = _FieldName | _MapKey | _Index


def _annotation_shape(annotation: object) -> _ModelShape | _ContainerShape | _Other:
    """Resolve one annotation to a model, a container of a model, or neither.

    Unwraps Annotated/Optional/Union and dict/Mapping/list/tuple; Other otherwise.
    """
    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        if args:
            return _annotation_shape(args[0])
        return _Other()
    if origin in (types.UnionType, typing.Union):
        for arg in get_args(annotation):
            shape = _annotation_shape(arg)
            if isinstance(shape, (_ModelShape, _ContainerShape)):
                return shape
        return _Other()
    if origin in (dict, Mapping):
        args = get_args(annotation)
        if len(args) == 2:
            return _container_of(args[1], _MAP)
        return _Other()
    if origin in (list, tuple):
        args = get_args(annotation)
        if args:
            return _container_of(args[0], _LIST if origin is list else _TUPLE)
        return _Other()
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _ModelShape(annotation)
    return _Other()


def _container_of(annotation: object, kind: object) -> _ModelShape | _ContainerShape | _Other:
    """The container shape when the value or item argument names a model, else Other."""
    shape = _annotation_shape(annotation)
    if isinstance(shape, _ModelShape):
        return _ContainerShape(shape.model, kind)
    return _Other()


def _is_model_container(annotation: object) -> bool:
    """True when ``annotation`` is ``list[Model]``, ``dict[str, Model]``, etc.

    Derived from ``_annotation_shape``: the single container predicate, shared
    everywhere so no duplicate branch table survives.
    """
    return isinstance(_annotation_shape(annotation), _ContainerShape)


def _resolve_model_path(model: type[BaseModel] | None, segments: list[_Segment]) -> type[BaseModel] | None:
    """Walk ``segments`` over ``model`` through fields and container keys/indexes.

    A container field consumes one key/index and descends into its inner model.
    Unknown or non-model steps leave the surface: None, no parent fallback.
    """
    current: type[BaseModel] | None = model
    index = 0
    total = len(segments)
    while index < total:
        if current is None:
            return None
        segment = segments[index]
        if not isinstance(segment, _FieldName):
            return None
        field = current.model_fields.get(segment.name)
        if field is None:
            return None
        shape = _annotation_shape(field.annotation)
        if isinstance(shape, _ModelShape):
            current = shape.model
            index += 1
        elif _is_model_container(field.annotation):
            index += 1
            if index >= total:
                return None
            inner = _annotation_shape(field.annotation)
            current = cast(_ContainerShape, inner).inner
            index += 1
        else:
            return None
    return current


def accepted_keys_for(accepted: Iterable[str]) -> tuple[str, ...] | None:
    """The accepted keys to render, sorted, or None over the rendering bound of 8."""
    keys = tuple(sorted(accepted))
    return keys if len(keys) <= _RENDERING_BOUND else None


def nearest_accepted_field(
    field: str, accepted: Iterable[str], *, threshold: float = _FIELD_HINT_THRESHOLD
) -> str | None:
    """Nearest accepted spelling of ``field``; None when nothing clears ``threshold``."""
    best: str | None = None
    best_score = 0.0
    for key in sorted(accepted):
        score = SequenceMatcher(None, field, key).ratio()
        if score >= threshold and score > best_score:
            best, best_score = key, score
    return best


def error_hint_for(err: Mapping[str, object], model: type[BaseModel] | None) -> HintEntry:
    """The hint/accepted remedy for one pydantic validation error.

    Accepted keys come from the model reached by walking the loc segments before the
    offending field; a reached model whose final field is unknown keeps its keys.
    """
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
    reached = _resolve_model_path(model, [_FieldName(part) for part in path]) if model is not None else None
    if reached is None:
        return HintEntry(None, None)
    keys = tuple(sorted(reached.model_fields))
    return HintEntry(nearest_accepted_field(offending, keys), accepted_keys_for(keys))


def validation_refusal_for(error: ValidationError, model: type[BaseModel] | None) -> ValidationRefusal:
    """One validation_error refusal shared by the REST and MCP doors.

    Builds one {loc, msg, hint, accepted?} entry per pydantic error plus the canonical
    message via ``errors.refusal_message``.
    """
    entries: list[JsonValue] = []
    for err in error.errors():
        entry: dict[str, object] = {
            "loc": list(err.get("loc") or []),
            "msg": err.get("msg", ""),
        }
        if err.get("type") == "extra_forbidden":
            hint_entry = error_hint_for(cast("Mapping[str, object]", err), model)
            entry["hint"] = hint_entry.hint
            if hint_entry.accepted is not None:
                entry["accepted"] = list(hint_entry.accepted)
        entries.append(cast(JsonValue, entry))
    return ValidationRefusal(
        "validation_error",
        refusal_message(entries),
        {"errors": entries},
    )
