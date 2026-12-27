"""Receipt HMAC keyring parsing: one typed owner for the dedicated env JSON map."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import cast

from crawlutron.safety.json_safe import ParseRefused, parse_json
from crawlutron.vocabulary.receipts import valid_key_id

_KEYRING_NESTING = 4
_SECRET_BYTE_MIN = 32
_SECRET_BYTE_MAX = 4096
_ACTIVE_KEY_KNOB = "CRAWLUTRON_RECEIPT_ACTIVE_KEY_ID"


class ReceiptKeyring:
    """Validated receipt signing keys; disabled when no active key id is configured."""

    __slots__ = ("_active_key_id", "_secrets")

    def __init__(self, active_key_id: str = "", secrets: Mapping[str, str] | None = None) -> None:
        """Hold the active key id and its secret map; repr never includes a secret."""
        self._active_key_id = active_key_id
        self._secrets: Mapping[str, str] = MappingProxyType(dict(secrets or {}))

    @property
    def active_key_id(self) -> str:
        """The key id new receipts are signed under; empty when disabled."""
        return self._active_key_id

    @property
    def enabled(self) -> bool:
        """Whether signing is configured for this process."""
        return bool(self._active_key_id)

    @property
    def key_ids(self) -> tuple[str, ...]:
        """Every configured key id, sorted; verification keys remain available across rotation."""
        return tuple(sorted(self._secrets))

    def secret_for(self, key_id: str) -> str | None:
        """Named accessor for one key's secret; None when the key id is absent."""
        return self._secrets.get(key_id)

    def active_secret(self) -> str | None:
        """The active key's secret, or None when disabled."""
        return self._secrets.get(self._active_key_id)

    def __repr__(self) -> str:
        """Render only the non-secret active key id and whether signing is enabled."""
        return f"ReceiptKeyring(active_key_id={self._active_key_id!r}, enabled={self.enabled})"


def _secret_bytes(secret: object) -> bytes:
    """Encode one opaque secret to UTF-8 or refuse with a payload-free message."""
    if not isinstance(secret, str):
        raise ValueError("receipt keyring secret must be text")
    try:
        encoded = secret.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError("receipt keyring secret must be valid UTF-8 text") from error
    if not _SECRET_BYTE_MIN <= len(encoded) <= _SECRET_BYTE_MAX:
        raise ValueError("receipt keyring secret must be 32..4096 UTF-8 bytes")
    return encoded


def _validated_secrets(raw: str) -> dict[str, str]:
    """Parse the keyring JSON and validate every key id and secret without echoing values."""
    try:
        parsed = parse_json(
            raw,
            expected=dict,
            max_depth=_KEYRING_NESTING,
            refuse_duplicate_keys=True,
        )
    except ParseRefused as error:
        raise ValueError(f"receipt keyring refused: {error}") from error
    if not isinstance(parsed, dict):
        raise ValueError("receipt keyring must be a JSON object")
    secrets: dict[str, str] = {}
    for key in sorted(parsed):
        if not isinstance(key, str) or not valid_key_id(key):
            raise ValueError("receipt keyring key id must be 1..64 characters from A-Za-z0-9._-")
        value = parsed[key]
        _secret_bytes(value)
        secrets[key] = cast("str", value)
    return secrets


def parse_receipt_keyring(keyring_json: str, active_key_id: str) -> ReceiptKeyring:
    """Parse the dedicated receipt keyring env pair; blank plus blank is disabled."""
    if not isinstance(keyring_json, str) or not isinstance(active_key_id, str):
        raise ValueError("receipt keyring inputs must be text")
    keyring_blank = keyring_json.strip() == ""
    active_blank = active_key_id.strip() == ""
    if keyring_blank and active_blank:
        return ReceiptKeyring()
    if keyring_blank:
        raise ValueError(f"receipt keyring is empty but {_ACTIVE_KEY_KNOB} is set")
    if active_blank:
        raise ValueError(f"receipt keyring is set without {_ACTIVE_KEY_KNOB}")
    if not valid_key_id(active_key_id):
        raise ValueError("receipt active key id must be 1..64 characters from A-Za-z0-9._-")
    secrets = _validated_secrets(keyring_json)
    if active_key_id not in secrets:
        raise ValueError("receipt keyring does not contain the active key id")
    return ReceiptKeyring(active_key_id, secrets)


__all__ = ["ReceiptKeyring", "parse_receipt_keyring"]
