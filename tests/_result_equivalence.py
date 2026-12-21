"""Declared result projection for response-equivalence oracles.

Strips declared timing fields (diagnostics.extraction_ms, runtime.elapsed_ms,
attempted_strategies[].elapsed_ms) so wall-clock drift cannot hide data changes.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import is_dataclass
from typing import cast

import pytest

from crawlutron.models.freezable_record import FreezableRecord
from crawlutron.models.json_value import JsonValue
from crawlutron.models.serialization import to_dict

#: Timing fields that are observation noise, not crawl data. A new timing field added
#: to a result must be added here or it will break response-equivalence comparisons.
TIMING_FIELD_PATHS: frozenset[tuple[str, ...]] = frozenset(
    {
        ("diagnostics", "extraction_ms"),
        ("runtime", "elapsed_ms"),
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


def test_declared_timing_fields_strip_known_timings() -> None:
    """Kills a projection that leaves a timing field in place."""
    sample: dict[str, object] = {
        "diagnostics": {"extraction_ms": 1, "content_metrics": {"visible_text_length": 4}},
        "runtime": {"elapsed_ms": 2, "final_url": "https://example.com/a"},
        "attempted_strategies": [{"strategy": "HTTP_DECLARED_CRAWLER", "elapsed_ms": 3, "http_status": 200}],
        "text": "body",
    }
    assert response_equivalent_result(sample) == {
        "diagnostics": {"content_metrics": {"visible_text_length": 4}},
        "runtime": {"final_url": "https://example.com/a"},
        "attempted_strategies": [{"strategy": "HTTP_DECLARED_CRAWLER", "http_status": 200}],
        "text": "body",
    }


def _deep_set(d: dict[str, object], path: tuple[str, ...], variant: object) -> None:
    """Set a nested value on a deep copy, creating intermediate dicts as needed."""
    target = d
    for key in path[:-1]:
        nxt = target.get(key)
        if not isinstance(nxt, dict):
            nxt = {}
            target[key] = nxt
        target = nxt
    target[path[-1]] = variant


@pytest.mark.parametrize(
    ("field_path", "variant"),
    [
        (("text",), "other"),
        (("diagnostics", "content_metrics"), {"visible_text_length": 5}),
        (("original_url",), "https://example.com/b"),
        (("diagnostics", "other_key"), "value"),
    ],
)
def test_projection_distinguishes_data_fields(field_path: tuple[str, ...], variant: object) -> None:
    """Kills a projection that hides a real data change behind timing stripping."""
    baseline: dict[str, object] = {
        "original_url": "https://example.com/a",
        "text": "body",
        "diagnostics": {"extraction_ms": 1, "content_metrics": {"visible_text_length": 4}},
    }

    changed: dict[str, object] = json.loads(json.dumps(baseline))
    _deep_set(changed, field_path, variant)
    assert response_equivalent_result(baseline) != response_equivalent_result(changed)


@pytest.mark.parametrize(
    "timing_path",
    [("diagnostics", "extraction_ms"), ("runtime", "elapsed_ms"), ("attempted_strategies", "elapsed_ms")],
)
def test_projection_ignores_each_timing_field(timing_path: tuple[str, ...]) -> None:
    """Kills a projection that fails to strip a declared timing field."""
    baseline: dict[str, object] = {
        "diagnostics": {"extraction_ms": 1, "size_bytes": 100},
        "runtime": {"elapsed_ms": 2, "final_url": "https://example.org/page"},
        "attempted_strategies": [{"strategy": "BROWSER_HEADLESS", "elapsed_ms": 5}],
        "text": "other body",
    }

    changed: dict[str, object] = json.loads(json.dumps(baseline))
    target: object = changed
    for key in timing_path[:-1]:
        if isinstance(target, dict):
            nxt = target.get(key)
            if isinstance(nxt, list) and nxt:
                target = nxt[0]
            elif isinstance(nxt, dict):
                target = nxt
            else:
                break
        else:
            break
    if isinstance(target, dict):
        target[timing_path[-1]] = 999
    assert response_equivalent_result(baseline) == response_equivalent_result(changed)


__all__ = ["TIMING_FIELD_PATHS", "response_equivalent_result", "response_equivalent_results"]
