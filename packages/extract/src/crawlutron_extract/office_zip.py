"""Bounded zip preflight mirroring Python 3.12 zipfile layout resolution."""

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
_UTF_FILENAME_FLAG = 0x800
_SENTINEL_16 = 0xFFFF
_SENTINEL_32 = 0xFFFFFFFF

#: Input-damage exceptions Python 3.12 zipfile construction raises for bytes.
_ZIP_CONSTRUCTOR_DAMAGE: tuple[type[Exception], ...] = (
    zipfile.BadZipFile,
    OSError,
    NotImplementedError,
    UnicodeDecodeError,
    ValueError,
    struct.error,
    EOFError,
)


def _locate_eocd(content: bytes) -> int | None:
    """Find an EOCD in the bounded tail: comment ending at EOF, then trailing bytes."""
    tail_start = max(0, len(content) - _EOCD_TAIL_SPAN)
    tail = content[tail_start:]
    limit = len(tail)
    trailing: int | None = None
    while True:
        pos = tail.rfind(_EOCD_SIG, 0, limit)
        if pos < 0:
            return trailing
        if pos + _EOCD_FIXED > len(tail):
            return None
        comment_len = struct.unpack_from("<H", tail, pos + 20)[0]
        end = tail_start + pos + _EOCD_FIXED + comment_len
        if end == len(content):
            return tail_start + pos
        if trailing is None and end <= len(content):
            trailing = tail_start + pos
        limit = pos


def _zip64_record(content: bytes, eocd_abs: int) -> tuple[str, tuple[int, int, int, int, int] | None]:
    """Resolve the Zip64 locator/record as _EndRecData64 does; refuse multi-disk."""
    locator_abs = eocd_abs - _ZIP64_LOCATOR_LEN
    if locator_abs < 0:
        return "absent", None
    sig, diskno, reloff, disks = struct.unpack_from("<4sLQL", content, locator_abs)
    if sig != _ZIP64_LOCATOR_SIG:
        return "absent", None
    if diskno != 0 or disks > 1:
        return "corrupt", None
    record_abs = locator_abs - _ZIP64_RECORD_LEN
    if record_abs < 0 or reloff > record_abs:
        return "corrupt", None
    offset = reloff
    extrasz = record_abs - reloff
    if not content.startswith(_ZIP64_RECORD_SIG, offset):
        if reloff == record_abs:
            return "corrupt", None
        offset = record_abs
        extrasz = 0
        if not content.startswith(_ZIP64_RECORD_SIG, offset):
            return "corrupt", None
    (
        _sig,
        size,
        _made,
        _need,
        disk,
        cd_disk,
        disk_entries,
        total,
        cd_size,
        cd_offset,
    ) = struct.unpack_from("<4sQ2H2L4Q", content, offset)
    if disk != 0 or cd_disk != 0 or size + 12 != _ZIP64_RECORD_LEN + extrasz:
        return "corrupt", None
    if cd_offset + cd_size != reloff:
        return "corrupt", None
    return "ok", (disk_entries, total, cd_size, cd_offset, record_abs - extrasz)


def _archive_layout(content: bytes, eocd_abs: int) -> tuple[int | None, int, int, bool] | None:
    """Resolve (declared, start_dir, size_cd, unresolved) using ZipFile's arithmetic."""
    (
        _sig,
        disk,
        cd_disk,
        entries_disk,
        entries_total,
        cd_size,
        cd_offset,
        _comment,
    ) = struct.unpack_from("<4s4H2LH", content, eocd_abs)
    if disk != 0 or cd_disk != 0:
        return None
    match _zip64_record(content, eocd_abs):
        case ("corrupt", _):
            return None
        case ("ok", (zip64_disk_entries, total, zip64_size, zip64_offset, location)):
            fields = (
                (entries_disk, _SENTINEL_16, zip64_disk_entries),
                (entries_total, _SENTINEL_16, total),
                (cd_size, _SENTINEL_32, zip64_size),
                (cd_offset, _SENTINEL_32, zip64_offset),
            )
            if any(eocd not in (sentinel, resolved) for eocd, sentinel, resolved in fields):
                return None
            # _zip64_record guarantees location >= reloff = cd_offset + size_cd
            # and location inside content, so start_dir bounds hold here.
            return total, location - zip64_size, zip64_size, False
    if cd_size == _SENTINEL_32 or cd_offset == _SENTINEL_32:
        return None
    start_dir = eocd_abs - cd_size
    if start_dir < 0 or start_dir + cd_size > len(content) or cd_offset > start_dir:
        return None
    if entries_disk == _SENTINEL_16 or entries_total == _SENTINEL_16:
        return None, start_dir, cd_size, True
    return entries_total, start_dir, cd_size, False


def _walk_central_directory(content: bytes, cd_offset: int, cd_size: int, max_entries: int) -> str | None:
    """Walk 46-byte CD records over the parsed range; return refusal or None."""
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
        if content[pos + 6] > zipfile.MAX_EXTRACT_VERSION:
            return "corrupt_container"
        flags = struct.unpack_from("<H", content, pos + 8)[0]
        if flags & _UTF_FILENAME_FLAG:
            try:
                content[pos + _CD_FIXED : pos + _CD_FIXED + name_len].decode("utf-8")
            except UnicodeDecodeError:
                return "corrupt_container"
        count += 1
        if count > max_entries:
            return "zip_bomb_refused"
        pos += record_len
    return None


def open_zip(content: bytes, max_entries: int) -> tuple[zipfile.ZipFile | None, str | None]:
    """Open a zip after a bounded EOCD/Zip64 and central-directory record walk."""
    if max_entries < 0:
        return None, "zip_bomb_refused"
    eocd_abs = _locate_eocd(content)
    if eocd_abs is None:
        return None, "corrupt_container"
    layout = _archive_layout(content, eocd_abs)
    if layout is None:
        return None, "corrupt_container"
    declared, start_dir, cd_size, unresolved = layout
    if declared is not None and declared > max_entries:
        return None, "zip_bomb_refused"
    refusal = _walk_central_directory(content, start_dir, cd_size, max_entries)
    if refusal is not None:
        return None, refusal
    if unresolved:
        return None, "corrupt_container"
    # Hand ZipFile only the validated EOCD end so trailing garbage or a fake
    # EOCD inside an archive comment cannot redirect its rfind.
    end_abs = eocd_abs + _EOCD_FIXED
    view = content if len(content) == end_abs else content[:end_abs]
    try:
        zf = zipfile.ZipFile(io.BytesIO(view))
    except _ZIP_CONSTRUCTOR_DAMAGE:
        return None, "corrupt_container"
    return zf, None
