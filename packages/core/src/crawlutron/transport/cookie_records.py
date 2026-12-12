"""The stored cookie record: its declared shape, its decode, and its expiry verdict.

``CookieJar`` persists these records and the send path converts them back; both
read one codec here so a record admitted by one door is never refused by the other.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import TypedDict, cast

from crawlutron.transport.freshness import is_expired

__all__ = ["CookieRecord", "host_cookie", "live_records", "load_record", "record_expired"]


class CookieRecord(TypedDict):
    """One cookie's RFC 6265 state; stored as the slot dict value's JSON."""

    value: str
    domain: str
    path: str
    secure: bool
    expires: float | None  # epoch seconds; None is a session cookie
    host_only: bool


_RECORD_KEYS = frozenset(CookieRecord.__annotations__)


def record_expired(record: CookieRecord, now: float) -> bool:
    """RFC 6265 4.1.2.2 through the one freshness rule: a NaN expiry reads dead."""
    return is_expired(now, record["expires"])


def live_records(slots: dict[str, dict[str, str]], now: float) -> Iterator[tuple[str, str, CookieRecord]]:
    """Yield (name, slot host, record) for every live record in the given slots."""
    for host, cookies in slots.items():
        for name, payload in cookies.items():
            record = load_record(payload)
            if record is not None and not record_expired(record, now):
                yield name, host, record


def load_record(payload: str) -> CookieRecord | None:
    """Decode one stored record; None when the value is not a record shape."""
    try:
        decoded: object = json.loads(payload)
    except (ValueError, RecursionError):
        # A hostile stored value reads as no record: RecursionError is the nest-depth crash.
        return None
    if not isinstance(decoded, dict) or not _RECORD_KEYS <= decoded.keys():
        return None
    if not all(isinstance(decoded[key], str) for key in ("value", "domain", "path")):
        return None
    if not all(isinstance(decoded[key], bool) for key in ("secure", "host_only")):
        return None
    expires = decoded["expires"]
    if expires is not None and not isinstance(expires, (int, float)):
        return None
    return cast(CookieRecord, decoded)


def host_cookie(host: str, value: str) -> CookieRecord:
    """A legacy file entry: name=value on the host itself, no attributes."""
    return CookieRecord(value=value, domain=host, path="/", secure=False, expires=None, host_only=True)
