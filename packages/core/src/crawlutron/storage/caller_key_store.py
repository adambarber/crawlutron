"""Inbound caller keys: the persisted secrets callers crawl as.

The secret is shown once at issuance and never stored; verification hashes what
the caller presents and compares digests only, one primary-key lookup."""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
import time
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from crawlutron.models.caller_key import CallerKey
from crawlutron.models.issued_key import IssuedKey
from crawlutron.safety.bounded_ttl import BoundedTTLCache
from crawlutron.storage.coordination_store import CoordinationStore, atwin
from crawlutron.storage.migrations.manifest import StoreSchema

# Safe-db door: txn_read/txn_write guard every SQLite read/write.
from crawlutron.storage.safe_db import txn_read, txn_write

#: The audit write is best-effort: a failing trail must not take the key door
#: down or orphan a fresh secret (fail-open, per the auth posture).
_logger = logging.getLogger(__name__)

_KEY_ID_BYTES = 8
_SECRET_BODY_BYTES = 32
_SALT_BYTES = 16

# PBKDF2-SHA256 at 210k: the documented accelerated-hardware floor keeps lookup
# sub-20ms at the request door; measure before raising.
PBKDF2_ITERATIONS = 210_000

#: Grace window in seconds: a rotated-away key still verifies against the
#: previous slot while now - previous_rotated_at <= GRACE_WINDOW_SECONDS.
GRACE_WINDOW_SECONDS = 300.0

#: Cap on proven-body entries per store instance (bounded-structure law).
_PROVEN_BODY_CACHE_MAX = 256
#: TTL for a cached body proof, equal to the grace window so a cached proof
#: cannot outlive the rotation grace period.
_PROVEN_BODY_TTL_SECONDS = GRACE_WINDOW_SECONDS

# PBKDF2 derivations per verify_key call, hit or miss: one for current, plus
# one more for previous inside the grace window (at most two total, locked).
pbkdf2_calls = 0
_pbkdf2_calls_lock = threading.Lock()


def _hash_secret(secret: str, salt: bytes) -> str:
    global pbkdf2_calls
    with _pbkdf2_calls_lock:
        pbkdf2_calls += 1
    return hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, PBKDF2_ITERATIONS).hex()


def _store_hash(secret: str) -> str:
    """``salt$hash`` for a fresh key: the salt rides the column so verification
    needs no schema change, and the UNIQUE index keeps holding one row per key."""
    salt = secrets.token_bytes(_SALT_BYTES)
    return f"{salt.hex()}${_hash_secret(secret, salt)}"


def _generate_secret(key_id: str) -> tuple[str, str]:
    """One generation door: the full secret and its hashed body for ``key_id``."""
    body = secrets.token_urlsafe(_SECRET_BODY_BYTES)
    return f"ck_{key_id[len('key_') :]}.{body}", body


def _stored_quota(value: object) -> int | None:
    """A stored quota is a non-negative int; a bool, a non-int, or a negative is
    corruption that refuses the whole row -- widening it to 0 would be the most
    permissive value, exactly what this ticket forbids.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _require_quota(value: object) -> int:
    """A quota is a non-negative int; a bool or any other value is refused, never coerced."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("key quotas must be ints, zero (unbounded) or positive")
    if value < 0:
        raise ValueError("key quotas must be zero (unbounded) or positive")
    return value


def _record_from_row(row: tuple) -> CallerKey | None:
    """One key record from its selected columns, or None when the row cannot
    build one -- the auth edge refuses a corrupt row instead of raising.
    """
    (
        key_id,
        label,
        key_hash,
        max_pages,
        max_concurrency,
        created_at,
        previous_hash,
        previous_rotated_at,
    ) = row
    pages = _stored_quota(max_pages)
    concurrency = _stored_quota(max_concurrency)
    if pages is None or concurrency is None:
        return None
    try:
        return CallerKey(
            key_id=key_id,
            label=label,
            key_hash=key_hash,
            max_pages=pages,
            max_concurrency=concurrency,
            created_at=created_at,
            previous_hash=previous_hash or "",
            previous_rotated_at=previous_rotated_at or 0.0,
        )
    except ValidationError:
        return None


_DUMMY_SALT = b"crawlutron-dummy-salt"
_DUMMY_VERIFIER = f"{_DUMMY_SALT.hex()}${_hash_secret('', _DUMMY_SALT)}"


def _stored_salt_and_digest(stored: str | None) -> tuple[bytes, str] | None:
    """Split a stored ``salt$hash`` into (salt, digest); None when malformed."""
    if not isinstance(stored, str):
        return None
    parts = stored.split("$", 1)
    if len(parts) != 2:
        return None
    salt_hex, digest_hex = parts
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return None
    if not digest_hex.isascii():
        return None
    return salt, digest_hex


def _secret_id_and_body(secret: str) -> tuple[str, str] | None:
    """Split a ``ck_<id-hex>.<body>`` secret into (key_id, body), or None."""
    dot = secret.find(".")
    if dot < 0 or not secret.startswith("ck_") or "." in secret[dot + 1 :]:
        return None
    id_hex = secret[3:dot]
    if len(id_hex) != 2 * _KEY_ID_BYTES:
        return None
    try:
        bytes.fromhex(id_hex)
    except ValueError:
        return None
    body = secret[dot + 1 :]
    # #927: an empty body (``ck_<id>.``) would set a hash-of-empty credential;
    # the secret must carry a non-empty body to be an adversarial choice.
    if not body:
        return None
    return f"key_{id_hex}", body


def _body_proof(body: str) -> str:
    """The cheap per-request proof of a presented body: one SHA-256 hex digest."""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _proof_matches(proof: str | None, body: str) -> bool:
    """The one constant-time proof compare; a missing proof never matches."""
    if proof is None:
        return False
    return secrets.compare_digest(proof.encode("ascii"), _body_proof(body).encode("ascii"))


class _AuditSink(Protocol):
    """The one operation this store needs from an attached audit trail."""

    def record_event(self, *, actor: str, action: str, target_key_id: str | None, outcome: str) -> None: ...


class CallerKeyStore(CoordinationStore):
    """SQLite-backed store of inbound caller key records keyed by key id.

    With an audit sink attached, every mint, list, and revoke appends one
    structured row -- the single write site per admin action (#697).
    """

    schema = StoreSchema.CALLER_KEYS

    def __init__(self, db_path: str | Path) -> None:
        super().__init__(db_path)
        self._audit: _AuditSink | None = None
        self._proven_bodies: BoundedTTLCache[str, tuple[str, str]] = BoundedTTLCache(
            max_entries=_PROVEN_BODY_CACHE_MAX, ttl=_PROVEN_BODY_TTL_SECONDS
        )

    def attach_audit(self, audit: _AuditSink) -> None:
        """Wire the audit sink; a store without one stays unrecorded (tests).
        Production wiring always attaches, so an omission is visible at review.
        """
        self._audit = audit

    def _commit_and_audit(self, action: str, key_id: str, outcome: str = "granted") -> None:
        """Record one admin audit row for a write that already committed.

        The write itself is wrapped in ``txn_write`` by the caller; this only
        appends the durable audit row on the audit store's own connection.
        """
        if self._audit is not None:
            try:
                self._audit.record_event(actor="admin", action=action, target_key_id=key_id, outcome=outcome)
            except Exception:
                _logger.warning("admin_audit_write_failed", extra={"action": action, "key_id": key_id})

    def issue_key(self, label: str, *, max_pages: int = 0, max_concurrency: int = 0) -> IssuedKey:
        """Mint a key for ``label``; the secret is returned once, never stored."""
        name = label.strip()
        if not name or len(name) > 128:
            raise ValueError("key label must be 1..128 characters")
        pages = _require_quota(max_pages)
        concurrency = _require_quota(max_concurrency)
        key_id = f"key_{secrets.token_hex(_KEY_ID_BYTES)}"
        secret, body = _generate_secret(key_id)
        # wall: persisted row stamps anchor to wall so they survive restarts.
        created_at = time.time()
        with self._lock:
            with txn_write(self._conn, owner="caller_key_store.issue_key"):
                self._conn.execute(
                    "INSERT INTO caller_keys (key_id, label, key_hash, max_pages, max_concurrency,"
                    " created_at, previous_hash, previous_rotated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (key_id, name, _store_hash(body), pages, concurrency, created_at, None, None),
                )
        self._commit_and_audit("key_mint", key_id)
        return IssuedKey(
            key_id=key_id, label=name, secret=secret, max_pages=pages, max_concurrency=concurrency
        )

    def _reread_row(self, key_id: str | None) -> tuple | None:
        """The current row for ``key_id`` under the lock, for post-derive re-checks."""
        if key_id is None:
            return None
        with self._lock:
            with txn_read(self._conn, owner="caller_key_store._reread_row"):
                return self._conn.execute(
                    "SELECT key_id, label, key_hash, max_pages, max_concurrency,"
                    " created_at, previous_hash, previous_rotated_at"
                    " FROM caller_keys WHERE key_id = ?",
                    (key_id,),
                ).fetchone()

    def verify_key(self, secret: str) -> CallerKey | None:
        """The record for ``secret``, or None when it names no live key.

        A corrupted stored ``salt$hash`` fails closed: None, never a raise."""
        parsed = _secret_id_and_body(secret)
        key_id = parsed[0] if parsed is not None else None
        body = parsed[1] if parsed is not None else ""
        row = self._reread_row(key_id)
        # A proven body is the cheap door: valid only for this row's exact hash.
        if row is not None and self._body_proof_holds(key_id, row[2], body):
            return _record_from_row(row)
        # Current first: one PBKDF2; on a miss, ``previous`` inside the grace
        # window gets one more -- at most two derivations, body-independent timing.
        stored = row[2] if row is not None else _DUMMY_VERIFIER
        parsed_stored = _stored_salt_and_digest(stored)
        salt = parsed_stored[0] if parsed_stored is not None else _DUMMY_SALT
        digest_hex = parsed_stored[1] if parsed_stored is not None else ""
        computed = _hash_secret(body, salt)
        if row is not None:
            # Re-read under the lock: the row may have been revoked or rotated
            # while the derivation ran; the post-derive row decides.
            row = self._reread_row(key_id)
        if row is not None and secrets.compare_digest(computed, digest_hex):
            # Cache the cheap body proof against the hash it just matched; a proof
            # never satisfies a different hash, so grace never records one.
            self._record_body_proof(key_id, body, stored)
            return _record_from_row(row)
        if row is not None and row[6] and row[7] is not None and time.time() - row[7] <= GRACE_WINDOW_SECONDS:
            parsed_previous = _stored_salt_and_digest(row[6])
            previous_salt = parsed_previous[0] if parsed_previous is not None else _DUMMY_SALT
            previous_digest = parsed_previous[1] if parsed_previous is not None else ""
            computed = _hash_secret(body, previous_salt)
            if secrets.compare_digest(computed, previous_digest):
                return _record_from_row(row)
        return None

    def _body_proof_holds(self, key_id: str | None, verified_hash: str, body: str) -> bool:
        """Whether a recorded proof matches ``body`` AND the row's current hash.

        The hash binding is the safety mechanism: a proof outlives neither a rotation
        nor a revocation, in this instance or any sibling store on the same database.
        """
        if key_id is None or not body:
            return False
        entry = self._proven_bodies.get(key_id)
        if entry is None or entry[0] != verified_hash:
            return False
        return _proof_matches(entry[1], body)

    def _record_body_proof(self, key_id: str | None, body: str, verified_hash: str) -> None:
        """Cache a body proof only if the row still carries the verified hash.

        Closes the verify-vs-rotate race: a rotation between derivation and the
        cache write makes the re-read mismatch, so no stale proof is cached.
        """
        if key_id is None:
            return
        with self._lock:
            row = self._reread_row(key_id)
            if row is None or row[2] != verified_hash:
                return
            self._proven_bodies.put(key_id, (verified_hash, _body_proof(body)))

    def list_keys(self) -> list[CallerKey]:
        """Every live key record, oldest first; a row that cannot build one is
        skipped with a warning rather than 500ing the whole inventory.
        """
        with self._lock:
            with txn_read(self._conn, owner="caller_key_store.list_keys"):
                rows = self._conn.execute(
                    "SELECT key_id, label, key_hash, max_pages, max_concurrency,"
                    " created_at, previous_hash, previous_rotated_at"
                    " FROM caller_keys ORDER BY created_at ASC"
                ).fetchall()
        if self._audit is not None:
            self._audit.record_event(actor="admin", action="key_list", target_key_id=None, outcome="granted")
        records: list[CallerKey] = []
        for row in rows:
            record = _record_from_row(row)
            if record is None:
                _logger.warning("caller_key_row_skipped", extra={"key_id": row[0]})
                continue
            records.append(record)
        return records

    def revoke_key(self, key_id: str) -> bool:
        """Drop ``key_id``; True iff a live key went away."""
        with self._lock:
            with txn_write(self._conn, owner="caller_key_store.revoke_key"):
                cur = self._conn.execute("DELETE FROM caller_keys WHERE key_id = ?", (key_id,))
                self._proven_bodies.discard(key_id)
        self._commit_and_audit("key_revoke", key_id, outcome="granted" if cur.rowcount > 0 else "refused")
        return cur.rowcount > 0

    def rotate_key(self, key_id: str) -> str | None:
        """Generate and install a fresh secret; return it once, or None if absent."""
        secret, body = _generate_secret(key_id)
        now = time.time()
        with self._lock:
            with txn_write(self._conn, owner="caller_key_store.rotate_key"):
                cur = self._conn.execute(
                    "UPDATE caller_keys SET key_hash = ?, previous_hash = key_hash,"
                    " previous_rotated_at = ? WHERE key_id = ?",
                    (_store_hash(body), now, key_id),
                )
                self._proven_bodies.discard(key_id)
        granted = cur.rowcount > 0
        self._commit_and_audit("key_rotate", key_id, outcome="granted" if granted else "refused")
        return secret if granted else None

    def get_for_id(self, key_id: str) -> CallerKey | None:
        """The record for ``key_id``, or None when no live key has that id; the
        watch sweep uses it to meter an owner's check against their concurrency.
        """
        with self._lock:
            with txn_read(self._conn, owner="caller_key_store.get_for_id"):
                row = self._conn.execute(
                    "SELECT key_id, label, key_hash, max_pages, max_concurrency,"
                    " created_at, previous_hash, previous_rotated_at"
                    " FROM caller_keys WHERE key_id = ?",
                    (key_id,),
                ).fetchone()
        return None if row is None else _record_from_row(row)

    def caller_key_shaped(self, presented: str) -> bool:
        """Whether ``presented`` has the caller-key secret shape ``ck_<id>.<body>``."""
        return _secret_id_and_body(presented) is not None

    def key_body_proven(self, presented: str) -> bool:
        """Whether ``presented`` names a live key whose body matches its proof.

        Presence alone never proves: the proof is bound to the row's current hash, so
        revocation and every rotation refuse it. Returns False on any miss.
        """
        parsed = _secret_id_and_body(presented)
        if parsed is None:
            return False
        key_id, body = parsed
        row = self._reread_row(key_id)
        if row is None or not self._body_proof_holds(key_id, row[2], body):
            return False
        # A row ``verify_key`` now refuses must not still prove: the cheap door is
        # the same admission as the derivation door, never a wider one.
        return _record_from_row(row) is not None

    def exists_key(self, key_id: str) -> bool:
        """Whether a live key row for ``key_id`` exists, without materializing it.

        A PK lookup: the sweeper uses it to deactivate a watch whose owner key was
        revoked instead of letting a dead owner issue checks forever.
        """
        with self._lock:
            with txn_read(self._conn, owner="caller_key_store.exists_key"):
                row = self._conn.execute("SELECT 1 FROM caller_keys WHERE key_id = ?", (key_id,)).fetchone()
        return row is not None

    aissue_key = atwin(issue_key)
    akey_body_proven = atwin(key_body_proven)
    averify_key = atwin(verify_key)
    alist_keys = atwin(list_keys)
    arevoke_key = atwin(revoke_key)
    aexists_key = atwin(exists_key)
    aget_for_id = atwin(get_for_id)
    arotate_key = atwin(rotate_key)
