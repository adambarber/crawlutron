"""Response model for the owner-scoped signed receipt read."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

from crawlutron.models.receipt_entry import ReceiptEntry


class ReceiptResponse(BaseModel):
    """Receipts for one request in result submission order."""

    receipt_id: Annotated[
        str,
        Field(description="Request id whose signed receipts are returned."),
    ]
    receipts: Annotated[
        list[ReceiptEntry],
        Field(description="Signed receipt entries in result submission order."),
    ]


__all__ = ["ReceiptResponse"]
