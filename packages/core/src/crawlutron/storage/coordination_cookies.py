"""Cross-process shared cookie storage.

``merge`` unions cookie slots in one transaction; ``touched_at`` drives LRU eviction.
Payloads encrypt at rest with a configured key; without one, writes refuse to persist.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import time
from collections.abc import Mapping
from pathlib import Path

from crawlutron.storage.coordination_store import CoordinationStore
from crawlutron.storage.migrations.manifest import StoreSchema
from crawlutron.storage.safe_db import in_txn, txn_read, txn_write
from crawlutron.transport.cookie_store import DEFAULT_MAX_SLOT_BYTES, bound_slot

__all__ = ["CookiePersistenceRefused", "DEFAULT_MAX_HOSTS_PER_NAMESPACE", "SharedCookieStore"]

_logger = logging.getLogger(__name__)

DEFAULT_MAX_HOSTS_PER_NAMESPACE = 1024

# Framing for an encrypted payload: version byte + salt + nonce + HMAC tag + ciphertext,
# base64-encoded so the binary frame survives a TEXT column intact.
_COOKIE_VERSION = b"\x01"
_COOKIE_SALT_LEN = 16
_COOKIE_NONCE_LEN = 16
_COOKIE_TAG_LEN = 32
_COOKIE_KEY_LEN = 32
_COOKIE_PBKDF2_ITERATIONS = 100_000


class CookiePersistenceRefused(Exception):
    """Cookie persistence cannot be encrypted safely, so nothing is written."""


class SharedCookieStore(CoordinationStore):
    """Cookie storage shared by every worker process.

    ``namespace`` and ``host`` are both caller-derived, so both are bound
    parameters on every statement; no path here interpolates either into SQL.
    """

    schema = StoreSchema.COORDINATION_COOKIES

    def __init__(
        self,
        db_path: str | Path,
        *,
        max_hosts: int = DEFAULT_MAX_HOSTS_PER_NAMESPACE,
        max_slot_bytes: int = DEFAULT_MAX_SLOT_BYTES,
        encryption_key: str = "",
    ) -> None:
        super().__init__(db_path)
        self._max_hosts = max(1, int(max_hosts))
        self._max_slot_bytes = max(2, int(max_slot_bytes))
        self._encryption_key = encryption_key
        self.last_load_bounded = False
        self.refused_writes = 0
        self.last_refusal: CookiePersistenceRefused | None = None
        self._refusal_logged = False
        self._enc_key: bytes | None = None
        self._mac_key: bytes | None = None
        if encryption_key:
            derived = self._derive_keys(encryption_key)
            self._enc_key, self._mac_key = derived

    def _derive_keys(self, key: str) -> tuple[bytes, bytes]:
        """Derive (encryption, MAC) subkeys from the configured cookie key."""
        material = hashlib.pbkdf2_hmac(
            "sha256", key.encode("utf-8"), b"crawlutron-cookie-v1", _COOKIE_PBKDF2_ITERATIONS, dklen=64
        )
        return material[:_COOKIE_KEY_LEN], material[_COOKIE_KEY_LEN:]

    def _keystream(self, key: bytes, nonce: bytes, length: int) -> bytes:
        """HMAC-SHA256 counter-mode keystream; XOR with plaintext for encryption."""
        out = bytearray()
        counter = 0
        while len(out) < length:
            block = hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
            out.extend(block)
            counter += 1
        return bytes(out[:length])

    def _encrypt(self, payload: str) -> str:
        """Encrypt one serialized slot; raises when no key is configured."""
        enc_key = self._enc_key
        mac_key = self._mac_key
        if enc_key is None or mac_key is None:
            raise CookiePersistenceRefused("cookie persistence requires a configured encryption key")
        salt = os.urandom(_COOKIE_SALT_LEN)
        nonce = os.urandom(_COOKIE_NONCE_LEN)
        plaintext = payload.encode("utf-8")
        keystream = self._keystream(enc_key, nonce, len(plaintext))
        ciphertext = bytes(a ^ b for a, b in zip(plaintext, keystream, strict=True))
        tag = hmac.new(mac_key, salt + nonce + ciphertext, hashlib.sha256).digest()
        frame = _COOKIE_VERSION + salt + nonce + tag + ciphertext
        return base64.b64encode(frame).decode("ascii")

    def _encrypt_slot(self, slot: Mapping[str, str]) -> str | None:
        """Encrypt one bounded slot, or count a refusal and return None.

        An unconfigured key must cost the cookie, never the request or the boot;
        the first refusal warns, every refusal increments ``refused_writes``.
        """
        try:
            return self._encrypt(json.dumps(bound_slot(dict(slot), self._max_slot_bytes)))
        except CookiePersistenceRefused as refusal:
            self.refused_writes += 1
            self.last_refusal = refusal
            if not self._refusal_logged:
                self._refusal_logged = True
                _logger.warning("cookie persistence refused: %s", refusal)
            return None

    def _decode(self, payload: str) -> dict[str, str]:
        """Decode one stored slot; any undecryptable or legacy row yields an emptied jar."""
        try:
            data = base64.b64decode(payload)
        except ValueError:
            return {}
        if not data or data[0:1] != _COOKIE_VERSION:
            return {}  # legacy plaintext row: fail closed, never trust it
        if len(data) < 1 + _COOKIE_SALT_LEN + _COOKIE_NONCE_LEN + _COOKIE_TAG_LEN:
            return {}
        cut = 1 + _COOKIE_SALT_LEN
        salt = data[1:cut]
        nonce = data[cut : cut + _COOKIE_NONCE_LEN]
        tag_start = cut + _COOKIE_NONCE_LEN
        tag = data[tag_start : tag_start + _COOKIE_TAG_LEN]
        ciphertext = data[tag_start + _COOKIE_TAG_LEN :]
        enc_key = self._enc_key
        mac_key = self._mac_key
        if enc_key is None or mac_key is None:
            return {}  # no key: cannot trust any stored bytes
        expected = hmac.new(mac_key, salt + nonce + ciphertext, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, tag):
            return {}
        keystream = self._keystream(enc_key, nonce, len(ciphertext))
        plaintext = bytes(a ^ b for a, b in zip(ciphertext, keystream, strict=True))
        try:
            decoded = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {}
        return {str(k): str(v) for k, v in decoded.items()} if isinstance(decoded, dict) else {}

    def load(self, namespace: str, host: str) -> dict[str, str]:
        """Return the cookies for one slot under self._lock.

        The returned slot is bounded to ``self._max_slot_bytes`` like every write;
        if bounding dropped entries, ``last_load_bounded`` is set.
        """
        with self._lock:
            with txn_read(self._conn, owner="coordination_cookies.load"):
                row = self._conn.execute(
                    "SELECT payload FROM coordination_cookies WHERE namespace = ? AND host = ?",
                    (namespace or "", host),
                ).fetchone()
        if row is None:
            self.last_load_bounded = False
            return {}
        decoded = self._decode(row[0])
        bounded = bound_slot(decoded, self._max_slot_bytes)
        self.last_load_bounded = len(bounded) != len(decoded)
        return bounded

    def merge(self, namespace: str, host: str, cookies: Mapping[str, str]) -> None:
        """Union ``cookies`` into the slot, then evict past the per-namespace cap.

        Lock order: store lock (``self._lock``) first, then ``BEGIN IMMEDIATE``
        on the shared connection -- never the reverse (one RLock per db file).
        """
        key = (namespace or "", host)
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.merge"):
                row = self._conn.execute(
                    "SELECT payload FROM coordination_cookies WHERE namespace = ? AND host = ?",
                    key,
                ).fetchone()
                existing = self._decode(row[0]) if row else {}
                # Updated names move to the tail: the newest write wins the byte budget.
                merged = {name: value for name, value in existing.items() if name not in cookies}
                merged.update(cookies)
                payload = self._encrypt_slot(merged)
                if payload is None:
                    return
                self._upsert_slot(key[0], key[1], payload, time.time())
                self._conn.execute(
                    "DELETE FROM coordination_cookies WHERE (namespace, host) IN ("
                    "SELECT namespace, host FROM coordination_cookies WHERE namespace = ? "
                    "ORDER BY touched_at DESC, host DESC LIMIT -1 OFFSET ?)",
                    (key[0], self._max_hosts),
                )

    def clear(self, namespace: str = "") -> None:
        """Clear exactly one namespace; ``""`` is the anonymous key, never "all"."""
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.clear"):
                self._conn.execute("DELETE FROM coordination_cookies WHERE namespace = ?", (namespace or "",))

    def clear_all(self) -> None:
        """Clear every namespace; the only door to the delete-everything path."""
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.clear_all"):
                self._conn.execute("DELETE FROM coordination_cookies")

    def touch(self, namespace: str, host: str) -> None:
        """Mark one slot recently used (the read path)."""
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.touch"):
                self._conn.execute(
                    "UPDATE coordination_cookies SET touched_at = ? WHERE namespace = ? AND host = ?",
                    (time.time(), namespace or "", host),
                )

    def slots_for_namespace(self, namespace: str) -> dict[str, dict[str, str]]:
        """One namespace's slots as {host: cookies}; every access under self._lock."""

        with self._lock:
            with txn_read(self._conn, owner="coordination_cookies.slots_for_namespace"):
                rows = self._conn.execute(
                    "SELECT host, payload FROM coordination_cookies WHERE namespace = ?",
                    (namespace or "",),
                ).fetchall()
        return {str(host): self._decode(payload) for host, payload in rows}

    def put(self, namespace: str, host: str, value: Mapping[str, str]) -> None:
        """Replace one slot's payload wholesale (the prune path).

        Scoped to exactly this (namespace, host); only removes records, so a
        prune cannot resurrect a deleted cookie.
        """
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.put"):
                payload = self._encrypt_slot(value)
                if payload is None:
                    return
                self._upsert_slot(namespace or "", host, payload, time.time())

    def _upsert_slot(self, namespace: str, host: str, payload: str, touched_at: float) -> None:
        """The one upsert statement; ``merge`` and ``put`` differ only in their caller.

        Caller must hold self._lock and be inside an active txn_write block.
        """
        with in_txn(self._conn):
            self._conn.execute(
                "INSERT INTO coordination_cookies (namespace, host, payload, touched_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(namespace, host) DO UPDATE SET "
                "payload = excluded.payload, touched_at = excluded.touched_at",
                (namespace, host, payload, touched_at),
            )
