"""Extraction schema: non-finite numbers route through the missing-field/quality path."""

from collections.abc import Mapping

import pytest

from crawlutron_extract.schema import FieldKind, FieldSpec, Schema, extract_records


def _number_schema() -> Schema:
    return Schema(
        record="div.item",
        fields=(FieldSpec(name="score", selector=".score", kind=FieldKind.NUMBER, required=True),),
    )


@pytest.mark.parametrize("text", ["NaN", "Infinity", "-Infinity", "nan", "inf", "-inf"])
def test_extract_records_rejects_non_finite_number(text):
    """Non-finite NUMBER text is treated as missing: required field absent, quality flagged."""
    html = f'<div class="item"><span class="score">{text}</span></div>'
    result = extract_records(html, _number_schema())
    assert result.records == ()
    assert "schema_required_missing" in result.flags


def test_extract_records_keeps_finite_number():
    html = '<div class="item"><span class="score">3.5</span></div>'
    result = extract_records(html, _number_schema())
    assert result.records == ({"score": 3.5},)


def test_extract_records_non_finite_serializes_strict_json():
    """Non-finite values never reach the record, so strict JSON serialization succeeds."""
    import json

    html = (
        '<div class="item"><span class="score">Infinity</span></div>'
        '<div class="item"><span class="score">nan</span></div>'
    )
    result = extract_records(html, _number_schema())
    assert result.records == ()
    records: tuple[Mapping[str, object], ...] = result.records
    json.dumps([dict(r) for r in records])
