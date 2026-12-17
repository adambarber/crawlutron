"""Shared pydantic validation-error assertions for the model bound tests."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from pydantic import ValidationError


def assert_field_error(build: Callable[[], object], field_name: str, error_type: str) -> None:
    with pytest.raises(ValidationError) as raised:
        build()
    error = raised.value.errors()[0]
    assert error["loc"] == (field_name,)
    assert error["type"] == error_type
