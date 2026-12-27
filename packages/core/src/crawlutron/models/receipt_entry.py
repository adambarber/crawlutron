"""One signed receipt entry in the owner-scoped receipt response."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from crawlutron.models.provenance_block import ProvenanceBlock
from crawlutron.models.receipt_claims import ReceiptClaims, ReceiptSignature


class ReceiptEntry(ReceiptClaims):
    """The receipt claims paired with the provenance block they sign."""

    provenance: Annotated[
        ProvenanceBlock,
        Field(description="Unsigned provenance block covered by the signature."),
    ]
    signature: ReceiptSignature


__all__ = ["ReceiptEntry"]
