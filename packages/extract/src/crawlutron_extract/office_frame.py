"""Office zip frame and member plumbing: bounded open, caps, damage and assembly."""

from __future__ import annotations

import zipfile
from collections.abc import Callable

from crawlutron_extract.deadline import OFFICE_DEADLINE_FLAG
from crawlutron_extract.limits import ExtractLimits, apply_caps, empty_result
from crawlutron_extract.office_zip import ZIP_INPUT_DAMAGE, open_zip
from crawlutron_extract.pdf_inflate import ZLIB_DAMAGE_ERRORS

__all__ = ["frame_office_container", "read_zip_member"]

_ZIPFILE_TYPE = zipfile.ZipFile


#: Raised internally when a zip member is refused: over a cap, or undecodable
#: (damaged stream, CRC mismatch, encrypted entry). The frame converts it to a flag.
class _ZipMemberRefused(Exception):
    """Internal signal: a zip member breached a cap or could not be inflated."""


def _member_damage() -> dict[int, tuple[type[Exception], ...]]:
    """Each codec's own damage, keyed by the method zipfile picks per MEMBER.

    bzip2 raises ``OSError`` and lzma ``LZMAError`` (measured over blanked, truncated
    and header-wiped members); lzma is optional, so its row exists only when importable.
    """
    damage: dict[int, tuple[type[Exception], ...]] = {
        zipfile.ZIP_STORED: (),
        zipfile.ZIP_DEFLATED: ZLIB_DAMAGE_ERRORS,
        zipfile.ZIP_BZIP2: (OSError,),
    }
    try:
        from lzma import LZMAError
    except ImportError:  # a build without liblzma cannot dispatch ZIP_LZMA at all
        return damage
    damage[zipfile.ZIP_LZMA] = (LZMAError,)
    return damage


#: bzip2 raises OSError, lzma LZMAError -- one codec's tuple is the #1670 hole.
_ZIP_MEMBER_DAMAGE = _member_damage()

#: General-purpose flag bits that make zipfile refuse an entry: encrypted, strong encryption.
_ZIP_ENCRYPTED_FLAGS = 0x1 | 0x40


def _zip_names(zf: zipfile.ZipFile) -> list[str]:
    """Return member names, mapping any post-construction input damage to one refusal."""
    try:
        return zf.namelist()
    except ZIP_INPUT_DAMAGE as corrupt:
        raise _ZipMemberRefused("corrupt_container") from corrupt


def _zip_info(zf: zipfile.ZipFile, name: str) -> zipfile.ZipInfo:
    """Return one member record, mapping post-construction input damage to one refusal."""
    try:
        return zf.getinfo(name)
    except ZIP_INPUT_DAMAGE as corrupt:
        raise _ZipMemberRefused("corrupt_container") from corrupt


def read_zip_member(
    zf: zipfile.ZipFile,
    name: str,
    limits: ExtractLimits,
    budget: dict[str, int],
    deadline_hit: Callable[[], bool] | None = None,
) -> bytes | None:
    """Read a zip member under per-member/cumulative inflated caps; refuse on damage.

    The fence is the shared input-damage family plus the member's codec row; a
    programmer fault with no row surfaces instead of being relabelled.
    """
    try:
        info = _zip_info(zf, name)
    except KeyError:
        return None
    if info.file_size > limits.max_zip_member_bytes:
        raise _ZipMemberRefused("zip_member_exceeds_member_cap")
    if info.flag_bits & _ZIP_ENCRYPTED_FLAGS:
        raise _ZipMemberRefused("corrupt_container")
    if deadline_hit is not None and deadline_hit():
        return None
    damage = ZIP_INPUT_DAMAGE + _ZIP_MEMBER_DAMAGE.get(info.compress_type, ())
    try:
        with zf.open(info) as fh:
            inflated = fh.read(limits.max_zip_member_bytes + 1)
    except damage as corrupt:
        raise _ZipMemberRefused("corrupt_container") from corrupt
    budget["used"] += len(inflated)
    if budget["used"] > limits.max_zip_inflated_bytes:
        raise _ZipMemberRefused("zip_inflated_exceeds_cumulative_cap")
    if deadline_hit is not None and deadline_hit():
        return None
    return inflated


def frame_office_container(
    content: bytes,
    limits: ExtractLimits,
    flags: list[str],
    read_members: Callable[
        [zipfile.ZipFile, list[str], ExtractLimits, dict[str, int], list[str]], str | None
    ],
    container: str,
    fmt: str,
    deadline_hit: Callable[[], bool],
) -> dict:
    """Open zip; ``read_members(zf, flags, limits, budget, names)`` returns text or None on DTD.

    Security: entry-count cap, no ``../`` traversal, duplicate-entry last-wins,
    ratio-bomb refusal, per-member cap, cumulative budget, undecodable member.
    """
    resolved = open_zip(content, limits.max_zip_entries).resolved()
    if isinstance(resolved, _ZIPFILE_TYPE):
        zf = resolved
    else:
        return empty_result("corrupt_container", [str(resolved)])
    if deadline_hit():
        return _assemble_extraction("", limits, flags, True, container, fmt)
    try:
        names = _zip_names(zf)
        # Duplicate-entry detection: last entry wins (zipfile default behavior)
        seen: set[str] = set()
        for name in names:
            if deadline_hit():
                return _assemble_extraction("", limits, flags, True, container, fmt)
            if name in seen:
                flags.append("zip_duplicate_entry")
            seen.add(name)
            # Path-traversal refusal
            if ".." in name.split("/"):
                return empty_result("corrupt_container", ["zip_traversal_refused"])
        if deadline_hit():
            return _assemble_extraction("", limits, flags, True, container, fmt)
        # Ratio-bomb guard: compressed size vs uncompressed size
        total_compressed = sum(_zip_info(zf, name).compress_size for name in names)
        total_uncompressed = sum(_zip_info(zf, name).file_size for name in names)
        if total_compressed > 0 and total_uncompressed / total_compressed > limits.max_zip_ratio:
            return empty_result("corrupt_container", ["zip_bomb_refused"])
        if deadline_hit():
            return _assemble_extraction("", limits, flags, True, container, fmt)
        budget: dict[str, int] = {"used": 0}
        text = read_members(zf, flags, limits, budget, names)
    except _ZipMemberRefused as refusal:
        return empty_result("corrupt_container", [str(refusal)])
    if text is None:
        return empty_result("xml_dtd_refused", ["xml_dtd_refused"])
    deadline_hit()
    return _assemble_extraction(text, limits, flags, OFFICE_DEADLINE_FLAG in flags, container, fmt)


def _assemble_extraction(
    text: str,
    limits: ExtractLimits,
    flags: list[str],
    truncated: bool,
    container: str,
    fmt: str,
) -> dict:
    """Build the standard extraction result dict; deadline or caps set truncated/low."""
    text, capped = apply_caps(text, limits, flags)
    truncated = truncated or capped
    metadata = {"container": container, "format": fmt}
    quality = "low" if OFFICE_DEADLINE_FLAG in flags or not text.strip() else "medium"
    return {
        "text": text,
        "markdown": text,
        "metadata": metadata,
        "links": [],
        "frames": [],
        "forms": [],
        "tables": [],
        "truncated": truncated,
        "found_main": False,
        "quality_flags": flags,
        "_quality": quality,
    }
