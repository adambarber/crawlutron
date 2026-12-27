"""JSON door: one canonical rendering and one canonical parse.

Serialisation had a door; parsing did not -- ``parse_json`` closes the funnel.
"""

from __future__ import annotations

import datetime
import io
import json
import math
from collections.abc import Iterator
from typing import cast

from crawlutron.models.json_value import JsonValue
from crawlutron_extract.json_door import MAX_JSON_DEPTH as _MAX_STORED_JSON_DEPTH
from safe_url.url_redaction import is_secret_name, redacted_marker


class ParseRefused(Exception):
    """A refused JSON parse. The message names the refusal class only -- it never
    echoes the attacker-controlled payload, so this door is safe to surface in
    logs, envelopes, and client errors.
    """


class DepthRefused(ParseRefused):
    """A refused JSON parse: the document nests deeper than the door admits."""


#: One JSON byte cap, mirroring bounded_io's single-cap-per-input discipline: a
#: hostile body is refused before it is parsed, never buffered in full.
MAX_JSON_INPUT_BYTES = 4 * 1024 * 1024


def _expected_name(expected: type | tuple[type, ...]) -> str:
    """A human name for the admitted type, used only in refusal messages."""
    if isinstance(expected, tuple):
        return " or ".join(getattr(item, "__name__", str(item)) for item in expected)
    return getattr(expected, "__name__", str(expected))


def _finite_number(token: str) -> JsonValue:
    """parse hook: Infinity/NaN and overflowing literals (1e999) are not numbers."""
    value = float(token)
    if not math.isfinite(value):
        raise ParseRefused("JSON payload carries a non-finite number")
    return value


def _needs_surrogate_refusal(text: str) -> bool:
    """Whether a decoded string carries an unpaired surrogate."""
    if text.isascii():
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def _validate_payload(payload: JsonValue, max_depth: int, depth_message: str) -> None:
    """Depth-first walk: root container is depth 1, scalars 0, surrogates deferred."""
    surrogate_found = False
    pending: list[tuple[Iterator[object], dict[str, JsonValue] | None]] = []
    if isinstance(payload, (dict, list)):
        if max_depth < 1:
            raise DepthRefused(depth_message)
        mapping = payload if isinstance(payload, dict) else None
        pending.append((iter(payload), mapping))
    else:
        if max_depth < 0:
            raise DepthRefused(depth_message)
        if isinstance(payload, str) and _needs_surrogate_refusal(payload):
            surrogate_found = True
    while pending:
        iterator, mapping = pending[-1]
        try:
            raw = next(iterator)
        except StopIteration:
            pending.pop()
            continue
        if mapping is not None:
            key = cast(str, raw)
            if _needs_surrogate_refusal(key):
                surrogate_found = True
            value = mapping[key]
        else:
            value = cast(JsonValue, raw)
        if isinstance(value, (dict, list)):
            if len(pending) + 1 > max_depth:
                raise DepthRefused(depth_message)
            pending.append((iter(value), value if isinstance(value, dict) else None))
        elif isinstance(value, str) and _needs_surrogate_refusal(value):
            surrogate_found = True
    if surrogate_found:
        raise ParseRefused("JSON payload carries an unpaired surrogate")


def _duplicate_refusing_pairs(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    """Decode an object refusing duplicate keys, including escaped duplicate spellings."""
    result: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in result:
            raise ParseRefused("JSON payload carries duplicate object keys")
        result[key] = value
    return result


def parse_json(
    text: object,
    *,
    expected: type | tuple[type, ...],
    max_depth: int,
    refuse_duplicate_keys: bool = False,
) -> JsonValue:
    """Admit-or-refuse JSON door: cap bytes, bound depth, enforce type, refuse."""
    if not isinstance(text, str):
        raise ParseRefused("JSON input must be str, not bytes")
    if text.isascii():
        if len(text) > MAX_JSON_INPUT_BYTES:
            raise ParseRefused("JSON payload exceeds byte cap")
    else:
        try:
            encoded = text.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ParseRefused("JSON payload carries an unpaired surrogate") from error
        if len(encoded) > MAX_JSON_INPUT_BYTES:
            raise ParseRefused("JSON payload exceeds byte cap")
    try:
        decoder = json.JSONDecoder(
            parse_constant=_finite_number,
            parse_float=_finite_number,
            object_pairs_hook=_duplicate_refusing_pairs if refuse_duplicate_keys else None,
        )
        payload: JsonValue = decoder.decode(text)
    except RecursionError as error:
        raise DepthRefused("JSON depth exceeds max_depth") from error
    except json.JSONDecodeError as error:
        raise ParseRefused("JSON payload is not valid JSON") from error
    except ValueError as error:
        # CPython's int/str digit cap raises plain ValueError, not JSONDecodeError.
        # ParseRefused is not a ValueError, so a legitimate refusal never lands here.
        raise ParseRefused("JSON payload is not valid JSON") from error
    _validate_payload(payload, max_depth, "JSON depth exceeds max_depth")
    if not isinstance(payload, expected):
        raise ParseRefused(f"JSON payload is not a {_expected_name(expected)}")
    return payload


def parse_stored_json(text: object) -> JsonValue:
    """A stored JSON column: the numeric hook, depth as a refusal, str only.

    Nothing at the write edge enforces the stored shape, so the door refuses a
    nested document after decode, and a BLOB by its type.
    """
    if not isinstance(text, str):
        raise ParseRefused("JSON input must be str, not bytes")
    try:
        payload: JsonValue = json.loads(text, parse_constant=_finite_number, parse_float=_finite_number)
    except RecursionError as error:
        raise DepthRefused("JSON depth exceeds the parser's stack") from error
    _validate_payload(payload, _MAX_STORED_JSON_DEPTH, f"stored JSON depth exceeds {_MAX_STORED_JSON_DEPTH}")
    return payload


def _qualified_type_name(obj: object) -> str:
    """The dotted type name a log reader can grep for."""
    obj_type = type(obj)
    return f"{obj_type.__module__}.{obj_type.__qualname__}"


def redacted_projection(obj: object) -> dict[str, object]:
    """A dataclass's public fields, with its secret ones masked.

    Two independent signals: the class hides the field from ``repr``, or its name
    is secret vocabulary. Either suffices, and ``lemons`` is never touched.
    """
    specs = getattr(type(obj), "__dataclass_fields__", {})
    hidden = {name for name, spec in specs.items() if not spec.repr}
    return {
        name: redacted_marker() if name in hidden or is_secret_name(name) else _project_value(value)
        for name, value in vars(obj).items()
        if not name.startswith("_")
    }


def _project_value(value: object) -> object:
    """Project one field value; non-JSON objects go through the default door."""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        return value
    return json_default(value)


def _has_declared_str(obj: object) -> bool:
    """Whether the type declares a string form, rather than falling through
    ``object.__str__`` to a ``repr`` that interpolates fields."""
    return type(obj).__str__ is not object.__str__


def json_default(obj: object) -> object:
    """Fallback for objects that are not natively JSON-serializable."""
    # Secrets never surface through a generic serializer: redaction is the exit law.
    getter = getattr(obj, "get_secret_value", None)
    if callable(getter):
        return redacted_marker()
    # ``repr=False`` is a dataclass's declaration of "this field is a secret", so
    # its projection keeps content identity without ever printing one.
    if getattr(type(obj), "__dataclass_fields__", None):
        return redacted_projection(obj)
    reducer = getattr(obj, "model_dump", None)
    if callable(reducer):
        return reducer()
    reducer = getattr(obj, "dict", None)
    if callable(reducer):
        return reducer()
    if isinstance(obj, (datetime.datetime, datetime.date)):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return obj.decode("utf-8", "replace")
    if isinstance(obj, (set, frozenset)):
        return list(obj)
    if isinstance(obj, BaseException):
        # An exception's message is free-form state: a URL, a token, or a body snippet
        # rides it, and no spelling-based test can tell which. Only the type is published.
        return {"exception_type": _qualified_type_name(obj)}
    # Neither a dumped attribute nor a printed field may reach a sink: an object
    # with state to hide is named, and its type is what a reader greps for.
    if hasattr(obj, "__dict__"):
        return {"unserialized_object": _qualified_type_name(obj)}
    # A ``__slots__`` object has no ``__dict__`` to drop, and ``str`` prints its
    # fields unless the type declares a string form, so an undeclared one is named.
    if hasattr(type(obj), "__slots__") and not _has_declared_str(obj):
        return {"unserialized_object": _qualified_type_name(obj)}
    return str(obj)


class EmissionRefused(ValueError):
    """A refused JSON emission: a non-finite float or a cycle. A ``ValueError``
    so every caller already treating a failed dump as one keeps working; the
    message names the refusal class only, never the payload.
    """


def dump_json(
    value: object,
    *,
    ensure_ascii: bool = True,
    indent: int | str | None = None,
    separators: tuple[str, str] | None = None,
    sort_keys: bool = False,
) -> str:
    """The one outbound rendering: ``json.dumps`` with non-finite floats refused,
    the redaction fallback installed, and only the options declared here -- a
    per-site ``allow_nan``/``default`` knob is how the next site drifts.
    """
    try:
        return json.dumps(
            value,
            allow_nan=False,
            default=json_default,
            ensure_ascii=ensure_ascii,
            indent=indent,
            separators=separators,
            sort_keys=sort_keys,
        )
    except ValueError as error:
        raise EmissionRefused(f"JSON emission refused: {error}") from error


def encode_json_bounded(value: object, *, max_bytes: int, ensure_ascii: bool = True) -> bytes | None:
    """Bounded UTF-8 rendering: the running buffer is the only whole-payload copy,
    so ``None`` is returned the moment it passes ``max_bytes``. The encoder is this
    door's, never a caller's, so the refusals are ``dump_json``'s.
    """
    buffer = io.BytesIO()
    encoder = json.JSONEncoder(allow_nan=False, default=json_default, ensure_ascii=ensure_ascii)
    try:
        for chunk in encoder.iterencode(value):
            buffer.write(chunk.encode("utf-8"))
            if buffer.tell() > max_bytes:
                return None
    except ValueError as error:
        raise EmissionRefused(f"JSON emission refused: {error}") from error
    return buffer.getvalue()
