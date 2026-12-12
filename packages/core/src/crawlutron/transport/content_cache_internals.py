"""Low-level pieces of the disk content cache: envelope math and file work.

``ContentCache`` composes these; each helper owns one part of the disk
contract."""

from __future__ import annotations

import json
import logging
import math
import threading
from collections.abc import Callable
from pathlib import Path
from typing import cast

from crawlutron.models.cache_envelope import CacheEnvelope
from crawlutron.models.json_value import JsonValue
from crawlutron.safety.atomic_write import atomic_write_text
from crawlutron.transport.freshness import expiry_for, is_expired
from safe_url.url_redaction import redact_urls_in_text

_logger = logging.getLogger(__name__)

#: Why a stored envelope yielded no usable timestamp. Counted per reason so a
#: corrupt row is named and attributed instead of silently re-read forever.
_REASON_EXPIRY = "expiry"
_REASON_CACHED_AT = "cached_at"
_REJECTION_REASONS: tuple[str, ...] = (_REASON_EXPIRY, _REASON_CACHED_AT)

#: How a refusal travels to its counter: a reason, never the offending value.
_Refusal = Callable[[str], None]

#: An unparsable stored expiry resolves to before the clock, so every
#: freshness comparison reads it as expired rather than raising.
UNPARSEABLE_EXPIRY = float("-inf")

#: A ``.tmp`` orphan older than this is swept: atomic_write's crash window
#: (mkstemp -> os.replace) leaves it behind, invisible to glob and budget.
TMP_ORPHAN_MAX_AGE_SECONDS = 3600


class RefusalLedger:
    """Counted, named refusals from stored envelopes: one reason at a time, never a value.

    Per cache instance, not module state: a sibling cache reads zero after
    another refused, and the lock keeps threaded reads from losing a count.
    """

    def __init__(self) -> None:
        self.counts: dict[str, int] = {reason: 0 for reason in _REJECTION_REASONS}
        self.last_reason: str | None = None
        self._lock = threading.Lock()

    def note(self, reason: str) -> None:
        """Count one refusal and log the first of each reason (never the value)."""
        with self._lock:
            self.counts[reason] += 1
            first = self.counts[reason] == 1
            self.last_reason = reason
        if first:
            _logger.warning("content_cache_record_refused", extra={"reason": redact_urls_in_text(reason)})


def _finite_number(raw: object) -> float | None:
    """A persisted number as a finite float, or ``None`` when it is not one.

    A bool is a flag, and an int past float range has no finite reading: the
    conversion itself is the test, so its OverflowError never escapes.
    """
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    try:
        number = float(raw)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _refuse(reason: str, on_refused: _Refusal | None) -> None:
    """Report one refusal by reason (never by value) to the counting door."""
    if on_refused is not None:
        on_refused(reason)


def resolve_expiry(envelope: CacheEnvelope, *, on_refused: _Refusal | None = None) -> float | None:
    """The row's expiry as a comparable number, or ``None`` when not one.

    Wrong-typed, huge or non-finite is corruption: it reads stale through the
    one freshness rule, reported by reason -- an infinity would serve forever.
    """
    raw = envelope.get("expires")
    if raw is None:
        return None
    expiry = _finite_number(raw)
    if expiry is None:
        _refuse(_REASON_EXPIRY, on_refused)
        return UNPARSEABLE_EXPIRY
    return expiry


def decode_envelope(raw: bytes, *, on_refused: _Refusal | None = None) -> CacheEnvelope | None:
    """One on-disk envelope, checked against the record the writer declared.

    Not an envelope (or not JSON) reads as a miss, never a crash out of
    ``resolve_expiry``, which used to receive ``json.loads``'s ``Any`` raw.
    """
    try:
        parsed: JsonValue = json.loads(raw)
    except (ValueError, RecursionError):
        # A hostile stored value is a miss: RecursionError is the nest-depth crash.
        return None
    if not isinstance(parsed, dict):
        return None
    cached_at = parsed.get("cached_at")
    if not isinstance(cached_at, int | float):
        return None
    if _finite_number(cached_at) is None:
        # A non-finite or unrepresentable cached_at would make the seed
        # comparison permanently fresh (``lastmod <= inf``), so it is refused.
        _refuse(_REASON_CACHED_AT, on_refused)
        return None
    return cast(CacheEnvelope, parsed)


def build_envelope(
    value: JsonValue, ttl: float | None, default_ttl: float, now: float
) -> tuple[CacheEnvelope, float | None]:
    """The on-disk envelope for one write, and its expiry.

    One owner keeps the stored contract undivided across sync/async, and one
    clock read keeps ``cached_at`` aligned with ``expires``.
    """
    effective_ttl = default_ttl if ttl is None else ttl
    # cached_at records when this entry was written so callers can compare a
    # remote "last modified" signal against our local fetch time.
    expires = expiry_for(now, float(effective_ttl))
    return {"expires": expires, "value": value, "cached_at": now}, expires


def atomic_write(path: Path, data: str) -> None:
    """Persist a pre-serialized envelope atomically (the default disk writer)."""
    # A cache entry is reproducible from the origin, so it writes best-effort.
    atomic_write_text(path, data, durable=False)


def scan_cache_dir(
    cache_dir: Path,
    namespace: str,
    now: float,
    *,
    on_refused: _Refusal | None = None,
) -> tuple[list[tuple[Path, int]], dict[Path, int]]:
    """Verdicts over every namespace file: ``(expired, surviving)``.

    Runs outside the cache lock: the multi-MB read work."""
    expired: list[tuple[Path, int]] = []
    surviving: dict[Path, int] = {}
    for path in cache_dir.glob(f"{namespace}.*.json"):
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        envelope = decode_envelope(raw, on_refused=on_refused)
        if envelope is None:
            # Corrupt or not an envelope but present: keep the file (the read
            # path drops it on the next access) and repair its size below.
            surviving[path] = len(raw)
            continue
        if is_expired(now, resolve_expiry(envelope, on_refused=on_refused)):
            expired.append((path, len(raw)))
        else:
            surviving[path] = len(raw)
    return expired, surviving
