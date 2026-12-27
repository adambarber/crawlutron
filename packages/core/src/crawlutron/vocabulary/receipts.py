"""Receipt identifier and signature alphabets: one owner for both shape checks."""

from __future__ import annotations

_KEY_ID_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")
_KEY_ID_MIN = 1
_KEY_ID_MAX = 64
_SIGNATURE_CHARS = frozenset("0123456789abcdef")
_SIGNATURE_LENGTH = 64


def valid_key_id(value: str) -> bool:
    """Whether ``value`` is a 1..64-character key id from the declared alphabet."""
    return _KEY_ID_MIN <= len(value) <= _KEY_ID_MAX and all(char in _KEY_ID_CHARS for char in value)


def valid_signature(value: str) -> bool:
    """Whether ``value`` is a 64-character lowercase hexadecimal HMAC-SHA256 digest."""
    return len(value) == _SIGNATURE_LENGTH and all(char in _SIGNATURE_CHARS for char in value)


__all__ = ["valid_key_id", "valid_signature"]
