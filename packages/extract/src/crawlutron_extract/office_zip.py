"""Bounded zip preflight mirroring Python 3.12 zipfile layout resolution."""

from __future__ import annotations

import io
import struct
import zipfile
from dataclasses import dataclass
from enum import Enum, StrEnum, auto

__all__ = ["ZIP_INPUT_DAMAGE", "open_zip"]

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


class _Zip64State(Enum):
    ABSENT = auto()
    CORRUPT = auto()
    OK = auto()


@dataclass(frozen=True, slots=True)
class _Zip64Record:
    """Typed Zip64 resolution state and its five layout fields when OK."""

    state: _Zip64State
    fields: tuple[int, int, int, int, int] = (0, 0, 0, 0, 0)


class _ZipRefusal(StrEnum):
    """Internal refusal vocabulary mapped to catalog flag strings at the office frame."""

    CORRUPT_CONTAINER = "corrupt_container"
    ZIP_BOMB_REFUSED = "zip_bomb_refused"


@dataclass(frozen=True, slots=True)
class _ZipOpened:
    """Discriminated open_zip outcome carrying the parsed archive."""

    archive: zipfile.ZipFile

    @property
    def refusal(self) -> None:
        return None

    def resolved(self) -> zipfile.ZipFile | _ZipRefusal:
        return self.archive


@dataclass(frozen=True, slots=True)
class _ZipRefused:
    """Discriminated open_zip outcome carrying one typed refusal."""

    refusal: _ZipRefusal

    @property
    def archive(self) -> None:
        return None

    def resolved(self) -> zipfile.ZipFile | _ZipRefusal:
        return self.refusal


#: Input-damage exceptions the zipfile parser raises for hostile bytes.
ZIP_INPUT_DAMAGE: tuple[type[Exception], ...] = (
    zipfile.BadZipFile,
    OSError,
    NotImplementedError,
    UnicodeDecodeError,
    struct.error,
    EOFError,
)


def _eocd_candidates(content: bytes) -> list[int]:
    """EOCD offsets in stdlib candidate order, bounded to keep the tail scan linear."""
    size = len(content)
    if size < _EOCD_FIXED:
        return []
    tail_start = max(0, size - _EOCD_TAIL_SPAN)
    offsets: list[int] = []
    last = content[size - _EOCD_FIXED :]
    if last[:4] == _EOCD_SIG and last[-2:] == b"\x00\x00":
        offsets.append(size - _EOCD_FIXED)
        limit = size - _EOCD_FIXED
    else:
        pos = content.rfind(_EOCD_SIG, tail_start)
        if pos < 0 or size - pos < _EOCD_FIXED:
            return []
        offsets.append(pos)
        limit = pos
    while True:
        pos = content.rfind(_EOCD_SIG, tail_start, limit)
        if pos < 0:
            break
        offsets.append(pos)
        limit = pos
    return offsets


def _zip64_record(content: bytes, eocd_abs: int) -> _Zip64Record:
    """Resolve the Zip64 locator/record as _EndRecData64 does; refuse multi-disk."""
    locator_abs = eocd_abs - _ZIP64_LOCATOR_LEN
    if locator_abs < 0:
        return _Zip64Record(_Zip64State.ABSENT)
    sig, diskno, reloff, disks = struct.unpack_from("<4sLQL", content, locator_abs)
    if sig != _ZIP64_LOCATOR_SIG:
        return _Zip64Record(_Zip64State.ABSENT)
    if diskno != 0 or disks > 1:
        return _Zip64Record(_Zip64State.CORRUPT)
    record_abs = locator_abs - _ZIP64_RECORD_LEN
    if record_abs < 0 or reloff > record_abs:
        return _Zip64Record(_Zip64State.CORRUPT)
    offset = reloff
    extrasz = record_abs - reloff
    if not content.startswith(_ZIP64_RECORD_SIG, offset):
        if reloff == record_abs:
            return _Zip64Record(_Zip64State.CORRUPT)
        offset = record_abs
        extrasz = 0
        if not content.startswith(_ZIP64_RECORD_SIG, offset):
            return _Zip64Record(_Zip64State.CORRUPT)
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
        return _Zip64Record(_Zip64State.CORRUPT)
    if cd_offset + cd_size != reloff:
        return _Zip64Record(_Zip64State.CORRUPT)
    return _Zip64Record(
        _Zip64State.OK,
        (disk_entries, total, cd_size, cd_offset, record_abs - extrasz),
    )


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
    record = _zip64_record(content, eocd_abs)
    match record.state:
        case _Zip64State.CORRUPT:
            return None
        case _Zip64State.OK:
            zip64_disk_entries, total, zip64_size, zip64_offset, location = record.fields
            sentinel_fields = (
                (entries_disk, _SENTINEL_16, zip64_disk_entries),
                (entries_total, _SENTINEL_16, total),
                (cd_size, _SENTINEL_32, zip64_size),
                (cd_offset, _SENTINEL_32, zip64_offset),
            )
            if any(eocd not in (sentinel, resolved) for eocd, sentinel, resolved in sentinel_fields):
                return None
            return total, location - zip64_size, zip64_size, False
        case _Zip64State.ABSENT:
            pass
    if cd_size == _SENTINEL_32 or cd_offset == _SENTINEL_32:
        return None
    start_dir = eocd_abs - cd_size
    # Candidates keep a full EOCD inside content, so start_dir + cd_size == eocd_abs is bounded.
    if start_dir < 0 or cd_offset > start_dir:
        return None
    if entries_disk == _SENTINEL_16 or entries_total == _SENTINEL_16:
        return None, start_dir, cd_size, True
    return entries_total, start_dir, cd_size, False


def _walk_central_directory(
    content: bytes, cd_offset: int, cd_size: int, max_entries: int
) -> tuple[_ZipRefusal | None, int]:
    """Walk 46-byte CD records over the parsed range; return refusal and records walked."""
    end = cd_offset + cd_size
    pos = cd_offset
    count = 0
    while pos < end:
        if end - pos < _CD_FIXED or content[pos : pos + 4] != _CD_RECORD_SIG:
            return _ZipRefusal.CORRUPT_CONTAINER, count
        name_len, extra_len, comment_len = struct.unpack_from("<3H", content, pos + 28)
        record_len = _CD_FIXED + name_len + extra_len + comment_len
        if pos + record_len > end:
            return _ZipRefusal.CORRUPT_CONTAINER, count
        if content[pos + 6] > zipfile.MAX_EXTRACT_VERSION:
            return _ZipRefusal.CORRUPT_CONTAINER, count
        flags = struct.unpack_from("<H", content, pos + 8)[0]
        if flags & _UTF_FILENAME_FLAG:
            try:
                content[pos + _CD_FIXED : pos + _CD_FIXED + name_len].decode("utf-8")
            except UnicodeDecodeError:
                return _ZipRefusal.CORRUPT_CONTAINER, count
        count += 1
        if count > max_entries:
            return _ZipRefusal.ZIP_BOMB_REFUSED, count
        pos += record_len
    return None, count


def open_zip(content: bytes, max_entries: int) -> _ZipOpened | _ZipRefused:
    """Open a zip after bounded, validated EOCD/Zip64 and central-directory resolution."""
    if max_entries < 0:
        return _ZipRefused(_ZipRefusal.ZIP_BOMB_REFUSED)
    refusal: _ZipRefusal | None = None
    # Preferred candidate plus one earlier fallback bounds layout-walk work.
    for index, eocd_abs in enumerate(_eocd_candidates(content)[:2]):
        layout = _archive_layout(content, eocd_abs)
        if layout is None:
            if refusal is None:
                refusal = _ZipRefusal.CORRUPT_CONTAINER
            continue
        declared, start_dir, cd_size, unresolved = layout
        walk_refusal, walked = _walk_central_directory(content, start_dir, cd_size, max_entries)
        if walk_refusal is not None:
            if walk_refusal is _ZipRefusal.ZIP_BOMB_REFUSED:
                return _ZipRefused(walk_refusal)
            if refusal is None:
                refusal = walk_refusal
            continue
        if unresolved or (declared is not None and walked != declared):
            candidate_refusal = (
                _ZipRefusal.ZIP_BOMB_REFUSED
                if declared is not None and declared > max_entries
                else _ZipRefusal.CORRUPT_CONTAINER
            )
            if refusal is None:
                refusal = candidate_refusal
            continue
        view = content if index == 0 else content[: eocd_abs + _EOCD_FIXED]
        try:
            zf = zipfile.ZipFile(io.BytesIO(view))
        except ZIP_INPUT_DAMAGE:
            return _ZipRefused(_ZipRefusal.CORRUPT_CONTAINER)
        return _ZipOpened(zf)
    return _ZipRefused(refusal if refusal is not None else _ZipRefusal.CORRUPT_CONTAINER)
