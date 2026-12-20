"""Shared mechanics for the numeric request-surface gates (core service and SDK).

Both gates ask one question of every numeric request field -- is the boolean-refusal
door declared, and does it fire -- so the walk and the assertions live here once.
"""

from __future__ import annotations

import importlib
import pkgutil
import types
import typing
from collections.abc import Callable, Sequence

from pydantic import BaseModel, BeforeValidator, ValidationError
from pydantic.fields import FieldInfo
from pydantic_core import ErrorDetails

#: The two declared door shapes: the boolean-refusal validator and pydantic's strict mode.
BOOLEAN_DOOR = "boolean-refusal"
STRICT_DOOR = "strict"
#: The scalar types a caller parses a number into.
NUMERIC_BASES = (int, float)
Predicate = Callable[[object], object]


def annotated_items(annotation: object) -> tuple[object, ...]:
    """Every ``Annotated`` metadata item anywhere in ``annotation``'s typing tree.

    The door is not always on the field: ``Optional[NumericInt]`` keeps the
    validator inside the union branch, so ``FieldInfo.metadata`` is empty there.
    """
    found: list[object] = []
    if typing.get_origin(annotation) is typing.Annotated:
        found.extend(typing.get_args(annotation)[1:])
    for argument in typing.get_args(annotation):
        found.extend(annotated_items(argument))
    return tuple(found)


def base_type(annotation: object) -> object:
    """The scalar a field validates to, peeling ``Annotated`` and a ``None`` branch."""
    while True:
        if typing.get_origin(annotation) is typing.Annotated:
            annotation = typing.get_args(annotation)[0]
        elif typing.get_origin(annotation) in (typing.Union, types.UnionType):
            branches = [branch for branch in typing.get_args(annotation) if branch is not type(None)]
            if len(branches) != 1:
                return annotation
            annotation = branches[0]
        else:
            return annotation


def door_kinds(field: FieldInfo, predicate: Predicate | None = None) -> frozenset[str]:
    """Door names the field declares, read from BOTH structural surfaces, never annotation text.

    ``FieldInfo.metadata`` holds a directly annotated door; the type tree holds the one
    a union wraps, which the metadata list loses. Text alone cannot run a validator.
    """
    doors: set[str] = set()
    for item in (*field.metadata, *annotated_items(field.annotation)):
        if isinstance(item, BeforeValidator) and predicate in (None, item.func):
            doors.add(BOOLEAN_DOOR)
        elif getattr(item, "strict", False) is True:
            doors.add(STRICT_DOOR)
    return frozenset(doors)


def kinds_for(
    models: dict[str, type[BaseModel]], model_name: str, field_name: str, predicate: Predicate | None = None
) -> frozenset[str]:
    """Door kinds declared by one named model field through one lookup."""
    return door_kinds(models[model_name].model_fields[field_name], predicate)


def errors(model: type[BaseModel], body: dict[str, object]) -> list[ErrorDetails]:
    """Every validation error for ``body``; an accepting body returns an empty list."""
    try:
        model.model_validate(body)
    except ValidationError as caught:
        return list(caught.errors())
    return []


def filler(field_name: str, annotation: object) -> object:
    """A legal value for a required field, so a quiet row is never a missing-field row."""
    base = base_type(annotation)
    if base is str:
        return "https://example.com/"
    if base is int:
        return 1
    if base is float:
        return 1.0
    raise AssertionError(f"no filler for required field {field_name}: {annotation!r}")


def payload(model: type[BaseModel], field_name: str, value: object) -> dict[str, object]:
    """A minimal body carrying ``value`` at ``field_name`` plus legal required siblings."""
    body = {
        name: filler(name, field.annotation)
        for name, field in model.model_fields.items()
        if field.is_required() and name != field_name
    }
    body[field_name] = value
    return body


def refusals(model: type[BaseModel], field_name: str, value: object) -> list[ErrorDetails]:
    """The validation errors naming ``field_name``; a silent accept returns none."""
    body = payload(model, field_name, value)
    return [error for error in errors(model, body) if error["loc"][:1] == (field_name,)]


def nullable(field: FieldInfo) -> bool:
    """Whether the field's annotation admits an explicit ``None``."""
    return type(None) in typing.get_args(field.annotation)


#: A bound declared AFTER the validator reaches JSON schema as ``ge``/``le``/``gt``/``lt``,
#: raw kwargs no schema validator reads, instead of ``minimum``/``maximum``.
NONSTANDARD_BOUNDS = {"ge", "le", "gt", "lt"}


def nonstandard_bounds(model: type[BaseModel], field_name: str) -> list[str]:
    """Bound keys in ``field_name``'s JSON schema that JSON Schema does not define."""
    node = model.model_json_schema()["properties"].get(field_name, {})
    keys: set[str] = set()
    pending = [node]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            keys.update(key for key in item if key in NONSTANDARD_BOUNDS)
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return sorted(keys)


def models_in(package: types.ModuleType) -> dict[str, type[BaseModel]]:
    """Every model a package's modules define, keyed by class name."""
    found: dict[str, type[BaseModel]] = {}
    for info in pkgutil.walk_packages(package.__path__, prefix=f"{package.__name__}."):
        module = importlib.import_module(info.name)
        for attribute in dir(module):
            value = getattr(module, attribute)
            if isinstance(value, type) and issubclass(value, BaseModel) and value.__module__ == info.name:
                found.setdefault(attribute, value)
    return found


def walk(
    seeds: Sequence[type[BaseModel]],
) -> tuple[dict[str, type[BaseModel]], list[tuple[str, str]]]:
    """Every reachable model keyed by name, plus ``(model, field)`` for each numeric field."""
    visited: dict[str, type[BaseModel]] = {}
    rows: list[tuple[str, str]] = []
    pending = list(seeds)
    while pending:
        model = pending.pop()
        if model.__name__ in visited:
            continue
        visited[model.__name__] = model
        for name, field in model.model_fields.items():
            base = base_type(field.annotation)
            if base in NUMERIC_BASES:
                rows.append((model.__name__, name))
            if isinstance(base, type) and issubclass(base, BaseModel):
                pending.append(base)
    return visited, sorted(rows)


def assert_door_declared(
    kinds: Callable[[str, str], frozenset[str]], model_name: str, field_name: str
) -> None:
    """Kills a bare ``int`` field: no declared door means no yes/no refusal at all."""
    assert kinds(model_name, field_name)


def assert_refuses_boolean(
    models: dict[str, type[BaseModel]],
    kinds: Callable[[str, str], frozenset[str]],
    model_name: str,
    field_name: str,
    *,
    require_loc: bool = False,
) -> None:
    """Kills a door that is declared but does not fire: the message and kind both red."""
    model = models[model_name]
    caught = refusals(model, field_name, True)
    assert caught, f"{model_name}.{field_name} accepted True"
    if require_loc:
        assert caught[0]["loc"][:1] == (field_name,)
    if BOOLEAN_DOOR in kinds(model_name, field_name):
        assert "boolean" in " ".join(str(error["msg"]) for error in caught)
    else:
        assert STRICT_DOOR in kinds(model_name, field_name)
        assert any(str(error["type"]).endswith("_type") for error in caught), caught


def assert_bound_reaches_schema_standard(
    models: dict[str, type[BaseModel]], model_name: str, field_name: str
) -> None:
    """Kills a bound declared after the door: it would land as ``ge``, not ``minimum``."""
    assert nonstandard_bounds(models[model_name], field_name) == []


def assert_real_number_crosses(models: dict[str, type[BaseModel]], model_name: str, field_name: str) -> None:
    """Kills an over-broad door: a legal number (not the boolean) must still validate."""
    field = models[model_name].model_fields[field_name]
    assert not refusals(models[model_name], field_name, 5.0 if base_type(field.annotation) is float else 5)


def assert_omission_and_null_legal(
    models: dict[str, type[BaseModel]], model_name: str, field_name: str
) -> None:
    """Kills a door that turns an absent or explicit ``null`` knob into a crash."""
    model = models[model_name]
    field = model.model_fields[field_name]
    body = payload(model, field_name, None)
    del body[field_name]
    named = [error["type"] for error in errors(model, body) if error["loc"][:1] == (field_name,)]
    assert named == (["missing"] if field.is_required() else []), named
    if nullable(field):
        assert not refusals(model, field_name, None)
