"""The rotation body carries no caller-chosen key material."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from crawlutron.models.key_rotate_request import KeyRotateRequest

_CHOSEN = "ck_" + "a" * 16 + "." + "b" * 32


def test_rotation_request_is_empty():
    assert KeyRotateRequest().model_dump() == {}


def test_rotation_request_refuses_any_supplied_field():
    with pytest.raises(ValidationError):
        KeyRotateRequest.model_validate({"new_secret": _CHOSEN})


def test_rotation_request_refuses_an_unknown_field():
    with pytest.raises(ValidationError):
        KeyRotateRequest.model_validate({"secret": _CHOSEN})
