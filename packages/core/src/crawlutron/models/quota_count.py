from __future__ import annotations

from typing import Annotated

from pydantic import Field

#: One quota, one home: a non-negative int (a bool is not a count), 0 meaning no cap.
QuotaCount = Annotated[int, Field(ge=0, strict=True)]


def validated_quota(value: int) -> int:
    """Return a quota that skipped model validation, refusing a negative one.

    ``model_copy``/``model_construct`` bypass ``QuotaCount``, so every reader
    treats a carried negative as a defect instead of as the unbounded sentinel.
    """
    if value < 0:
        raise ValueError(f"a negative quota ({value}) bypassed model validation")
    return value
