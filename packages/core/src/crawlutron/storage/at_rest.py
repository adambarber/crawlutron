"""The one at-rest cipher: subkeys, HMAC-CTR, encrypt-then-MAC, context-bound.

``purpose`` is the KDF salt and a domain separator, so one master key derives
different subkeys per store and a frame sealed for one never opens in another.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from crawlutron.storage.safe_db import in_txn, read_txn_depth, txn_read, txn_write

_logger = logging.getLogger(__name__)

__all__ = [
    "CORRUPT",
    "EraSeal",
    "LEGACY",
    "NO_KEY",
    "Opened",
    "REASONS",
    "SEALED",
    "SecretBox",
    "TAMPERED",
    "UNBOUND",
    "WRONG_KEY",
    "context_aad",
]

# Why a stored row yielded no secret. Counted per reason so a rotation shows up as
# `wrong_key` and a flipped bit as `tampered` instead of one silent empty value.
LEGACY = "legacy"
CORRUPT = "corrupt"
NO_KEY = "no_key"
WRONG_KEY = "wrong_key"
TAMPERED = "tampered"
UNBOUND = "unbound"
SEALED = "sealed"

#: Every named reason a stored value can be withheld under, in vocabulary order.
REASONS: tuple[str, ...] = (LEGACY, CORRUPT, NO_KEY, WRONG_KEY, TAMPERED, UNBOUND, SEALED)

# Framing: version + key id + nonce + tag + ciphertext, base64 so it survives a TEXT
# column. The version is authenticated inside the tag, never compared before it.
_FRAME_VERSION = b"\x03"
_KID_LEN = 4
_NONCE_LEN = 16
_TAG_LEN = 32
_KEY_LEN = 32
_PBKDF2_ITERATIONS = 100_000
_HEADER_LEN = 1 + _KID_LEN + _NONCE_LEN + _TAG_LEN


def context_aad(kind: str, *parts: str) -> bytes:
    """Associated data for one row: a kind plus length-prefixed parts.

    Length prefixes keep two rows' fields from colliding into one AAD: without
    them ("a", "bc") and ("ab", "c") would authenticate identically.
    """
    framed = bytearray(kind.encode("utf-8"))
    for part in parts:
        raw = part.encode("utf-8")
        framed += len(raw).to_bytes(8, "big") + raw
    return bytes(framed)


@dataclass(frozen=True, slots=True)
class Opened:
    """One open result: the plaintext, or the named reason it was withheld."""

    value: str | None
    reason: str | None


class EraSeal:
    """The one-time seal over a store's plaintext era.

    The seal row is the durable fact that the era is over; ``active`` is this
    process's copy, so a plaintext row arriving afterwards is refused, not read.
    """

    def __init__(
        self, conn: sqlite3.Connection, lock: threading.RLock, *, read_sql: str, write_sql: str
    ) -> None:
        self._conn = conn
        self._lock = lock
        self._read_sql = read_sql
        self._write_sql = write_sql
        self.active = False

    def adopt(self) -> bool:
        """Whether the seal row exists; read once, through the door the context allows."""
        if self.active:
            return True
        with self._lock:
            if self._conn.in_transaction and read_txn_depth() == 0:
                # A write transaction is already open: its snapshot is the read.
                with in_txn(self._conn):
                    row = self._conn.execute(self._read_sql).fetchone()
            else:
                with txn_read(self._conn, owner="era_seal.adopt"):
                    row = self._conn.execute(self._read_sql).fetchone()
        self.active = row is not None
        return self.active

    def record(self) -> bool:
        """Write the seal row unless it exists; True when this call wrote it.

        Called inside the caller's write transaction: the check and the write are
        one serialized step, so a second process cannot re-seal rows past the seal.
        """
        with in_txn(self._conn):
            if self._conn.execute(self._read_sql).fetchone() is not None:
                self.active = True
                return False
            self._conn.execute(self._write_sql, (time.time(),))
            return True

    def refuse_missing_marker(self) -> None:
        """Close the era when encrypted rows exist with no seal: the marker was removed."""
        self.active = True
        _logger.warning("era_seal_missing_under_encrypted_rows: refusing to re-seal the plaintext era")

    def migrate[Row, Candidate](
        self,
        *,
        scan_sql: str,
        scan_owner: str,
        classify: Callable[[Row], tuple[Candidate | None, bool]],
        rewrite: Callable[[sqlite3.Connection, Candidate], None],
    ) -> int:
        """The one seal pass: scan, refuse on encrypted evidence, re-seal, record.

        ``classify`` maps one row to (what to re-seal, whether it is already an
        authenticated frame); a removed marker closes the era instead of re-sealing.
        """
        if self.adopt():
            return 0
        with self._lock:
            with txn_read(self._conn, owner=scan_owner):
                rows = self._conn.execute(scan_sql).fetchall()
            candidates: list[Candidate] = []
            encrypted = False
            for row in rows:
                candidate, sealed = classify(row)
                if candidate is not None:
                    candidates.append(candidate)
                encrypted = encrypted or sealed
            if encrypted:
                self.refuse_missing_marker()
                return 0
            migrated = 0
            with txn_write(self._conn, owner="era_seal.migrate"):
                if not self.record():
                    return 0
                for candidate in candidates:
                    rewrite(self._conn, candidate)
                    migrated += 1
            self.active = True
        return migrated


class SecretBox:
    """Seal and open one store's secrets under a master key and a purpose.

    PBKDF2-HMAC-SHA256 subkeys, an HMAC-SHA256 counter keystream, a fresh nonce per
    seal, and encrypt-then-MAC over the header plus the row's associated data.
    """

    def __init__(self, key: str, *, purpose: bytes) -> None:
        material = hashlib.pbkdf2_hmac(
            "sha256", key.encode("utf-8"), purpose, _PBKDF2_ITERATIONS, dklen=2 * _KEY_LEN
        )
        self._enc_key = material[:_KEY_LEN]
        self._mac_key = material[_KEY_LEN:]

    @property
    def kid(self) -> bytes:
        """Four-byte key identifier: it tells a rotation from a tampered row."""
        return hmac.new(self._mac_key, b"crawlutron-cookie-kid", hashlib.sha256).digest()[:_KID_LEN]

    def _keystream(self, nonce: bytes, length: int) -> bytes:
        """HMAC-SHA256 counter-mode keystream; XOR with the plaintext for encryption."""
        out = bytearray()
        counter = 0
        while len(out) < length:
            out.extend(hmac.new(self._enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest())
            counter += 1
        return bytes(out[:length])

    def _xor(self, nonce: bytes, data: bytes) -> bytes:
        keystream = self._keystream(nonce, len(data))
        return bytes(a ^ b for a, b in zip(data, keystream, strict=True))

    def _tag(self, header: bytes, aad: bytes, ciphertext: bytes) -> bytes:
        framed = len(aad).to_bytes(8, "big") + aad
        return hmac.new(self._mac_key, header + framed + ciphertext, hashlib.sha256).digest()

    def seal(self, plaintext: str, *, aad: bytes) -> str:
        """Encrypt one serialized value for a row identified by ``aad``."""
        nonce = os.urandom(_NONCE_LEN)
        ciphertext = self._xor(nonce, plaintext.encode("utf-8"))
        header = _FRAME_VERSION + self.kid + nonce
        tag = self._tag(header, aad, ciphertext)
        return base64.b64encode(header + tag + ciphertext).decode("ascii")

    def unseal(self, stored: str, *, aad: bytes) -> Opened:
        """Decrypt one stored value, naming why it was withheld when it is.

        A frame from the pre-binding layout opens with reason ``unbound``: the
        caller decides whether its store still tolerates that era.
        """
        try:
            frame = base64.b64decode(stored, validate=True)
        except ValueError:
            return Opened(None, CORRUPT)
        if len(frame) < _HEADER_LEN:
            return Opened(None, CORRUPT)
        version = frame[0:1]
        kid = frame[1 : 1 + _KID_LEN]
        cut = 1 + _KID_LEN
        nonce = frame[cut : cut + _NONCE_LEN]
        tag_start = cut + _NONCE_LEN
        tag = frame[tag_start : tag_start + _TAG_LEN]
        ciphertext = frame[tag_start + _TAG_LEN :]
        if not hmac.compare_digest(kid, self.kid):
            return Opened(None, WRONG_KEY)
        header = version + kid + nonce
        if version == _FRAME_VERSION:
            expected = self._tag(header, aad, ciphertext)
        else:
            expected = hmac.new(self._mac_key, header + ciphertext, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, tag):
            return Opened(None, TAMPERED if version == _FRAME_VERSION else CORRUPT)
        plaintext = self._xor(nonce, ciphertext).decode("utf-8", errors="replace")
        return Opened(plaintext, None if version == _FRAME_VERSION else UNBOUND)
