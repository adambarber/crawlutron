"""The watch store's webhook targets: sealed at rest, bound to their row.

A delivery URL is a bearer credential, so it is stored as ciphertext and one
boot pass seals the plaintext era: after it, plaintext is refused by name.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from functools import partial

from crawlutron.storage import at_rest
from crawlutron.storage.at_rest import (
    CORRUPT,
    LEGACY,
    NO_KEY,
    REASONS,
    SEALED,
    EraSeal,
    SecretBox,
    context_aad,
)
from crawlutron.storage.safe_db import in_txn

__all__ = ["WebhookTargetRefused", "WebhookTargetVault"]

_logger = logging.getLogger(__name__)

# The one-time seal: a row here means this store's plaintext webhook era is over.
_SEAL_READ_SQL = "SELECT sealed_at FROM watch_seal LIMIT 1"
_SEAL_WRITE_SQL = "UPDATE watch_seal SET sealed_at = ? WHERE sealed_at IS NULL"

# The KDF salt: a distinct purpose from the cookie jar, so one master key never
# derives the same subkeys for two stores.
_PURPOSE = b"crawlutron-watch-webhook-v1"


class WebhookTargetRefused(Exception):
    """A webhook target cannot be encrypted at rest, so the registration is refused."""


class WebhookTargetVault:
    """Seal, open and retire the webhook targets of one watches store.

    Created by the store with its connection and its process lock; every method
    here assumes the caller's statement is already serialized by that lock.
    """

    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock, encryption_key: str) -> None:
        self._conn = conn
        self._lock = lock
        self._box = SecretBox(encryption_key, purpose=_PURPOSE) if encryption_key else None
        self.last_read_rejection: str | None = None
        self.rejected_reads: dict[str, int] = {reason: 0 for reason in REASONS}
        self._rejection_logged = False
        # The seal this process acts on: set by the migration, never read per row. The
        # stored seal keeps that migration one-shot across processes and restarts.
        self._seal = EraSeal(conn, lock, read_sql=_SEAL_READ_SQL, write_sql=_SEAL_WRITE_SQL)

    def _webhook_aad(self, watch_id: str) -> bytes:
        """The row's own identity, authenticated: a target moved to another watch fails the MAC."""
        return context_aad("watches.webhook_url", watch_id)

    def _withheld_by_seal(self, watch_id: str) -> bool:
        """Whether the seal withholds one target; the reason is noted when it does."""
        if not self._seal.withholds_legacy(self._holds_encrypted_target):
            return False
        self._note(watch_id, SEALED)
        return True

    def _holds_encrypted_target(self) -> bool:
        """Whether any stored target is ciphertext beyond the pre-binding era."""
        rows = self._seal.rows(
            "SELECT watch_id, webhook_url FROM watches WHERE webhook_url IS NOT NULL",
            owner="watch_webhook_vault.evidence",
        )
        box = self._box
        for watch_id, webhook_url in rows:
            text = str(webhook_url)
            if text.lstrip().startswith(("http://", "https://")):
                continue
            if box is None:
                return True
            opened = box.unseal(text, aad=self._webhook_aad(str(watch_id)))
            if opened.reason != at_rest.UNBOUND:
                return True
        return False

    def _note(self, watch_id: str, reason: str, *, withheld: bool = True) -> None:
        """Name one target's read outcome; a withheld value also warns once per store."""
        self.last_read_rejection = reason
        self.rejected_reads[reason] += 1
        if withheld and not self._rejection_logged:
            self._rejection_logged = True
            _logger.warning("watch_webhook_unreadable: reason=%s watch_id=%s", reason, watch_id)

    def seal(self, watch_id: str, webhook_url: str | None) -> str | None:
        """The stored form of one target: encrypted, never verbatim.

        A keyless store refuses by name rather than writing the credential in
        the clear -- the same rule the cookie jar follows for session state.
        """
        if webhook_url is None:
            return None
        box = self._box
        if box is None:
            raise WebhookTargetRefused(
                "webhook persistence requires CRAWLUTRON_COOKIE_ENCRYPTION_KEY:"
                " the delivery URL is a credential and is never stored verbatim"
            )
        return box.seal(webhook_url, aad=self._webhook_aad(watch_id))

    def unseal(self, watch_id: str, stored: object) -> str | None:
        """The delivery URL for one row, or None with a named rejection when it is unreadable."""
        if stored is None:
            return None
        text = str(stored)
        if text.lstrip().startswith(("http://", "https://")):
            # A pre-encryption row holds the admitted URL itself: usable only while
            # the plaintext era is still open.
            if self._withheld_by_seal(watch_id):
                return None
            self._note(watch_id, LEGACY, withheld=False)
            return text
        box = self._box
        if box is None:
            self._note(watch_id, NO_KEY)
            return None
        opened = box.unseal(text, aad=self._webhook_aad(watch_id))
        if opened.value is None:
            self._note(watch_id, opened.reason or CORRUPT)
            return None
        if opened.reason is not None:
            # A frame from before the context binding: one more pre-seal shape.
            if self._withheld_by_seal(watch_id):
                return None
            self._note(watch_id, opened.reason, withheld=False)
        return opened.value

    def migrate(self) -> int:
        """Encrypt every plaintext target once, then record the seal; returns how many were rewritten.

        A boot-only pass: the read path never writes.
        """
        box = self._box
        if box is None:
            return 0
        return self._seal.migrate(
            scan_sql="SELECT watch_id, webhook_url FROM watches WHERE webhook_url IS NOT NULL",
            scan_owner="watch_webhook_vault.scan",
            classify=self._pre_seal_target,
            rewrite=partial(self._rewrite_pre_seal_target, box),
        )

    def _pre_seal_target(self, row: tuple[object, ...]) -> tuple[str, str] | None:
        """One scanned target: what the pass must re-seal, or None when it needs none."""
        watch_id, webhook_url = str(row[0]), str(row[1])
        if webhook_url.lstrip().startswith(("http://", "https://")):
            return (watch_id, webhook_url)
        return None

    def _rewrite_pre_seal_target(
        self, box: SecretBox, conn: sqlite3.Connection, candidate: tuple[str, str]
    ) -> None:
        """Re-seal one target inside the pass's write transaction."""
        watch_id, stored = candidate
        sealed = box.seal(stored, aad=self._webhook_aad(watch_id))
        with in_txn(conn):
            conn.execute("UPDATE watches SET webhook_url = ? WHERE watch_id = ?", (sealed, watch_id))
