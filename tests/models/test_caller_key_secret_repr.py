"""CallerKey repr and quota bounds: neither hash renders, no quota coerces."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from crawlutron.models.caller_key import CallerKey


def _record(**overrides: str) -> CallerKey:
    fields = {"key_id": "k", "key_hash": "ACTIVE-SECRET", "previous_hash": "ROTATION-SECRET"}
    fields.update(overrides)
    return CallerKey(**fields)


def test_the_rotation_hash_never_renders():
    rendered = repr(_record())

    assert "previous_hash" not in rendered
    assert "ROTATION-SECRET" not in rendered


def test_the_active_hash_never_renders():
    rendered = repr(_record())

    assert "key_hash" not in rendered
    assert "ACTIVE-SECRET" not in rendered


def test_the_hashes_stay_usable_for_comparison():
    record = _record()

    assert record.previous_hash == "ROTATION-SECRET"
    assert record.key_hash == "ACTIVE-SECRET"
    assert record == _record()


def test_a_negative_key_page_quota_is_refused_by_the_model():
    with pytest.raises(ValidationError) as raised:
        CallerKey(key_id="k", key_hash="h", max_pages=-1)
    error = raised.value.errors()[0]
    assert error["loc"] == ("max_pages",)
    assert error["type"] == "greater_than_equal"


def test_a_negative_key_concurrency_quota_is_refused_by_the_model():
    with pytest.raises(ValidationError) as raised:
        CallerKey(key_id="k", key_hash="h", max_concurrency=-1)
    error = raised.value.errors()[0]
    assert error["loc"] == ("max_concurrency",)
    assert error["type"] == "greater_than_equal"


def test_a_bool_is_never_a_key_page_quota():
    with pytest.raises(ValidationError) as raised:
        CallerKey(key_id="k", key_hash="h", max_pages=True)
    error = raised.value.errors()[0]
    assert error["loc"] == ("max_pages",)
    assert error["type"] == "int_type"


def test_an_unexpected_key_field_is_refused_rather_than_dropped():
    """A typo'd quota is a refusal, never a silently dropped field (``extra=forbid``)."""
    with pytest.raises(ValidationError) as raised:
        CallerKey.model_validate({"key_id": "k", "key_hash": "h", "max_page": 1})
    error = raised.value.errors()[0]
    assert error["loc"] == ("max_page",)
    assert error["type"] == "extra_forbidden"
