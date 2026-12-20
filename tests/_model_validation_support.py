"""Shared assertions for the typed-model validation suites."""

from __future__ import annotations

import pytest
from pydantic import ValidationError


def assert_typed_value_refused(adapter, value, token: str) -> None:
    """A typed model validates the value only by refusing it with ``token``."""
    with pytest.raises(ValidationError, match=token):
        adapter.validate_python(value)
