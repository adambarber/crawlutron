"""Bounded zip preflight: walk the central directory before ZipFile parses it."""

from __future__ import annotations

import io
import struct
import zipfile

__all__ = ["open_zip"]

_EOCD_SIG = b"PK\x05\x06"
_ZIP64_LOCATOR_SIG = b"PK\x06\x07"
_ZIP64_RECORD_SIG = b"PK\x06\x06"
_CD_RECORD_SIG = b"PK\x01\x02"
_EOCD_FIXED = 22
_EOCD_TAIL_SPAN = 65557
_ZIP64_LOCATOR_LEN = 20
_ZIP64_RECORD_LEN = 56
_CD_FIXED = 46
_SENTINEL_16 = 0xFFFF
_SENTINEL_32 = 0xFFFFFFFF


def _locate_eocd(content: bytes) -> int | None:
    """Find the last EOCD in the bounded tail whose comment ends at EOF."""
    tail_start = max(0, len(content) - _EOCD_TAIL_SPAN)
    tail = content[tail_start:]
    limit = len(tail)
    while True:
        pos = tail.rfind(_EOCD_SIG, 0, limit)
        if pos < 0:
            return None
        if pos + _EOCD_FIXED <= len(tail):
            comment_len = struct.unpack_from("<H", tail, pos + 20)[0]
            if tail_start + pos + _EOCD_FIXED + comment_len == len(content):
                return tail_start + pos
        limit = pos


def _zip64_directory(content: bytes, eocd_abs: int) -> tuple[int, int, int] | None:
    """Resolve Zip64 total and directory range; None for broken shapes."""
    locator_abs = eocd_abs - _ZIP64_LOCATOR_LEN
    if locator_abs < 0:
        return None
    sig, diskno, reloff, disks = struct.unpack_from("<4sLQL", content, locator_abs)
    if sig != _ZIP64_LOCATOR_SIG or diskno != 0 or disks > 1:
        return None
    fallback_abs = locator_abs - _ZIP64_RECORD_LEN
    if fallback_abs < 0 or reloff > fallback_abs:
        return None
    for offset in (reloff, fallback_abs):
        if not content.startswith(_ZIP64_RECORD_SIG, offset):
            continue
        _sig, size, _made, _need, disk, cd_disk, _disk_entries, total, cd_size, cd_offset = (
            struct.unpack_from("<4sQ2H2L4Q", content, offset)
        )
        if size < _ZIP64_RECORD_LEN - 12 or disk != 0 or cd_disk != 0:
            return None
        if cd_offset + cd_size > offset:
            return None
        return total, cd_offset, cd_size
    return None


def _archive_layout(content: bytes, eocd_abs: int) -> tuple[int | None, int, int, bool] | None:
    """Return (declared, cd_offset, cd_size, unresolved) or None if corrupt."""
    (
        _sig,
        _disk,
        _cd_disk,
        entries_disk,
        entries_total,
        cd_size,
        cd_offset,
        _comment,
    ) = struct.unpack_from("<4s4H2LH", content, eocd_abs)
    counts_sentinel = entries_disk == _SENTINEL_16 or entries_total == _SENTINEL_16
    range_sentinel = cd_size == _SENTINEL_32 or cd_offset == _SENTINEL_32
    if range_sentinel:
        record = _zip64_directory(content, eocd_abs)
        if record is None:
            return None
        total, cd_offset, cd_size = record
        return total, cd_offset, cd_size, False
    if cd_offset + cd_size > eocd_abs:
        return None
    if counts_sentinel:
        record = _zip64_directory(content, eocd_abs)
        if record is not None:
            total, cd_offset, cd_size = record
            return total, cd_offset, cd_size, False
        return None, cd_offset, cd_size, True
    return entries_total, cd_offset, cd_size, False


def _walk_central_directory(content: bytes, cd_offset: int, cd_size: int, max_entries: int) -> str | None:
    """Walk 46-byte CD records over the declared range; return refusal or None."""
    end = cd_offset + cd_size
    pos = cd_offset
    count = 0
    while pos < end:
        if end - pos < _CD_FIXED or content[pos : pos + 4] != _CD_RECORD_SIG:
            return "corrupt_container"
        name_len, extra_len, comment_len = struct.unpack_from("<3H", content, pos + 28)
        record_len = _CD_FIXED + name_len + extra_len + comment_len
        if pos + record_len > end:
            return "corrupt_container"
        count += 1
        if count > max_entries:
            return "zip_bomb_refused"
        pos += record_len
    if count > max_entries:
        return "zip_bomb_refused"
    return None


def open_zip(content: bytes, max_entries: int) -> tuple[zipfile.ZipFile | None, str | None]:
    """Open a zip after a bounded EOCD/Zip64 and central-directory record walk."""
    eocd_abs = _locate_eocd(content)
    if eocd_abs is None:
        return None, "corrupt_container"
    layout = _archive_layout(content, eocd_abs)
    if layout is None:
        return None, "corrupt_container"
    declared, cd_offset, cd_size, unresolved = layout
    if declared is not None and declared > max_entries:
        return None, "zip_bomb_refused"
    refusal = _walk_central_directory(content, cd_offset, cd_size, max_entries)
    if refusal is not None:
        return None, refusal
    if unresolved:
        return None, "corrupt_container"
    # A fake EOCD inside an archive comment fools ZipFile's rfind; drop comments
    # carrying the signature so ZipFile sees the real EOCD we validated.
    view = content
    if _EOCD_SIG in content[eocd_abs + _EOCD_FIXED :]:
        view = content[: eocd_abs + _EOCD_FIXED]
    try:
        zf = zipfile.ZipFile(io.BytesIO(view))
    except (zipfile.BadZipFile, OSError):
        return None, "corrupt_container"
    return zf, None
