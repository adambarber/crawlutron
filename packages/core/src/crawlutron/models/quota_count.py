from __future__ import annotations

from typing import Annotated

from pydantic import Field

#: One quota, one home: a non-negative int (a bool is not a count), 0 meaning no cap.
QuotaCount = Annotated[int, Field(ge=0, strict=True)]
