"""Cross-process shared cookie storage.

``merge`` unions cookie slots in one transaction; ``touched_at`` drives LRU eviction.
Payloads encrypt at rest with a configured key; without one, writes refuse to persist.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from crawlutron.safety.json_safe import ParseRefused, dump_json, parse_stored_json
from crawlutron.storage.at_rest import (
    CORRUPT,
    LEGACY,
    NO_KEY,
    REASONS,
    SEALED,
    UNBOUND,
    EraSeal,
    SecretBox,
    context_aad,
)
from crawlutron.storage.coordination_store import CoordinationStore
from crawlutron.storage.migrations.manifest import StoreSchema
from crawlutron.storage.safe_db import in_txn, txn_read, txn_write
from crawlutron.transport.cookie_store import DEFAULT_MAX_SLOT_BYTES, bound_slot

__all__ = ["CookiePersistenceRefused", "DEFAULT_MAX_HOSTS_PER_NAMESPACE", "SharedCookieStore"]

_logger = logging.getLogger(__name__)

DEFAULT_MAX_HOSTS_PER_NAMESPACE = 1024

# The cookie store's original salt, kept verbatim so frames from before the
# context binding derive the same keys and stay readable until they are re-sealed.
_COOKIE_PURPOSE = b"crawlutron-cookie-v1"

# The one-time seal: a row here means this store's plaintext era is over.
_SEAL_READ_SQL = "SELECT sealed_at FROM cookie_seal LIMIT 1"
_SEAL_WRITE_SQL = "UPDATE cookie_seal SET sealed_at = ? WHERE sealed_at IS NULL"

# Why a stored slot yielded no cookies. Counted per reason so a key rotation shows up
# as `wrong_key` (and a flipped bit as `tampered`) instead of one silent empty jar.
_REJECTION_REASONS: tuple[str, ...] = REASONS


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
        self._box = SecretBox(encryption_key, purpose=_COOKIE_PURPOSE) if encryption_key else None
        # The seal this process acts on: set by the migration, never read per row. The
        # stored seal keeps that migration one-shot across processes and restarts.
        self._seal = EraSeal(self._conn, self._lock, read_sql=_SEAL_READ_SQL, write_sql=_SEAL_WRITE_SQL)

    def _slot_aad(self, namespace: str, host: str) -> bytes:
        """The row's own context, authenticated: a payload moved to another slot fails the MAC."""
        return context_aad("coordination_cookies", namespace or "", host)

    def _encrypt(self, payload: str, *, aad: bytes) -> str:
        """Encrypt one serialized slot; raises when no key is configured."""
        box = self._box
        if box is None:
            raise CookiePersistenceRefused("cookie persistence requires a configured encryption key")
        return box.seal(payload, aad=aad)

    def _encrypt_slot(self, slot: Mapping[str, str], *, aad: bytes) -> str | None:
        """Encrypt one bounded slot, or count a refusal and return None.

        An unconfigured key must cost the cookie, never the request or the boot;
        the first refusal warns, every refusal increments ``refused_writes``.
        """
        try:
            return self._encrypt(dump_json(bound_slot(dict(slot), self._max_slot_bytes)), aad=aad)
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

    def _sealed_out(self, note: bool) -> bool:
        """Whether the seal withholds this row; the reason is noted when it does."""
        if not self._seal.withholds_legacy(self._holds_encrypted_slot):
            return False
        if note:
            self._note_rejection(SEALED)
        return True

    def _holds_encrypted_slot(self) -> bool:
        """Whether any stored slot is ciphertext beyond the pre-binding era."""
        rows = self._seal.rows(
            "SELECT namespace, host, payload FROM coordination_cookies",
            owner="coordination_cookies.evidence",
        )
        box = self._box
        for namespace, host, payload in rows:
            text = str(payload)
            if text.lstrip().startswith("{"):
                continue
            if box is None:
                return True
            opened = box.unseal(text, aad=self._slot_aad(str(namespace), str(host)))
            if opened.reason != UNBOUND:
                return True
        return False

    def _note_rejection(self, reason: str) -> None:
        """Count one refused read and name it; a silent ``{}`` is what hid a rotation."""
        self.rejected_reads[reason] += 1
        self.last_read_rejection = reason

    def _corrupt(self, note: bool) -> dict[str, str]:
        """Name one corrupt read when noted and yield no cookies."""
        if note:
            self._note_rejection(CORRUPT)
        return {}

    def _decode_legacy(self, payload: str, *, note: bool = True) -> dict[str, str]:
        """A pre-encryption row: readable only before the seal, and only while a key can re-seal it."""
        parsed = _parse_cookie_map(payload)
        if parsed is None:
            return self._corrupt(note)
        if self._sealed_out(note):
            return {}
        if note:
            self._note_rejection(LEGACY)
        return parsed if self._box is not None else {}

    def _decode(self, payload: str, *, aad: bytes, note: bool = True) -> dict[str, str]:
        """Decode one stored slot, naming why it yielded nothing when it does.

        The version byte is authenticated inside the tag, never compared before
        it: a foreign layout can only fail the MAC, and that reads ``corrupt``.
        """
        raw: object = payload
        if not isinstance(raw, str):
            return self._corrupt(note)
        text = raw.lstrip()
        if text.startswith("{"):
            return self._decode_legacy(text, note=note)
        box = self._box
        if box is None:
            if note:
                self._note_rejection(NO_KEY)
            return {}
        opened = box.unseal(text, aad=aad)
        if opened.value is None:
            if note:
                self._note_rejection(opened.reason or CORRUPT)
            return {}
        if opened.reason is not None and self._sealed_out(note):
            # A frame from before the context binding: one more pre-seal shape.
            return {}
        if opened.reason is not None and note:
            self._note_rejection(opened.reason)
        parsed = _parse_cookie_map(opened.value)
        if parsed is None:
            return self._corrupt(note)
        return parsed

    def _pre_seal_contents(self, namespace: str, host: str, payload: str) -> dict[str, str] | None:
        """A row's cookies when it is from the pre-seal era (plaintext or pre-binding frame)."""
        if payload.lstrip().startswith("{"):
            return _parse_cookie_map(payload)
        box = self._box
        if box is None:
            return None
        opened = box.unseal(payload, aad=self._slot_aad(namespace, host))
        if opened.reason != UNBOUND or opened.value is None:
            return None
        return _parse_cookie_map(opened.value)

    def migrate_legacy_slots(self) -> int:
        """Re-seal every pre-seal slot once, then record the seal; returns how many were rewritten.

        Run at boot, never on a read: the read path must not write.
        """
        box = self._box
        if box is None:
            return 0
        return self._seal.migrate(
            scan_sql="SELECT namespace, host, payload FROM coordination_cookies",
            scan_owner="coordination_cookies.legacy_scan",
            classify=self._pre_seal_row,
            rewrite=self._rewrite_pre_seal_slot,
        )

    def _pre_seal_row(self, row: tuple[object, ...]) -> tuple[str, str, dict[str, str]] | None:
        """One scanned slot: what the pass must re-seal, or None when it needs none."""
        namespace, host, payload = row
        slot, slot_host = str(namespace), str(host)
        contents = self._pre_seal_contents(slot, slot_host, str(payload))
        return None if contents is None else (slot, slot_host, contents)

    def _rewrite_pre_seal_slot(
        self, _conn: sqlite3.Connection, candidate: tuple[str, str, dict[str, str]]
    ) -> None:
        """Re-seal one slot inside the pass's write transaction; a refused key re-seals nothing."""
        slot, slot_host, contents = candidate
        frame = self._encrypt_slot(contents, aad=self._slot_aad(slot, slot_host))
        if frame is not None:
            self._upsert_slot(slot, slot_host, frame, time.time())

    def load(self, namespace: str, host: str) -> dict[str, str]:
        """Return the cookies for one slot under self._lock.

        The returned slot is bounded to ``self._max_slot_bytes`` like every write;
        if bounding dropped entries, ``last_load_bounded`` is set.
        """
        slot = namespace or ""
        with self._lock:
            with txn_read(self._conn, owner="coordination_cookies.load"):
                row = self._conn.execute(
                    "SELECT payload FROM coordination_cookies WHERE namespace = ? AND host = ?",
                    (slot, host),
                ).fetchone()
        if row is None:
            self.last_load_bounded = False
            return {}
        decoded = self._decode(row[0], aad=self._slot_aad(slot, host))
        bounded = bound_slot(decoded, self._max_slot_bytes)
        self.last_load_bounded = len(bounded) != len(decoded)
        return bounded

    def merge(self, namespace: str, host: str, cookies: Mapping[str, str]) -> None:
        """Union ``cookies`` into the slot, then evict past the per-namespace cap.

        Lock order: store lock (``self._lock``) first, then ``BEGIN IMMEDIATE``
        on the shared connection -- never the reverse (one RLock per db file).
        """
        key = (namespace or "", host)
        aad = self._slot_aad(*key)
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.merge"):
                row = self._conn.execute(
                    "SELECT payload FROM coordination_cookies WHERE namespace = ? AND host = ?",
                    key,
                ).fetchone()
                existing = self._decode(row[0], aad=aad) if row else {}
                # Updated names move to the tail: the newest write wins the byte budget.
                merged = {name: value for name, value in existing.items() if name not in cookies}
                merged.update(cookies)
                payload = self._encrypt_slot(merged, aad=aad)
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
                aad = self._slot_aad(*key)
                kept = {
                    name: value for name, value in self._decode(row[0], aad=aad).items() if keep(name, value)
                }
                payload = self._encrypt_slot(kept, aad=aad)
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
                for namespace, host, payload in self._conn.execute(
                    "SELECT namespace, host, payload FROM coordination_cookies"
                ):
                    aad = self._slot_aad(str(namespace), str(host))
                    if self._decode(str(payload), aad=aad, note=False):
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

        slot = namespace or ""
        with self._lock:
            with txn_read(self._conn, owner="coordination_cookies.slots_for_namespace"):
                rows = self._conn.execute(
                    "SELECT host, payload FROM coordination_cookies WHERE namespace = ?",
                    (slot,),
                ).fetchall()
        return {
            str(host): self._decode(payload, aad=self._slot_aad(slot, str(host))) for host, payload in rows
        }

    def put(self, namespace: str, host: str, value: Mapping[str, str]) -> None:
        """Replace one slot's payload wholesale (the prune path).

        Scoped to exactly this (namespace, host); only removes records, so a
        prune cannot resurrect a deleted cookie.
        """
        slot = namespace or ""
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.put"):
                payload = self._encrypt_slot(value, aad=self._slot_aad(slot, host))
                if payload is None:
                    return
                self._upsert_slot(slot, host, payload, time.time())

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
