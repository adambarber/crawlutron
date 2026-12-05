"""CallerKey repr: neither stored hash may appear in the rendered model."""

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
    with pytest.raises(ValidationError):
        CallerKey(key_id="k", key_hash="h", max_pages=-1)


def test_a_negative_key_concurrency_quota_is_refused_by_the_model():
    with pytest.raises(ValidationError):
        CallerKey(key_id="k", key_hash="h", max_concurrency=-1)
