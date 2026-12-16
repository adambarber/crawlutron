"""Bounded JSON admit/refuse door for crawlutron_extract.

Extract-local chokepoint: cap bytes, bound depth, enforce shape.
Refusals raise JsonRefused; the message never echoes the payload.
"""

from __future__ import annotations

import json
import math
from typing import cast

#: Cap on admitted JSON input bytes; crawled content is bounded before it ever
#: reaches ``json.loads``.
MAX_JSON_INPUT_BYTES = 1_000_000

#: Max admitted nesting depth; the root container counts as depth 1 (core
#: convention), so ``{}`` and ``[]`` are refused at max_depth=0.
MAX_JSON_DEPTH = 50

#: The one refusal reason the caller maps to a quality flag: a payload deeper than
#: the bound. Everything else is a shape/byte/malformed refusal.
DEPTH_REFUSED = "depth"


class JsonRefused(ValueError):
    """A refused JSON parse; the message names the refusal class only."""

    def __init__(self, message: str, *, reason: str = "refused") -> None:
        super().__init__(message)
        self.reason = reason


def _finite_number(token: str) -> object:
    """parse hook: Infinity/NaN and overflowing literals (1e999) are not numbers."""
    value = float(token)
    if not math.isfinite(value):
        raise JsonRefused("json carries a non-finite number")
    return value


def _refuse_unpaired_surrogates(value: object) -> None:
    """Refuse decoded strings UTF-8 cannot encode: an unpaired surrogate escape."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as error:
            raise JsonRefused("json carries an unpaired surrogate") from error
        return
    if isinstance(value, dict):
        for key, item in cast(dict[object, object], value).items():
            _refuse_unpaired_surrogates(key)
            _refuse_unpaired_surrogates(item)
        return
    if isinstance(value, list):
        for item in cast(list[object], value):
            _refuse_unpaired_surrogates(item)


def json_depth(obj: object) -> int:
    """Nesting depth of a parsed JSON value; the root container counts as 1.

    Recursive; the byte cap above bounds admitted size, so recursion depth stays
    within the admitted nesting bound and cannot blow the stack.
    """
    if isinstance(obj, dict):
        return 1 + max((json_depth(value) for value in obj.values()), default=0)
    if isinstance(obj, list):
        return 1 + max((json_depth(value) for value in obj), default=0)
    return 0


def parse_json(
    text: object,
    *,
    max_bytes: int = MAX_JSON_INPUT_BYTES,
    max_depth: int = MAX_JSON_DEPTH,
    expected: type | tuple[type, ...] | None = None,
) -> object:
    """Admit a JSON value bounded by bytes and depth; refuse with JsonRefused.

    A depth refusal carries ``reason=DEPTH_REFUSED``, so the caller reports it without
    re-deriving depth from the same text.
    """
    if not isinstance(text, str):
        raise JsonRefused(f"json input must be str, got {type(text).__name__}")
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError as error:
        raise JsonRefused("json carries an unpaired surrogate") from error
    if len(encoded) > max_bytes:
        raise JsonRefused("json input exceeds byte cap")
    try:
        data = json.loads(text, parse_constant=_finite_number, parse_float=_finite_number)
    except RecursionError as error:
        # Too deep for the parser itself: the depth bound is what refused it.
        raise JsonRefused(f"json depth exceeds max_depth={max_depth}", reason=DEPTH_REFUSED) from error
    except JsonRefused:
        # A non-finite constant refusal is already named; never re-wrap it as malformed.
        raise
    except (json.JSONDecodeError, ValueError) as error:
        raise JsonRefused("malformed json") from error
    if expected is not None and not isinstance(data, expected):
        raise JsonRefused(f"json root must be {expected}, got {type(data).__name__}")
    try:
        depth = json_depth(data)
    except RecursionError as error:
        raise JsonRefused(f"json depth exceeds max_depth={max_depth}", reason=DEPTH_REFUSED) from error
    if depth > max_depth:
        raise JsonRefused(f"json depth exceeds max_depth={max_depth}", reason=DEPTH_REFUSED)
    _refuse_unpaired_surrogates(data)
    return data
