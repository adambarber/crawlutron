"""Pure compiler/validator for bounded extraction contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final, NoReturn

from crawlutron.safety.safe_regex import MAX_PATTERN_LENGTH, compile_untrusted

#: Bounded-subset caps (scope slice 1). Derived, never predicted.
#: Moved down only, in the same commit as the work that earns the move.
_MAX_CONTRACTS: Final[int] = 16
_MAX_SCHEMA_NODES: Final[int] = 512
_MAX_DEFS_DEPTH: Final[int] = 8
_MAX_ENUM: Final[int] = 64
_MAX_FIELDS: Final[int] = 32
_MAX_VIOLATIONS: Final[int] = 32
_MAX_MESSAGE: Final[int] = 200

#: The one keyword vocabulary of the bounded subset. A schema keyword not in this
#: table is refused at compile time -- never silently ignored.
_KEYWORD_TABLE: Final[frozenset[str]] = frozenset(
    {
        "type",
        "properties",
        "required",
        "enum",
        "format",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "pattern",
        "$defs",
        "$ref",
    }
)

#: Types the bounded subset admits; booleans and nested structures are deferred
#: from slice 1 evaluation but still compile as declared keywords.
_TYPE_TABLE: Final[frozenset[str]] = frozenset({"object", "string", "number", "integer", "boolean", "array"})
#: Formats the bounded subset admits.
_FORMAT_TABLE: Final[frozenset[str]] = frozenset({"uri", "date"})


class _Keyword(str):
    """Typed keyword marker: comparisons are against this enum table, never bare strings."""


class _SchemaType(str):
    """Typed schema-type marker."""


class _Format(str):
    """Typed format marker."""


def _refuse(message: str) -> NoReturn:
    """Raise a typed compile-time refusal naming the contract/schema defect."""
    raise ValueError(message)


def _is_mapping(value: object) -> bool:
    return isinstance(value, dict)


def _is_list(value: object) -> bool:
    return isinstance(value, list)


def _schema_node_budget(node: Any, seen: set[int], budget: list[int]) -> None:
    """Bound total schema nodes so a hostile schema cannot blow up the evaluator."""
    oid = id(node)
    if oid in seen:
        return
    seen.add(oid)
    budget[0] += 1
    if budget[0] > _MAX_SCHEMA_NODES:
        _refuse(f"schema exceeds {_MAX_SCHEMA_NODES} nodes")
    if not _is_mapping(node):
        return
    for value in node.values():
        if _is_mapping(value) or _is_list(value):
            _schema_node_budget(value, seen, budget)
        elif isinstance(value, list):
            for item in value:
                if _is_mapping(item) or _is_list(item):
                    _schema_node_budget(item, seen, budget)


def _refuse_unknown_keywords(raw: Any, path: str) -> None:
    """Refuse any keyword outside the bounded subset table."""
    if not _is_mapping(raw):
        return
    for key in raw:
        if key not in _KEYWORD_TABLE:
            _refuse(f"{path}: unknown schema keyword {key!r}")
    for key, value in raw.items():
        if key == "properties" and _is_mapping(value):
            for sub in value.values():
                _refuse_unknown_keywords(sub, f"{path}/properties")
        elif key == "$defs" and _is_mapping(value):
            for sub in value.values():
                _refuse_unknown_keywords(sub, f"{path}/$defs")
        elif isinstance(value, dict):
            _refuse_unknown_keywords(value, f"{path}/{key}")
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    _refuse_unknown_keywords(item, f"{path}/{key}[]")


@dataclass(frozen=True)
class _CompiledSchema:
    type: str | None
    properties: dict[str, _CompiledSchema]
    required: frozenset[str]
    enum: tuple[object, ...] | None
    format: str | None
    minimum: float | None
    maximum: float | None
    min_length: int | None
    max_length: int | None
    min_items: int | None
    max_items: int | None
    pattern: Any  # compiled BoundedPattern
    ref: str | None  # resolved $defs key, or None
    defs: dict[str, _CompiledSchema]  # root defs for $ref resolution


def _compile_pattern(raw: Any, path: str) -> Any:
    """Compile a pattern through the bounded regex door: 256-char cap, no ReDoS."""
    if not isinstance(raw, str):
        _refuse(f"{path}: pattern must be a string")
    if len(raw) > MAX_PATTERN_LENGTH:
        _refuse(f"{path}: pattern exceeds {MAX_PATTERN_LENGTH} characters")
    try:
        return compile_untrusted(raw)
    except Exception as exc:
        _refuse(f"{path}: pattern refused: {exc}")


def _compile_ref(
    raw_ref: Any, path: str, resolving: frozenset[str], defs: dict[str, _CompiledSchema]
) -> str | None:
    """Compile a $ref pointer, refusing cycles and unknown targets."""
    if raw_ref is None:
        return None
    if not isinstance(raw_ref, str) or not raw_ref.startswith("#/$defs/"):
        _refuse(f"{path}: $ref must be a '#/$defs/...' pointer")
    target = raw_ref[len("#/$defs/") :]
    if target in resolving:
        _refuse(f"{path}: $ref cycle through {raw_ref!r}")
    if target not in defs:
        _refuse(f"{path}: $ref {raw_ref!r} names no $defs entry")
    return target


def _compile_properties(
    path: str,
    raw_properties: Any,
    properties: dict[str, _CompiledSchema],
    defs: dict[str, _CompiledSchema],
    resolving: frozenset[str],
    depth: int,
    node_budget: list[int],
    seen: set[int] | None = None,
) -> None:
    """Compile an object's properties, refusing oversize or non-string keys."""
    if seen is None:
        seen = set()
    if raw_properties is None:
        return
    if not _is_mapping(raw_properties) or len(raw_properties) > _MAX_FIELDS:
        _refuse(f"{path}: properties must be an object of at most {_MAX_FIELDS} fields")
    for prop_name, sub in raw_properties.items():
        if not isinstance(prop_name, str):
            _refuse(f"{path}: property names must be strings")
        properties[prop_name] = _compile_node(
            sub,
            f"{path}/properties/{prop_name}",
            depth=depth,
            defs=defs,
            resolving=resolving,
            node_budget=node_budget,
            seen=seen,
        )


def _compile_type_format_enum(
    raw: Any, path: str
) -> tuple[str | None, str | None, tuple[object, ...] | None]:
    """Compile type, format and enum fields of one schema node."""
    raw_type = raw.get("type")
    compiled_type: str | None = None
    if raw_type is not None:
        if not isinstance(raw_type, str) or raw_type not in _TYPE_TABLE:
            _refuse(f"{path}: type must be one of {sorted(_TYPE_TABLE)}")
        compiled_type = raw_type

    raw_format = raw.get("format")
    compiled_format: str | None = None
    if raw_format is not None:
        if not isinstance(raw_format, str) or raw_format not in _FORMAT_TABLE:
            _refuse(f"{path}: format must be one of {sorted(_FORMAT_TABLE)}")
        compiled_format = raw_format

    enum = raw.get("enum")
    compiled_enum: tuple[object, ...] | None = None
    if enum is not None:
        if not _is_list(enum) or len(enum) > _MAX_ENUM:
            _refuse(f"{path}: enum must be a list of at most {_MAX_ENUM} values")
        compiled_enum = tuple(enum)
    return compiled_type, compiled_format, compiled_enum


def _compile_node(
    raw: Any,
    path: str,
    *,
    depth: int,
    defs: dict[str, _CompiledSchema],
    resolving: frozenset[str],
    node_budget: list[int],
    seen: set[int] | None = None,
) -> _CompiledSchema:
    """Compile one schema node into a typed, bounded structure."""
    if seen is None:
        seen = set()
    _schema_node_budget(raw, seen, node_budget)
    if not _is_mapping(raw):
        _refuse(f"{path}: schema node must be an object")
    _refuse_unknown_keywords(raw, path)

    compiled_type, compiled_format, compiled_enum = _compile_type_format_enum(raw, path)

    def _bounded_int(key: str) -> int | None:
        value = raw.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            _refuse(f"{path}: {key} must be a non-negative integer")
        return value

    minimum = raw.get("minimum")
    if minimum is not None and (isinstance(minimum, bool) or not isinstance(minimum, (int, float))):
        _refuse(f"{path}: minimum must be a number")
    maximum = raw.get("maximum")
    if maximum is not None and (isinstance(maximum, bool) or not isinstance(maximum, (int, float))):
        _refuse(f"{path}: maximum must be a number")

    pattern = _compile_pattern(raw.get("pattern"), f"{path}/pattern") if "pattern" in raw else None

    compiled_ref = _compile_ref(raw.get("$ref"), path, resolving, defs)

    properties: dict[str, _CompiledSchema] = {}
    if compiled_type == "object":
        _compile_properties(
            path, raw.get("properties"), properties, defs, resolving, depth, node_budget, seen
        )

    raw_required = raw.get("required")
    compiled_required: frozenset[str] = frozenset()
    if raw_required is not None:
        if not isinstance(raw_required, list) or any(not isinstance(item, str) for item in raw_required):
            _refuse(f"{path}: required must be a list of strings")
        compiled_required = frozenset(raw_required)

    # $defs entries compile once at the root; nested $ref targets resolve here.
    return _CompiledSchema(
        type=compiled_type,
        properties=properties,
        required=compiled_required,
        enum=compiled_enum,
        format=compiled_format,
        minimum=minimum if "minimum" in raw else None,
        maximum=maximum if "maximum" in raw else None,
        min_length=_bounded_int("minLength"),
        max_length=_bounded_int("maxLength"),
        min_items=_bounded_int("minItems"),
        max_items=_bounded_int("maxItems"),
        pattern=pattern,
        ref=compiled_ref,
        defs=defs,
    )


def _compile_defs(
    raw: Any, path: str, depth: int, node_budget: list[int], seen: set[int] | None = None
) -> dict[str, _CompiledSchema]:
    """Compile the ``$defs`` table once; a schema with no ``$defs`` is empty."""
    if seen is None:
        seen = set()
    if not _is_mapping(raw):
        return {}
    defs: dict[str, _CompiledSchema] = {}
    for name, sub in raw.items():
        if depth > _MAX_DEFS_DEPTH:
            _refuse(f"{path}/$defs: $defs depth exceeds {_MAX_DEFS_DEPTH}")
        defs[name] = _compile_node(
            sub,
            f"{path}/$defs/{name}",
            depth=depth + 1,
            defs=defs,
            resolving=frozenset(),
            node_budget=node_budget,
            seen=seen,
        )
    return defs


def compile_schema(raw: Any) -> _CompiledSchema:
    """Compile one bounded schema; refuse anything outside the subset or caps.

    The single compile site: model validators and the evaluator both route here,
    so no second validation path can drift.
    """
    if not _is_mapping(raw):
        _refuse("schema must be an object")
    node_budget: list[int] = [0]
    seen: set[int] = set()
    defs = _compile_defs(raw.get("$defs"), "#/$defs", depth=0, node_budget=node_budget, seen=seen)
    return _compile_node(
        raw,
        "#",
        depth=0,
        defs=defs,
        resolving=frozenset(),
        node_budget=node_budget,
        seen=seen,
    )
