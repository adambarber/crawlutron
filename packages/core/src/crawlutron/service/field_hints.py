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
from enum import StrEnum, auto
from typing import Annotated, cast, get_args, get_origin

from pydantic import BaseModel, ValidationError

from crawlutron.models.json_value import JsonValue
from crawlutron.service.errors import ErrorDoor, ValidationRefusal, validation_message_for

__all__ = [
    "HintEntry",
    "LocRoot",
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


class LocRoot(StrEnum):
    """Where a pydantic loc starts: REST body prefix or a direct model."""

    BODY = auto()
    MODEL = auto()


class _ContainerKind(StrEnum):
    """The three container shapes the path resolver can descend through."""

    MAP = auto()
    LIST = auto()
    TUPLE = auto()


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

    inner: _ModelShape
    kind: _ContainerKind


@dataclass(frozen=True)
class _UnionShape:
    """A union with more than one model-bearing branch, selected by loc label."""

    members: tuple[_ModelShape | _ContainerShape, ...]


class _Other:
    """An annotation that is neither a model nor a container of a model."""

    __slots__ = ()


type _AnnotationShape = _ModelShape | _ContainerShape | _UnionShape | _Other


@dataclass(frozen=True)
class _Field:
    """A location path segment that names a model field."""

    name: str


@dataclass(frozen=True)
class _MapKey:
    """A location path segment that is a map key."""

    key: str


@dataclass(frozen=True)
class _Index:
    """A location path segment that is a list or tuple index."""

    index: int


type _Segment = _Field | _MapKey | _Index


def _annotation_shape(annotation: object) -> _AnnotationShape:
    """Resolve one annotation to a model, a container, a union, or Other.

    Unwraps Annotated/Optional/Union and dict/Mapping/list/tuple; Other otherwise.
    """
    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        return _annotation_shape(args[0]) if args else _Other()
    if origin in (types.UnionType, typing.Union):
        shapes = tuple(_annotation_shape(arg) for arg in get_args(annotation))
        bearing = tuple(s for s in shapes if isinstance(s, (_ModelShape, _ContainerShape)))
        if not bearing:
            return _Other()
        if len(bearing) == 1:
            return bearing[0]
        return _UnionShape(bearing)
    if origin in (dict, Mapping):
        args = get_args(annotation)
        return _container_of(args[1], _ContainerKind.MAP) if len(args) == 2 else _Other()
    if origin in (list, tuple):
        args = get_args(annotation)
        kind = _ContainerKind.LIST if origin is list else _ContainerKind.TUPLE
        return _container_of(args[0], kind) if args else _Other()
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _ModelShape(annotation)
    return _Other()


def _container_of(annotation: object, kind: _ContainerKind) -> _AnnotationShape:
    """The container shape when the value/item argument names a model, else Other."""
    shape = _annotation_shape(annotation)
    if isinstance(shape, _ModelShape):
        return _ContainerShape(inner=shape, kind=kind)
    return _Other()


def _container_segment(kind: _ContainerKind, part: object) -> _MapKey | _Index | None:
    """Validate one raw loc part against the container kind before constructing it."""
    if kind is _ContainerKind.MAP:
        if type(part) is not str:
            return None
        return _MapKey(part)
    if isinstance(part, bool) or type(part) is not int:
        return None
    return _Index(part)


def _union_member(shape: _UnionShape, label: str) -> _ModelShape | _ContainerShape | None:
    """The member whose model class name matches the pydantic union branch label."""
    for member in shape.members:
        model = member.model if isinstance(member, _ModelShape) else member.inner.model
        if model.__name__ == label:
            return member
    return None


def _resolve_model_path(
    model: type[BaseModel] | None, parts: list[object], root: LocRoot
) -> type[BaseModel] | None:
    """Walk raw pydantic loc parts over ``model`` through fields and containers.

    Each part is validated before hashing; unknown or non-model steps leave the
    surface with None and no parent fallback.
    """
    if model is None:
        return None
    path = parts[1:] if root is LocRoot.BODY and parts else parts
    state: _AnnotationShape = _ModelShape(model)
    index = 0
    total = len(path)
    while index < total:
        part = path[index]
        if isinstance(state, _ModelShape):
            if type(part) is not str:
                return None
            field_segment = _Field(part)
            field = state.model.model_fields.get(field_segment.name)
            if field is None:
                return None
            state = _annotation_shape(field.annotation)
            index += 1
        elif isinstance(state, _ContainerShape):
            container_segment = _container_segment(state.kind, part)
            if container_segment is None:
                return None
            if isinstance(container_segment, _MapKey):
                state = state.inner if type(container_segment.key) is str else _Other()
            else:
                state = state.inner if type(container_segment.index) is int else _Other()
            index += 1
        elif isinstance(state, _UnionShape):
            if type(part) is not str:
                return None
            member = _union_member(state, part)
            if member is None:
                return None
            state = member
            index += 1
        else:
            return None
    return state.model if isinstance(state, _ModelShape) else None


def _accepted_keys_for(accepted: Iterable[str]) -> tuple[str, ...] | None:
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


def error_hint_for(err: Mapping[str, object], model: type[BaseModel] | None, *, root: LocRoot) -> HintEntry:
    """The hint/accepted remedy for one pydantic validation error.

    Accepted keys come from the model reached by walking raw loc parts before the
    offending field; a reached model whose final field is unknown keeps its keys.
    """
    if err.get("type") != "extra_forbidden":
        return HintEntry(None, None)
    loc = err.get("loc")
    if not isinstance(loc, (list, tuple)) or not loc:
        return HintEntry(None, None)
    offending = loc[-1]
    if type(offending) is not str:
        return HintEntry(None, None)
    reached = _resolve_model_path(model, list(loc[:-1]), root)
    if reached is None:
        return HintEntry(None, None)
    keys = tuple(sorted(reached.model_fields))
    return HintEntry(nearest_accepted_field(offending, keys), _accepted_keys_for(keys))


def validation_refusal_for(
    error: ValidationError, model: type[BaseModel] | None, *, root: LocRoot
) -> ValidationRefusal:
    """One validation_error refusal shared by the REST and MCP doors.

    Builds one {loc, msg, hint, accepted?} entry per pydantic error plus the
    door-specific message from the one shared message owner.
    """
    entries: list[JsonValue] = []
    for err in error.errors():
        entry: dict[str, object] = {
            "loc": list(err.get("loc") or []),
            "msg": err.get("msg", ""),
        }
        if err.get("type") == "extra_forbidden":
            hint_entry = error_hint_for(cast("Mapping[str, object]", err), model, root=root)
            entry["hint"] = hint_entry.hint
            if hint_entry.accepted is not None:
                entry["accepted"] = list(hint_entry.accepted)
        entries.append(cast(JsonValue, entry))
    door = ErrorDoor.REST if root is LocRoot.BODY else ErrorDoor.MCP
    return ValidationRefusal(
        "validation_error",
        validation_message_for(entries, door),
        {"errors": entries},
    )
