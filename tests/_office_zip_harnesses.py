"""Synthetic zip preflight payloads and extract assertion helpers for office_zip tests."""

from __future__ import annotations

import io
import struct
import zipfile

import pytest

from crawlutron_extract import ExtractLimits, Quality, extract
from crawlutron_extract.office_zip import open_zip
from tests._office_container_harnesses import DOCX_TYPE

_DOCUMENT_XML = (
    b'<?xml version="1.0"?><w:document xmlns:w="http://schemas.'
    b'openxmlformats.org/wordprocessingml/2006/main"><w:body>'
    b"<w:p><w:r><w:t>Hello World</w:t></w:r></w:p></w:body></w:document>"
)

_CD_HEADER = struct.pack("<4s6H3L5H2L", b"PK\x01\x02", 45, 45, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)


def _patch_zipfile_spy(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Record every ZipFile construction while delegating to the real class."""
    calls: list[object] = []
    real = zipfile.ZipFile

    def spy(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(zipfile, "ZipFile", spy)
    return calls


def _refused(
    payload: bytes,
    flag: str,
    *,
    content_type: str = DOCX_TYPE,
    limits: ExtractLimits | None = None,
) -> None:
    """Assert one payload is refused with exactly the named flag and no text."""
    result = extract(payload, content_type, limits=limits or ExtractLimits())
    assert result.quality == Quality.FAILED
    assert result.flags == [flag]
    assert result.text == ""


def _refused_pre_open(
    monkeypatch: pytest.MonkeyPatch, payload: bytes, cap: int, flag: str = "zip_bomb_refused"
) -> None:
    calls = _patch_zipfile_spy(monkeypatch)
    _refused(payload, flag, limits=ExtractLimits(max_zip_entries=cap))
    assert calls == []


def _accepted_medium(payload: bytes, *, limits: ExtractLimits | None = None) -> None:
    result = extract(payload, DOCX_TYPE, limits=limits or ExtractLimits())
    assert result.quality == Quality.MEDIUM
    assert "Hello World" in result.text
    assert result.flags == []


def _single_entry_docx() -> bytes:
    """One-entry DOCX holding the Hello World paragraph."""
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, mode="w") as archive:
        archive.writestr("word/document.xml", _DOCUMENT_XML)
    return stream.getvalue()


def _zip_with(entries: list[tuple[str, bytes]]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, mode="w") as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return stream.getvalue()


def _cd_only_zip(records: int, declared_total: int) -> bytes:
    central = _CD_HEADER * records
    eocd = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, declared_total, declared_total, len(central), 0, 0)
    return central + eocd


def _fake_cd_record(total_len: int) -> bytes:
    """One valid 46-byte-headed CD record whose declared lengths fill total_len."""
    remaining = total_len - 46
    name_len = min(remaining, 0xFFFF)
    remaining -= name_len
    extra_len = min(remaining, 0xFFFF)
    remaining -= extra_len
    header = bytearray(_CD_HEADER)
    struct.pack_into("<3H", header, 28, name_len, extra_len, remaining)
    return bytes(header) + b"\x00" * (total_len - 46)


def _fake_cd_stream(total_len: int) -> bytes:
    """CD-looking bytes tiling total_len with few enough records to pass a declared walk."""
    max_len = 46 + 3 * 0xFFFF
    parts: list[bytes] = []
    remaining = total_len
    while remaining:
        if remaining <= max_len:
            chunk = remaining
        else:
            chunk = max_len if remaining - max_len >= 46 else remaining - 46
        parts.append(_fake_cd_record(chunk))
        remaining -= chunk
    return b"".join(parts)


def _asymmetric_cd_only_zip(records: int, declared_total: int = 1) -> bytes:
    """EOCD cd_offset=0/cd_size=S points at a fake prefix while the dense CD sits at EOF-S."""
    dense = _CD_HEADER * records
    size = len(dense)
    prefix = _fake_cd_stream(size) + b"\x00" * 64
    eocd = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, declared_total, declared_total, size, 0, 0)
    return prefix + dense + eocd


def _commented_docx() -> bytes:
    info = zipfile.ZipInfo("word/document.xml")
    info.extra = b"\xca\xfe\x04\x00abcd"
    info.comment = b"entry-comment"
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, mode="w") as archive:
        archive.writestr(info, _DOCUMENT_XML)
    return stream.getvalue()


def _eocd_offset(payload: bytes) -> int:
    offset = payload.rfind(b"PK\x05\x06")
    assert offset >= 0
    return offset


def _cd_offset(payload: bytes) -> int:
    return struct.unpack_from("<L", payload, _eocd_offset(payload) + 16)[0]


def _patch_central(payload: bytes, rel_at: int, fmt: str, value: int) -> bytes:
    raw = bytearray(payload)
    struct.pack_into(fmt, raw, _cd_offset(payload) + rel_at, value)
    return bytes(raw)


def _corrupt_central_sig(payload: bytes) -> bytes:
    cd_offset = _cd_offset(payload)
    raw = bytearray(payload)
    raw[cd_offset : cd_offset + 4] = b"BAD!"
    return bytes(raw)


def _patch_eocd_cd_size(payload: bytes, size: int) -> bytes:
    raw = bytearray(payload)
    struct.pack_into("<L", raw, _eocd_offset(payload) + 12, size)
    return bytes(raw)


def _patch_eocd_fields(
    payload: bytes,
    *,
    entries: int | None = None,
    entries_disk: int | None = None,
    entries_total: int | None = None,
    disk: int | None = None,
    cd_disk: int | None = None,
    cd_size: int | None = None,
    cd_offset: int | None = None,
) -> bytes:
    raw = bytearray(payload)
    at = _eocd_offset(payload)
    if disk is not None:
        struct.pack_into("<H", raw, at + 4, disk)
    if cd_disk is not None:
        struct.pack_into("<H", raw, at + 6, cd_disk)
    if entries is not None:
        struct.pack_into("<2H", raw, at + 8, entries, entries)
    if entries_disk is not None:
        struct.pack_into("<H", raw, at + 8, entries_disk)
    if entries_total is not None:
        struct.pack_into("<H", raw, at + 10, entries_total)
    if cd_size is not None:
        struct.pack_into("<L", raw, at + 12, cd_size)
    if cd_offset is not None:
        struct.pack_into("<L", raw, at + 16, cd_offset)
    return bytes(raw)


def _zip64_payload(base: bytes, declared_total: int, *, reloff: int | None = None) -> bytes:
    """Rewrite a zip with a Zip64 record, locator and sentinel EOCD."""
    eocd = _eocd_offset(base)
    _sig, _disk, _cd_disk, _disk_entries, _total, cd_size, cd_offset, _comment = struct.unpack_from(
        "<4s4H2LH", base, eocd
    )
    record_at = len(base[:eocd])
    record = struct.pack(
        "<4sQ2H2L4Q",
        b"PK\x06\x06",
        44,
        45,
        45,
        0,
        0,
        declared_total,
        declared_total,
        cd_size,
        cd_offset,
    )
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, record_at if reloff is None else reloff, 1)
    sentinel = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0)
    return base[:eocd] + record + locator + sentinel


def _zip64_prepended_payload(base: bytes, declared_total: int, prefix: bytes = b"PREPENDED!") -> bytes:
    """Valid prepended-data Zip64 archive that exercises the locator fallback path."""
    return prefix + _zip64_payload(base, declared_total)


def _zip64_eocd_fields(base: bytes, declared_total: int, *, ordinary: bool) -> bytes:
    payload = _zip64_payload(base, declared_total)
    eocd = _eocd_offset(payload)
    record_at = eocd - 20 - 56
    cd_size, cd_offset = struct.unpack_from("<2Q", payload, record_at + 40)
    entries = declared_total if ordinary else None
    return _patch_eocd_fields(payload, entries=entries, cd_size=cd_size, cd_offset=cd_offset)


def _zip64_count_only_payload(base: bytes, declared_total: int) -> bytes:
    """Zip64 archive with sentinel counts but a normal EOCD directory range."""
    return _zip64_eocd_fields(base, declared_total, ordinary=False)


def _zip64_sentinel_free_payload(base: bytes, declared_total: int) -> bytes:
    """Zip64 archive whose EOCD carries ordinary matching counts and range."""
    return _zip64_eocd_fields(base, declared_total, ordinary=True)


def _sentinel_eocd(payload: bytes) -> bytes:
    return payload[: _eocd_offset(payload)] + struct.pack(
        "<4s4H2LH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0
    )


def _patch_eocd_entries(payload: bytes, count: int) -> bytes:
    return _patch_eocd_fields(payload, entries=count)


def _patch_eocd_cd_offset(payload: bytes, offset: int) -> bytes:
    return _patch_eocd_fields(payload, cd_offset=offset)


def _with_comment(payload: bytes, comment: bytes) -> bytes:
    raw = bytearray(payload)
    struct.pack_into("<H", raw, _eocd_offset(payload) + 20, len(comment))
    return bytes(raw) + comment


def _patch_locator(payload: bytes, field: str, value: int) -> bytes:
    raw = bytearray(payload)
    locator = _eocd_offset(payload) - 20
    at, fmt = {"diskno": (4, "<L"), "reloff": (8, "<Q"), "disks": (16, "<L")}[field]
    struct.pack_into(fmt, raw, locator + at, value)
    return bytes(raw)


def _bad_record_sig(payload: bytes) -> bytes:
    raw = bytearray(payload)
    record_at = _eocd_offset(payload) - 20 - 56
    raw[record_at : record_at + 4] = b"BAD!"
    return bytes(raw)


def _truncated_record(payload: bytes) -> bytes:
    raw = bytearray(payload)
    record_at = _eocd_offset(payload) - 20 - 56
    del raw[record_at : record_at + 56]
    return bytes(raw)


def _patch_zip64_cd_offset(payload: bytes, offset: int) -> bytes:
    raw = bytearray(payload)
    record_at = _eocd_offset(payload) - 20 - 56
    struct.pack_into("<Q", raw, record_at + 48, offset)
    return bytes(raw)


def _patch_record(payload: bytes, rel_at: int, fmt: str, value: int) -> bytes:
    raw = bytearray(payload)
    record_at = _eocd_offset(payload) - 20 - 56
    struct.pack_into(fmt, raw, record_at + rel_at, value)
    return bytes(raw)


def _invalid_utf8_name_zip(base: bytes) -> bytes:
    raw = bytearray(base)
    cd = _cd_offset(base)
    struct.pack_into("<H", raw, cd + 8, 0x800)
    raw[cd + 46] = 0xFF
    return bytes(raw)


def _stdlib_namelist(payload: bytes) -> list[str]:
    """Names Python's ZipFile parses from the payload (real parser reference)."""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return archive.namelist()


def _fake_eocd_in_payload(entries_total: int = 0) -> bytes:
    """DOCX whose stored member embeds a fake EOCD; trailing bytes end at its comment_len."""
    fake = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, entries_total, entries_total, 0, 0, 0xFFFF)
    base = _zip_with([("word/document.xml", _DOCUMENT_XML + fake)])
    fake_at = base.find(b"PK\x05\x06")
    real_at = base.rfind(b"PK\x05\x06")
    assert 0 <= fake_at < real_at
    trailing = 0xFFFF - (real_at - fake_at)
    assert trailing >= 0
    return base + b"Z" * trailing


def _assert_open_zip_namelist_matches_stdlib(payload: bytes) -> None:
    """Assert production open_zip namelist equals real ZipFile namelist."""
    outcome = open_zip(payload, ExtractLimits().max_zip_entries)
    assert outcome.refusal is None
    archive = outcome.archive
    assert archive is not None
    assert archive.namelist() == _stdlib_namelist(payload)
    archive.close()


def _valid_archive_shapes() -> list[tuple[str, bytes]]:
    """Stdlib-tolerated shapes: prepended data, trailing bytes, comments, Zip64."""
    base = _single_entry_docx()
    return [
        ("plain", base),
        ("prepended", b"PREPENDED!" + base),
        ("prepended-trailing", b"PREPENDED!" + base + b"trailing garbage"),
        ("trailing", base + b"trailing garbage"),
        ("comment", _with_comment(base, b"archive comment")),
        ("comment-trailing", _with_comment(base, b"archive comment") + b"trailing"),
        ("zip64", _zip64_payload(base, 1)),
        ("zip64-prepended", _zip64_prepended_payload(base, 1)),
        ("zip64-sentinel-free", _zip64_sentinel_free_payload(base, 1)),
    ]
