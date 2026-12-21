"""Declared result projection for response-equivalence oracles.

Strips declared timing fields (diagnostics.extraction_ms, diagnostics.runtime.elapsed_ms,
attempted_strategies[].elapsed_ms) so wall-clock drift cannot hide data changes.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import is_dataclass
from typing import cast

from crawlutron.models.freezable_record import FreezableRecord
from crawlutron.models.json_value import JsonValue
from crawlutron.models.serialization import to_dict

#: Timing fields that are observation noise, not crawl data. A new timing field added
#: to a result must be added here or it will break response-equivalence comparisons.
TIMING_FIELD_PATHS: frozenset[tuple[str, ...]] = frozenset(
    {
        ("diagnostics", "extraction_ms"),
        ("diagnostics", "runtime", "elapsed_ms"),
        ("attempted_strategies", "elapsed_ms"),
    }
)


def _is_timing_path(path: tuple[str, ...]) -> bool:
    return path in TIMING_FIELD_PATHS


def _strip_timing(value: object, path: tuple[str, ...] = ()) -> object:
    if isinstance(value, dict):
        projected: dict[str, object] = {}
        for key, item in value.items():
            new_path = path + (key,)
            if _is_timing_path(new_path):
                continue
            projected[key] = _strip_timing(item, new_path)
        return projected
    if isinstance(value, list):
        return [_strip_timing(item, path) for item in value]
    return value


def _as_wire(value: object) -> JsonValue:
    """Render a frozen result dataclass to its declared wire dict, else pass through."""
    if is_dataclass(value) and not isinstance(value, type):
        return to_dict(cast(FreezableRecord, value))
    return cast(JsonValue, value)


def response_equivalent_result(result: object) -> JsonValue:
    """One crawl result with only declared observation timings projected out."""
    wire = _as_wire(result)
    if not isinstance(wire, dict):
        return wire
    return cast(JsonValue, _strip_timing(wire))


def response_equivalent_results(results: Sequence[object]) -> list[JsonValue]:
    """Project a page-result list for order-preserving equivalence comparisons."""
    return [response_equivalent_result(result) for result in results]


__all__ = ["TIMING_FIELD_PATHS", "response_equivalent_result", "response_equivalent_results"]
