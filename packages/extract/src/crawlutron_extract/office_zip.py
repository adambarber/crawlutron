"""Bounded zip preflight: refuse declared entry counts before ZipFile parses."""

from __future__ import annotations

import io
import struct
import zipfile

__all__ = ["open_zip"]

_EOCD_SIG = b"PK\x05\x06"
_ZIP64_LOCATOR_SIG = b"PK\x06\x07"
_ZIP64_RECORD_SIG = b"PK\x06\x06"
_EOCD_FIXED = 22
_EOCD_TAIL_SPAN = 65557
_ZIP64_LOCATOR_LEN = 20
_ZIP64_RECORD_LEN = 56
_SENTINEL_16 = 0xFFFF
_SENTINEL_32 = 0xFFFFFFFF


def _declared_entries(content: bytes) -> tuple[int | None, bool]:
    """Read declared entries from EOCD/Zip64; second item marks corrupt bounds."""
    tail_start = max(0, len(content) - _EOCD_TAIL_SPAN)
    tail = content[tail_start:]
    pos = tail.rfind(_EOCD_SIG)
    if pos < 0 or len(tail) - pos < _EOCD_FIXED:
        return None, False
    _sig, _disk, _cd_disk, entries_disk, entries_total, cd_size, cd_offset, _comment = struct.unpack_from(
        "<4s4H2LH", tail, pos
    )
    eocd_abs = tail_start + pos
    if not (
        entries_disk == _SENTINEL_16
        or entries_total == _SENTINEL_16
        or cd_size == _SENTINEL_32
        or cd_offset == _SENTINEL_32
    ):
        if cd_offset + cd_size > eocd_abs:
            return None, True
        return entries_total, False
    locator_abs = eocd_abs - _ZIP64_LOCATOR_LEN
    if locator_abs < 0:
        return None, False
    sig, diskno, reloff, disks = struct.unpack("<4sLQL", content[locator_abs:eocd_abs])
    if sig != _ZIP64_LOCATOR_SIG or diskno != 0 or disks > 1:
        return None, False
    return _zip64_entries(content, reloff, locator_abs)


def _zip64_entries(content: bytes, reloff: int, locator_abs: int) -> tuple[int | None, bool]:
    """Read Zip64 total entries; second item marks a resolved record with corrupt bounds."""
    fallback_abs = locator_abs - _ZIP64_RECORD_LEN
    if reloff > fallback_abs:
        return None, False
    for offset in (reloff, fallback_abs):
        data = content[offset : offset + _ZIP64_RECORD_LEN]
        if not data.startswith(_ZIP64_RECORD_SIG):
            continue
        _sig, _size, _made, _need, _disk, _cd_disk, _disk_entries, total, cd_size, cd_offset = (
            struct.unpack_from("<4sQ2H2L4Q", data)
        )
        if cd_offset + cd_size > offset:
            return None, True
        return total, False
    return None, False


def open_zip(content: bytes, max_entries: int) -> tuple[zipfile.ZipFile | None, str | None]:
    """Open a zip after a bounded EOCD/Zip64 entry-count preflight."""
    declared, corrupt = _declared_entries(content)
    if corrupt:
        return None, "corrupt_container"
    if declared is not None and declared > max_entries:
        return None, "zip_bomb_refused"
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except (zipfile.BadZipFile, OSError):
        return None, "corrupt_container"
    return zf, None
