"""Numeric wire knobs answer how many, never yes or no."""

from __future__ import annotations

from typing import Annotated

from pydantic import BeforeValidator

__all__ = ["NumericFloat", "NumericInt", "refuse_boolean_numeric"]


def refuse_boolean_numeric[T](value: T) -> T:
    """Refuse a boolean before pydantic's lax mode coerces ``True`` to 1.

    ``bool`` is an ``int`` subclass, so a duration or count knob would otherwise
    accept a yes/no answer and silently buy a one-second budget or zero retries.
    """
    if isinstance(value, bool):
        raise ValueError(f"must be a number, not a boolean, got {value!r}")
    return value


#: A whole-number knob that refuses booleans. The validator sits on the ``int``
#: branch, so an optional knob's ``None`` still means absent rather than a crash.
NumericInt = Annotated[int, BeforeValidator(refuse_boolean_numeric)]
NumericFloat = Annotated[float, BeforeValidator(refuse_boolean_numeric)]
