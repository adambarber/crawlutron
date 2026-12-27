"""Shared signed receipt claims: receipt id, key id, issued_at, and signature type."""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field, field_validator

from crawlutron.vocabulary.receipts import valid_key_id, valid_signature


def _checked_signature(value: str) -> str:
    """Signatures are lowercase hex HMAC-SHA256 digests; refusal never echoes the value."""
    if not valid_signature(value):
        raise ValueError("signature must be 64 lowercase hexadecimal characters")
    return value


ReceiptSignature = Annotated[
    str,
    Field(description="Lowercase hex HMAC-SHA256 over the canonical JSON payload."),
    AfterValidator(_checked_signature),
]


class ReceiptClaims(BaseModel):
    """Claims shared by a signed receipt and one response receipt entry."""

    receipt_id: Annotated[
        str,
        Field(min_length=1, description="Request id the receipt was issued for."),
    ]
    key_id: Annotated[
        str,
        Field(description="Keyring key id that signed the canonical payload."),
    ]
    issued_at: Annotated[
        int,
        Field(ge=0, description="Epoch seconds when the receipt was signed."),
    ]

    @field_validator("issued_at", mode="before")
    @classmethod
    def _refuse_boolean_timestamp(cls, value: object) -> object:
        """Boolean is not an epoch timestamp; kills pydantic's int coercion of True."""
        if isinstance(value, bool):
            raise ValueError("issued_at must be an integer epoch timestamp")
        return value

    @field_validator("key_id")
    @classmethod
    def _key_id_shape(cls, value: str) -> str:
        """Key ids are 1..64 chars of the declared alphabet; refusal never echoes the value."""
        if not valid_key_id(value):
            raise ValueError("key_id must be 1..64 characters from A-Za-z0-9._-")
        return value


__all__ = ["ReceiptClaims", "ReceiptSignature"]
