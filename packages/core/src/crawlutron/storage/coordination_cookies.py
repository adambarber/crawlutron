"""Cross-process shared cookie storage.

``merge`` unions cookie slots in one transaction; ``touched_at`` drives LRU eviction.
Payloads encrypt at rest with a configured key; without one, writes refuse to persist.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from crawlutron.safety.json_safe import ParseRefused, dump_json, parse_stored_json
from crawlutron.storage.coordination_store import CoordinationStore
from crawlutron.storage.migrations.manifest import StoreSchema
from crawlutron.storage.safe_db import in_txn, txn_read, txn_write
from crawlutron.transport.cookie_store import DEFAULT_MAX_SLOT_BYTES, bound_slot

__all__ = ["CookiePersistenceRefused", "DEFAULT_MAX_HOSTS_PER_NAMESPACE", "SharedCookieStore"]

_logger = logging.getLogger(__name__)

DEFAULT_MAX_HOSTS_PER_NAMESPACE = 1024

# Framing for an encrypted payload: version + key id + nonce + tag + ciphertext, base64
# so the binary frame survives a TEXT column. The key id names a rotation.
_COOKIE_VERSION = b"\x02"
_COOKIE_KID_LEN = 4
_COOKIE_NONCE_LEN = 16
_COOKIE_TAG_LEN = 32
_COOKIE_KEY_LEN = 32
_COOKIE_PBKDF2_ITERATIONS = 100_000
_COOKIE_HEADER_LEN = 1 + _COOKIE_KID_LEN + _COOKIE_NONCE_LEN + _COOKIE_TAG_LEN

# Why a stored slot yielded no cookies. Counted per reason so a key rotation shows up
# as `wrong_key` (and a flipped bit as `tampered`) instead of one silent empty jar.
_REASON_LEGACY = "legacy"
_REASON_CORRUPT = "corrupt"
_REASON_NO_KEY = "no_key"
_REASON_WRONG_KEY = "wrong_key"
_REASON_TAMPERED = "tampered"
_REJECTION_REASONS: tuple[str, ...] = (
    _REASON_LEGACY,
    _REASON_CORRUPT,
    _REASON_NO_KEY,
    _REASON_WRONG_KEY,
    _REASON_TAMPERED,
)


def _kid_for(mac_key: bytes) -> bytes:
    """Four-byte key identifier: it tells a rotation from a tampered row."""
    return hmac.new(mac_key, b"crawlutron-cookie-kid", hashlib.sha256).digest()[:_COOKIE_KID_LEN]


def _parse_cookie_map(blob: bytes | str) -> dict[str, str] | None:
    """One stored-JSON read for both a frame and a legacy row; None when it is not a map."""
    try:
        # Explicit utf-8: a legacy row written with a UTF-16/32 BOM now counts corrupt.
        decoded = parse_stored_json(blob.decode("utf-8") if isinstance(blob, bytes) else blob)
    except (UnicodeDecodeError, ParseRefused, ValueError):
        return None
    if not isinstance(decoded, dict):
        return None
    return {str(k): str(v) for k, v in decoded.items()}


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
        on_refused_write: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(db_path)
        self._max_hosts = max(1, int(max_hosts))
        self._max_slot_bytes = max(2, int(max_slot_bytes))
        self._encryption_key = encryption_key
        #: Fires once per refused write so an operator surface (the metrics gauge)
        #: sees the loss without polling this object. Never load-bearing: None is silent.
        self._on_refused_write = on_refused_write
        self.last_load_bounded = False
        self.rejected_reads: dict[str, int] = {reason: 0 for reason in _REJECTION_REASONS}
        self.last_read_rejection: str | None = None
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
        nonce = os.urandom(_COOKIE_NONCE_LEN)
        plaintext = payload.encode("utf-8")
        keystream = self._keystream(enc_key, nonce, len(plaintext))
        ciphertext = bytes(a ^ b for a, b in zip(plaintext, keystream, strict=True))
        kid = _kid_for(mac_key)
        tag = hmac.new(mac_key, _COOKIE_VERSION + kid + nonce + ciphertext, hashlib.sha256).digest()
        frame = _COOKIE_VERSION + kid + nonce + tag + ciphertext
        return base64.b64encode(frame).decode("ascii")

    def _encrypt_slot(self, slot: Mapping[str, str]) -> str | None:
        """Encrypt one bounded slot, or count a refusal and return None.

        An unconfigured key must cost the cookie, never the request or the boot;
        the first refusal warns, every refusal increments ``refused_writes``.
        """
        try:
            return self._encrypt(dump_json(bound_slot(dict(slot), self._max_slot_bytes)))
        except CookiePersistenceRefused as refusal:
            self.refused_writes += 1
            self.last_refusal = refusal
            on_refused = self._on_refused_write
            if on_refused is not None:
                on_refused()
            if not self._refusal_logged:
                self._refusal_logged = True
                _logger.warning("cookie persistence refused: %s", refusal)
            return None

    def _note_rejection(self, reason: str) -> None:
        """Count one refused read and name it; a silent ``{}`` is what hid a rotation."""
        self.rejected_reads[reason] += 1
        self.last_read_rejection = reason

    def _decode_legacy(self, payload: str, *, note: bool = True) -> dict[str, str]:
        """A pre-encryption plaintext row: readable only while a key can re-seal it."""
        parsed = _parse_cookie_map(payload)
        if parsed is None:
            if note:
                self._note_rejection(_REASON_CORRUPT)
            return {}
        if note:
            self._note_rejection(_REASON_LEGACY)
        return parsed if self._mac_key is not None else {}

    def _decode(self, payload: str, *, note: bool = True) -> dict[str, str]:
        """Decode one stored slot, naming why it yielded nothing when it does.

        The version byte is authenticated inside the tag, never compared before
        it: a foreign layout can only fail the MAC, and that reads ``corrupt``.
        """
        text = payload.lstrip()
        if text.startswith("{"):
            return self._decode_legacy(text, note=note)
        try:
            frame = base64.b64decode(text, validate=True)
        except ValueError:
            if note:
                self._note_rejection(_REASON_CORRUPT)
            return {}
        if len(frame) < _COOKIE_HEADER_LEN:
            if note:
                self._note_rejection(_REASON_CORRUPT)
            return {}
        version = frame[0:1]
        kid = frame[1 : 1 + _COOKIE_KID_LEN]
        cut = 1 + _COOKIE_KID_LEN
        nonce = frame[cut : cut + _COOKIE_NONCE_LEN]
        tag_start = cut + _COOKIE_NONCE_LEN
        tag = frame[tag_start : tag_start + _COOKIE_TAG_LEN]
        ciphertext = frame[tag_start + _COOKIE_TAG_LEN :]
        enc_key = self._enc_key
        mac_key = self._mac_key
        if enc_key is None or mac_key is None:
            if note:
                self._note_rejection(_REASON_NO_KEY)
            return {}
        if not hmac.compare_digest(kid, _kid_for(mac_key)):
            if note:
                self._note_rejection(_REASON_WRONG_KEY)
            return {}
        expected = hmac.new(mac_key, version + kid + nonce + ciphertext, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, tag):
            if note:
                self._note_rejection(_REASON_TAMPERED if version == _COOKIE_VERSION else _REASON_CORRUPT)
            return {}
        keystream = self._keystream(enc_key, nonce, len(ciphertext))
        plaintext = bytes(a ^ b for a, b in zip(ciphertext, keystream, strict=True))
        parsed = _parse_cookie_map(plaintext)
        if parsed is None:
            if note:
                self._note_rejection(_REASON_CORRUPT)
            return {}
        return parsed

    def migrate_legacy_slots(self) -> int:
        """Re-seal every plaintext slot once; returns how many were rewritten.

        Run at boot, never on a read: the read path must not write. A second call
        finds nothing to do, so a restart cannot churn the table.
        """
        if self._mac_key is None:
            return 0
        with self._lock:
            with txn_read(self._conn, owner="coordination_cookies.legacy_scan"):
                rows = self._conn.execute(
                    "SELECT namespace, host, payload FROM coordination_cookies"
                ).fetchall()
            legacy = [
                (str(ns), str(host), str(payload))
                for ns, host, payload in rows
                if str(payload).lstrip().startswith("{")
            ]
            if not legacy:
                return 0
            migrated = 0
            with txn_write(self._conn, owner="coordination_cookies.legacy_migrate"):
                for namespace, host, payload in legacy:
                    contents = self._decode_legacy(payload)
                    frame = self._encrypt_slot(contents) if contents else None
                    if frame is None:
                        continue
                    self._upsert_slot(namespace, host, frame, time.time())
                    migrated += 1
        return migrated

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

    def retain(self, namespace: str, host: str, keep: Callable[[str, str], bool]) -> int:
        """Drop rejected entries inside one transaction, so a concurrent merge cannot be lost."""
        key = (namespace or "", host)
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.retain"):
                row = self._conn.execute(
                    "SELECT payload FROM coordination_cookies WHERE namespace = ? AND host = ?", key
                ).fetchone()
                if row is None:
                    return 0
                kept = {
                    name: payload for name, payload in self._decode(row[0]).items() if keep(name, payload)
                }
                payload = self._encrypt_slot(kept)
                if payload is None:
                    return len(kept)
                self._upsert_slot(key[0], key[1], payload, time.time())
                return len(kept)

    def has_cookies(self) -> bool:
        """Whether any stored slot holds at least one cookie.

        A row outlives the prune that empties it, so the answer is the decoded
        payload, never the row count. Decoding here records no read rejection.
        """
        with self._lock:
            with txn_read(self._conn, owner="coordination_cookies.has_cookies"):
                for (payload,) in self._conn.execute("SELECT payload FROM coordination_cookies"):
                    if self._decode(str(payload), note=False):
                        return True
        return False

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
