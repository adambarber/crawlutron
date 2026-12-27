"""Signed provenance receipts: canonical signing, one-entry memo, owner-scoped read."""

from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from crawlutron.config.receipt_keyring import ReceiptKeyring
from crawlutron.models.crawl_pending import CrawlPendingError
from crawlutron.models.json_value import JsonValue
from crawlutron.models.provenance_block import ProvenanceBlock
from crawlutron.models.provenance_receipt import ProvenanceReceipt
from crawlutron.models.receipt_entry import ReceiptEntry
from crawlutron.models.receipt_response import ReceiptResponse
from crawlutron.runtime import process_state
from crawlutron.safety.json_safe import dump_json
from crawlutron.storage.job_store import TERMINAL_STATUSES, JobKind, JobStatus

if TYPE_CHECKING:
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron.storage.job_store import JobStore
    from crawlutron.storage.result_store import CrawlResultStore

_REQUEST_ID_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")
_REQUEST_ID_LEN = 512
_TERMINAL_VALUES = frozenset(status.value for status in TERMINAL_STATUSES)


class ReceiptSigner:
    """Immutable HMAC-SHA256 receipt signer; lock-free for worker-thread shaping."""

    __slots__ = ("_keyring", "_clock")

    def __init__(self, keyring: ReceiptKeyring, *, clock: Callable[[], float] = time.time) -> None:
        """Bind one enabled keyring and the injectable wall clock that stamps issued_at."""
        if not keyring.enabled:
            raise ValueError("receipt signer requires an enabled keyring")
        self._keyring = keyring
        self._clock = clock

    @property
    def active_key_id(self) -> str:
        """The key id new receipts are signed under."""
        return self._keyring.active_key_id

    def __repr__(self) -> str:
        """Name only the non-secret active key id."""
        return f"ReceiptSigner(active_key_id={self.active_key_id!r})"

    def sign_receipt(self, *, receipt_id: str, provenance: ProvenanceBlock) -> ProvenanceReceipt:
        """Sign the frozen canonical payload for one result and return its receipt."""
        key_id = self._keyring.active_key_id
        secret = self._keyring.secret_for(key_id)
        if secret is None:
            raise ValueError("receipt signer active key has no secret")
        issued_at = int(self._clock())
        canonical = _canonical_receipt_bytes(
            receipt_id=receipt_id,
            key_id=key_id,
            issued_at=issued_at,
            provenance=provenance,
        )
        signature = hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
        return ProvenanceReceipt(
            receipt_id=receipt_id,
            key_id=key_id,
            issued_at=issued_at,
            signature=signature,
        )


def _canonical_receipt_bytes(
    *, receipt_id: str, key_id: str, issued_at: int, provenance: ProvenanceBlock
) -> bytes:
    """The frozen canonical JSON bytes: sorted keys, compact separators, ASCII escapes."""
    payload = {
        "receipt_id": receipt_id,
        "key_id": key_id,
        "issued_at": issued_at,
        "provenance": provenance.model_dump(mode="json"),
    }
    return dump_json(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


_SIGNER_MEMO: tuple[tuple[str, str], ReceiptSigner | None] | None = None


def _reset() -> None:
    """Drop the one-entry signer memo."""
    global _SIGNER_MEMO
    _SIGNER_MEMO = None


def _has() -> bool:
    """Whether the signer memo currently holds an entry."""
    return _SIGNER_MEMO is not None


process_state.register(__name__, _reset, _has)


def receipt_signer_for(settings: CrawlerSettings) -> ReceiptSigner | None:
    """Return the memoized signer for ``settings``; one entry, parsed keyring never re-parsed."""
    global _SIGNER_MEMO
    cache_key = (settings.receipt_hmac_keyring, settings.receipt_active_key_id)
    if _SIGNER_MEMO is not None and _SIGNER_MEMO[0] == cache_key:
        return _SIGNER_MEMO[1]
    keyring = settings.receipt_keyring
    signer = ReceiptSigner(keyring) if keyring.enabled else None
    _SIGNER_MEMO = (cache_key, signer)
    return signer


def _valid_request_id(request_id: str) -> bool:
    """Finite shape check for the receipt path id; malformed ids answer 404, never 422."""
    return 1 <= len(request_id) <= _REQUEST_ID_LEN and all(char in _REQUEST_ID_CHARS for char in request_id)


def _receipt_response_from_payload(request_id: str, payload: JsonValue) -> ReceiptResponse | None:
    """Project stored receipt bytes into the response model; unsigned/malformed rows are None."""
    if not isinstance(payload, dict):
        return None
    results = payload.get("results")
    if not isinstance(results, list) or not results:
        return None
    entries: list[ReceiptEntry] = []
    for row in results:
        if not isinstance(row, dict):
            return None
        receipt_raw = row.get("receipt")
        provenance_raw = row.get("provenance")
        if not isinstance(receipt_raw, dict) or not isinstance(provenance_raw, dict):
            return None
        try:
            receipt = ProvenanceReceipt.model_validate(receipt_raw)
            provenance = ProvenanceBlock.model_validate(provenance_raw)
        except ValueError:
            return None
        if receipt.receipt_id != request_id:
            return None
        entries.append(
            ReceiptEntry(
                receipt_id=receipt.receipt_id,
                key_id=receipt.key_id,
                issued_at=receipt.issued_at,
                provenance=provenance,
                signature=receipt.signature,
            )
        )
    return ReceiptResponse(receipt_id=request_id, receipts=entries)


async def receipts_for_request(
    request_id: str,
    job_store: JobStore,
    result_store: CrawlResultStore | None,
    caller_id: str = "",
) -> ReceiptResponse | None:
    """The owner-scoped signed receipts for ``request_id``; pending single-shot raises."""
    if not _valid_request_id(request_id):
        return None
    view = await job_store.astatus_for_caller(request_id, caller_id)
    if view is not None:
        if view["kind"] != JobKind.SINGLE_SHOT.value:
            return None
        if view["status"] not in _TERMINAL_VALUES:
            raise CrawlPendingError(request_id, view["status"])
        if view["status"] != JobStatus.COMPLETED.value:
            return None
    stored: JsonValue | None = None
    if result_store is not None:
        stored = await result_store.aget_for_caller(request_id, caller_id)
    if stored is None and view is not None and view["kind"] == JobKind.SINGLE_SHOT.value:
        job = await job_store.aload_for_caller(request_id, caller_id)
        if job is not None and job.status is JobStatus.COMPLETED and job.results:
            stored = cast("JsonValue", job.results[0])
    if stored is None:
        return None
    return _receipt_response_from_payload(request_id, stored)


__all__ = ["ReceiptSigner", "receipt_signer_for", "receipts_for_request"]
