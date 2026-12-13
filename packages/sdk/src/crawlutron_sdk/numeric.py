"""The SDK's own numeric wire door: a boolean answers yes or no, never how many.

The SDK mirrors the service contract without importing it, so the predicate is
restated here; the parity gate holds both packages to the same refusal.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BeforeValidator

__all__ = ["NumericFloat", "NumericInt"]


def _refuse_boolean_numeric[T](value: T) -> T:
    """Refuse a yes/no answer where the wire declares a number.

    ``bool`` subclasses ``int``, so pydantic's lax mode would otherwise turn a
    JSON ``true`` into a one-second interval or a one-page quota.
    """
    if isinstance(value, bool):
        raise ValueError("a boolean is not a number")
    return value


NumericInt = Annotated[int, BeforeValidator(_refuse_boolean_numeric)]
NumericFloat = Annotated[float, BeforeValidator(_refuse_boolean_numeric)]
