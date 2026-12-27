"""Signed provenance receipt claims carried beside a result's provenance block."""

from __future__ import annotations

from crawlutron.models.receipt_claims import ReceiptClaims, ReceiptSignature


class ProvenanceReceipt(ReceiptClaims):
    """One HMAC-SHA256 provenance receipt; verification is offline only."""

    signature: ReceiptSignature


__all__ = ["ProvenanceReceipt"]
