"""Declared result projection for response-equivalence oracles.

Wall-clock observation timings (diagnostics.extraction_ms) vary between equivalent
crawls; this projection removes only those timings and keeps every data field.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import is_dataclass
from typing import cast

from crawlutron.models.freezable_record import FreezableRecord
from crawlutron.models.json_value import JsonValue
from crawlutron.models.serialization import to_dict


def _as_wire(value: object) -> JsonValue:
    """Render a frozen result dataclass to its declared wire dict, else pass through."""
    if is_dataclass(value) and not isinstance(value, type):
        return to_dict(cast(FreezableRecord, value))
    return cast(JsonValue, value)


def response_equivalent_result(result: object) -> JsonValue:
    """One crawl result with only observation timings projected out."""
    wire = _as_wire(result)
    if not isinstance(wire, dict):
        return wire
    projected: dict[str, JsonValue] = dict(wire)
    diagnostics = projected.get("diagnostics")
    if isinstance(diagnostics, dict):
        trimmed = dict(diagnostics)
        trimmed.pop("extraction_ms", None)
        projected["diagnostics"] = trimmed
    return projected


def response_equivalent_results(results: Sequence[object]) -> list[JsonValue]:
    """Project a page-result list for order-preserving equivalence comparisons."""
    return [response_equivalent_result(result) for result in results]


__all__ = ["response_equivalent_result", "response_equivalent_results"]
