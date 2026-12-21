"""Collected response-equivalence projection oracle: timing noise versus data."""

from __future__ import annotations

import copy
from typing import cast

import pytest

from crawlutron.models.json_value import JsonValue
from crawlutron.models.serialization import to_dict
from tests._assertions import wire_results
from tests._crawl_runners import crawled_results
from tests._result_equivalence import TIMING_FIELD_PATHS, response_equivalent_result


def _deep_set(value: dict[str, object], path: tuple[str, ...], variant: object) -> None:
    """Set one nested path to ``variant``, stepping through list elements when present."""
    target: object = value
    for key in path[:-1]:
        assert isinstance(target, dict)
        nxt = target[key]
        target = nxt[0] if isinstance(nxt, list) else nxt
    assert isinstance(target, dict)
    target[path[-1]] = variant


def _baseline() -> dict[str, object]:
    return {
        "original_url": "https://example.com/a",
        "text": "body",
        "diagnostics": {
            "extraction_ms": 1,
            "runtime": {"elapsed_ms": 2, "final_url": "https://example.org/page"},
            "content_metrics": {"visible_text_length": 4},
        },
        "attempted_strategies": [{"strategy": "BROWSER_HEADLESS", "elapsed_ms": 5}],
    }


def test_declared_timing_fields_strip_known_timings() -> None:
    """Kills a projection that leaves a timing field in place or drops a data field."""
    sample: dict[str, object] = {
        "diagnostics": {
            "extraction_ms": 1,
            "runtime": {"elapsed_ms": 2, "final_url": "https://example.com/a"},
            "content_metrics": {"visible_text_length": 4},
        },
        "attempted_strategies": [{"strategy": "HTTP_DECLARED_CRAWLER", "elapsed_ms": 3, "http_status": 200}],
        "text": "body",
    }
    assert response_equivalent_result(sample) == {
        "diagnostics": {
            "runtime": {"final_url": "https://example.com/a"},
            "content_metrics": {"visible_text_length": 4},
        },
        "attempted_strategies": [{"strategy": "HTTP_DECLARED_CRAWLER", "http_status": 200}],
        "text": "body",
    }


@pytest.mark.parametrize(
    "timing_path",
    [
        ("diagnostics", "extraction_ms"),
        ("diagnostics", "runtime", "elapsed_ms"),
        ("attempted_strategies", "elapsed_ms"),
    ],
    ids=["diagnostics-extraction_ms", "runtime-elapsed_ms", "attempted_strategies-elapsed_ms"],
)
def test_projection_ignores_each_timing_field(timing_path: tuple[str, ...]) -> None:
    """Kills a projection that fails to strip one declared timing field (minimal pair)."""
    baseline = _baseline()
    changed = copy.deepcopy(baseline)
    _deep_set(changed, timing_path, 999)
    assert response_equivalent_result(baseline) == response_equivalent_result(changed)


@pytest.mark.parametrize(
    ("field_path", "variant"),
    [
        (("text",), "other"),
        (("diagnostics", "content_metrics"), {"visible_text_length": 5}),
        (("original_url",), "https://example.com/b"),
        (("diagnostics", "runtime", "final_url"), "https://example.org/other"),
    ],
    ids=["text", "content_metrics", "original_url", "runtime_final_url"],
)
def test_projection_distinguishes_data_fields(field_path: tuple[str, ...], variant: object) -> None:
    """Kills a projection that hides a real data change behind timing stripping."""
    baseline = _baseline()
    changed = copy.deepcopy(baseline)
    _deep_set(changed, field_path, variant)
    assert response_equivalent_result(baseline) != response_equivalent_result(changed)


def _leaf_ms_paths(value: object, path: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    """Every leaf key ending ``_ms``; list indices collapse to the declared container name."""
    found: set[tuple[str, ...]] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            new_path = path + (key,)
            if key.endswith("_ms"):
                found.add(new_path)
            found |= _leaf_ms_paths(item, new_path)
    elif isinstance(value, list):
        for item in value:
            found |= _leaf_ms_paths(item, path)
    return found


async def test_timing_field_paths_cover_every_timing_key_the_wire_carries() -> None:
    """Kills an undeclared timing field on the real wire or a declared path the wire lacks."""
    crawled = await crawled_results(
        {"/": (200, "<html><body>hello</body></html>", "text/html")},
        limits={"max_depth": 0, "max_pages": 1},
        policy={},
    )
    wire = to_dict(wire_results(cast("dict[str, JsonValue]", crawled))[0])
    derived = _leaf_ms_paths(wire)
    assert derived, "the wire walk found no timing key; the derivation went blind"
    assert derived == set(TIMING_FIELD_PATHS)
