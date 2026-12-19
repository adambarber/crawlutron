"""Zip entry-cap preflight tests: bounded EOCD/Zip64 counts, lying counts, adversaries."""

from __future__ import annotations

import io
import struct
import warnings
import zipfile

import pytest

from crawlutron_extract import ExtractLimits, Quality, extract
from tests._office_container_harnesses import (
    DOCX_TYPE,
    PPTX_TYPE,
    _bomb_zip,
    _corrupt_member,
    _make_docx,
)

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


def _commented_docx() -> bytes:
    info = zipfile.ZipInfo("word/document.xml")
    info.extra = b"\xca\xfe\x04\x00abcd"
    info.comment = b"entry-comment"
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, mode="w") as archive:
        archive.writestr(info, _DOCUMENT_XML)
    return stream.getvalue()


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


def _eocd_offset(payload: bytes) -> int:
    offset = payload.rfind(b"PK\x05\x06")
    assert offset >= 0
    return offset


def _zip64_payload(base: bytes, declared_total: int, *, reloff: int | None = None) -> bytes:
    """Rewrite a single-entry zip with a Zip64 record, locator and sentinel EOCD."""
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


def _sentinel_eocd(payload: bytes) -> bytes:
    return payload[: _eocd_offset(payload)] + struct.pack(
        "<4s4H2LH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0
    )


def _patch_eocd_entries(payload: bytes, count: int) -> bytes:
    raw = bytearray(payload)
    at = _eocd_offset(payload)
    struct.pack_into("<H", raw, at + 8, count)
    struct.pack_into("<H", raw, at + 10, count)
    return bytes(raw)


def _patch_eocd_cd_offset(payload: bytes, offset: int) -> bytes:
    raw = bytearray(payload)
    struct.pack_into("<L", raw, _eocd_offset(payload) + 16, offset)
    return bytes(raw)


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


def _zip64_count_only_payload(base: bytes, declared_total: int) -> bytes:
    """Zip64 archive with sentinel counts but a normal EOCD directory range."""
    payload = _zip64_payload(base, declared_total)
    eocd = _eocd_offset(payload)
    record_at = eocd - 20 - 56
    cd_size, cd_offset = struct.unpack_from("<2Q", payload, record_at + 40)
    raw = bytearray(payload)
    struct.pack_into("<2L", raw, eocd + 12, cd_size, cd_offset)
    return bytes(raw)


def _malformed_payloads() -> list[tuple[str, bytes]]:
    zip64 = _zip64_payload(_single_entry_docx(), 1)
    return [
        ("empty", b""),
        ("truncated-eocd", b"PK\x05\x06"),
        ("short-tail-eocd", b"x" * 12 + b"PK\x05\x06" + b"\x00" * 9),
        ("sentinels-without-zip64", _sentinel_eocd(_make_docx())),
        (
            "sentinels-at-offset-zero",
            struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0),
        ),
        ("bad-locator-diskno", _patch_locator(zip64, "diskno", 1)),
        ("bad-locator-disks", _patch_locator(zip64, "disks", 2)),
        ("locator-reloff-out-of-range", _patch_locator(zip64, "reloff", len(zip64) * 2)),
        ("bad-zip64-record", _bad_record_sig(zip64)),
        ("truncated-zip64-record", _truncated_record(zip64)),
        ("zip64-cd-offset-out-of-range", _patch_zip64_cd_offset(zip64, 0x7FFFFFFF)),
        ("eocd-sig-flood", b"PK\x05\x06" * 20_000),
    ]


_MALFORMED = _malformed_payloads()


def test_preflight_refuses_cap_before_zipfile_construction(monkeypatch):
    """R1: 3-entry cap2 refuses pre-open; kills dropping the preflight (constructor spy red)."""
    _refused_pre_open(monkeypatch, _make_docx(), 2)


def test_zip64_declared_count_above_cap_refuses_before_construction(monkeypatch):
    """R2: Zip64 total 70000 cap50000 refuses pre-open; kills ignoring the Zip64 sentinel."""
    _refused_pre_open(monkeypatch, _zip64_payload(_single_entry_docx(), 70000), 50000)


def test_valid_zip64_single_entry_is_accepted():
    """R3: valid Zip64 total 1 extracts; kills treating the 0xFFFF sentinel literally."""
    _accepted_medium(_zip64_payload(_single_entry_docx(), 1))


@pytest.mark.parametrize("records", [150_000, 300_000], ids=["150k", "300k"])
def test_lying_low_eocd_count_walks_real_directory(monkeypatch, records):
    """Kills trusting a low declared count over the bounded CD walk (150k/300k entries)."""
    _refused_pre_open(monkeypatch, _cd_only_zip(records, 1), 10_000)


def test_entry_cap_boundary_is_exact():
    """R4: cap3 accepts 3, refuses 2 and 4, accepts 4 at cap4; kills >=/> boundary mutants."""
    three = _make_docx()
    four = _make_docx(extra=[("extra.txt", b"x")])
    _accepted_medium(three, limits=ExtractLimits(max_zip_entries=3))
    _refused(three, "zip_bomb_refused", limits=ExtractLimits(max_zip_entries=2))
    _refused(four, "zip_bomb_refused", limits=ExtractLimits(max_zip_entries=3))
    _accepted_medium(four, limits=ExtractLimits(max_zip_entries=4))


def test_lying_low_eocd_count_refuses_pre_open(monkeypatch):
    """R5: lying count 1 on 8 entries is caught by the CD walk; kills declared-only trust."""
    payload = _patch_eocd_entries(_make_docx(extra=[(f"extra{i}.txt", b"x") for i in range(5)]), 1)
    _refused_pre_open(monkeypatch, payload, 5)


def test_hostile_high_eocd_count_is_refused_before_construction(monkeypatch):
    """Kills trusting only post-open names: a lying high count refuses before ZipFile opens."""
    _refused_pre_open(monkeypatch, _patch_eocd_entries(_make_docx(), 2000), 100)


def test_zip64_fallback_locator_offset_reads_adjacent_record():
    """Kills dropping the locator_abs-56 fallback: bad reloff still reads adjacent Zip64 count."""
    payload = _zip64_payload(_single_entry_docx(), 70000, reloff=0)
    _refused(payload, "zip_bomb_refused", limits=ExtractLimits(max_zip_entries=50000))


@pytest.mark.parametrize(("label", "payload"), _MALFORMED, ids=[label for label, _ in _MALFORMED])
def test_malformed_or_hostile_tails_refuse_corrupt_without_raising(label, payload):
    """R6: malformed EOCD/Zip64 tails refuse corrupt_container; kills unguarded struct raising."""
    _refused(payload, "corrupt_container", limits=ExtractLimits(max_zip_entries=5))


def test_hostile_central_directory_offset_is_corrupt_container():
    """Kills an unguarded central-directory seek on hostile offsets: corrupt_container only."""
    payload = _patch_eocd_cd_offset(_make_docx(), 0x7FFFFFFF)
    _refused(payload, "corrupt_container", limits=ExtractLimits(max_zip_entries=5))


def test_fake_eocd_outside_bounded_tail_is_not_scanned():
    """Kills an unbounded tail scan: a consistent fake EOCD beyond 22+65535 is ignored."""
    fake = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 1, 60000, 0, 0, 65_535)
    _refused(fake + b"\x00" * 70_000, "corrupt_container", limits=ExtractLimits(max_zip_entries=5))


def test_archive_comment_tail_is_accepted():
    """R7: a trailing archive comment still finds EOCD; kills ignoring the comment tail."""
    _accepted_medium(_with_comment(_make_docx(), b"trailing archive comment"))


def test_max_length_archive_comment_is_accepted_and_preflight_refuses(monkeypatch):
    """Kills a tail shorter than 22+65535: max comment still accepted and cap2 refuses pre-open."""
    payload = _with_comment(_make_docx(), b"c" * 65535)
    _accepted_medium(payload)
    _refused_pre_open(monkeypatch, payload, 2)


def test_sentinel_count_without_locator_walks_eocd_directory(monkeypatch):
    """Kills running the walk only when the declared count is resolved (sentinel fallback)."""
    base = _make_docx(extra=[(f"extra{i}.txt", b"x") for i in range(5)])
    _refused_pre_open(monkeypatch, _patch_eocd_entries(base, 0xFFFF), 5)


def test_unresolved_sentinel_eocd_without_locator_refuses_corrupt(monkeypatch):
    """Kills falling through an unresolvable sentinel EOCD instead of refusing corrupt."""
    for payload in (_sentinel_eocd(_make_docx()), _patch_eocd_entries(_make_docx(), 0xFFFF)):
        _refused_pre_open(monkeypatch, payload, 5, flag="corrupt_container")


def test_zip64_count_only_sentinel_resolves_record(monkeypatch):
    """Kills refusing valid count-only Zip64 or skipping its record range walk."""
    _accepted_medium(_zip64_count_only_payload(_single_entry_docx(), 1))
    base = _make_docx(extra=[(f"extra{i}.txt", b"x") for i in range(5)])
    _refused_pre_open(monkeypatch, _zip64_count_only_payload(base, 1), 5)


@pytest.mark.parametrize("reloff", [None, 0], ids=["locator", "fallback"])
def test_zip64_walk_refuses_lying_low_count(monkeypatch, reloff):
    """Kills trusting Zip64 count or dropping the locator_abs-56 fallback walk."""
    base = _make_docx(extra=[(f"extra{i}.txt", b"x") for i in range(5)])
    _refused_pre_open(monkeypatch, _zip64_payload(base, 1, reloff=reloff), 5)


def test_bad_zip64_locator_or_reloff_refuses_corrupt_pre_open(monkeypatch):
    """Kills unbounded fallthrough on bad/missing Zip64 locator/reloff/record shapes."""
    base = _make_docx(extra=[(f"extra{i}.txt", b"x") for i in range(5)])
    zip64 = _zip64_payload(base, 8)
    for payload in (
        _patch_locator(zip64, "diskno", 1),
        _patch_locator(zip64, "disks", 2),
        _patch_locator(zip64, "reloff", len(zip64) * 2),
        _bad_record_sig(zip64),
        _truncated_record(zip64),
        _patch_record(zip64, 4, "<Q", 0),
        _patch_record(zip64, 16, "<L", 1),
        _patch_record(zip64, 20, "<L", 1),
    ):
        _refused_pre_open(monkeypatch, payload, 5, flag="corrupt_container")


def test_truncated_or_corrupt_central_directory_refuses_pre_open(monkeypatch):
    """Kills skipping record bounds/header checks or swallowing truncated walk faults."""
    base = _make_docx()
    for payload in (
        _patch_central(base, 28, "<H", 0xFFFF),
        _corrupt_central_sig(base),
        _patch_eocd_cd_size(base, 10),
    ):
        _refused_pre_open(monkeypatch, payload, 5, flag="corrupt_container")


def test_central_directory_walk_honors_name_extra_comment_lengths():
    """Kills a fixed/wrong CD record size: name, extra and comment lengths all count."""
    _accepted_medium(_commented_docx())


@pytest.mark.parametrize(
    "comment",
    [
        b"prefix " + struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 1, 60000, 0, 0, 65535),
        b"prefix " + struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 1, 60000, 0, 0, 0) + b"tail",
    ],
    ids=["comment-too-long", "comment-with-trailing"],
)
def test_archive_comment_fake_eocd_preserves_quiet_parity(comment):
    """Kills rfind-last without comment consistency (fake EOCD misclassified quiet bomb)."""
    plain = _make_docx()
    baseline = extract(plain, DOCX_TYPE)
    result = extract(_with_comment(plain, comment), DOCX_TYPE)
    assert result.quality == baseline.quality == Quality.MEDIUM
    assert result.flags == baseline.flags == []
    assert result.text == baseline.text


def test_zero_and_negative_entry_cap_refuse_nonempty_archive(monkeypatch):
    """Boundary 0 and negative caps refuse nonempty zips; kills clamp/off-by-one."""
    for cap in (0, -1):
        _refused_pre_open(monkeypatch, _make_docx(), cap)


def test_empty_zip_at_zero_cap_is_accepted():
    """Boundary cap 0 accepts an empty archive; kills a >= or clamp mutation."""
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, mode="w"):
        pass
    result = extract(stream.getvalue(), DOCX_TYPE, limits=ExtractLimits(max_zip_entries=0))
    assert result.quality == Quality.LOW
    assert result.flags == []


def test_quiet_ratio_bomb_keeps_exact_flags():
    """Kills preflight misclassifying the ratio refusal as corrupt_container."""
    _refused(_bomb_zip(zipfile.ZIP_DEFLATED), "zip_bomb_refused")


def test_quiet_traversal_keeps_exact_flags():
    """Kills preflight swallowing the traversal refusal."""
    _refused(_zip_with([("../evil.xml", b"<w:t>x</w:t>")]), "zip_traversal_refused")


def test_quiet_duplicate_keeps_exact_flags():
    """Kills preflight dropping or renaming the duplicate-entry flag."""
    buf = io.BytesIO(_make_docx())
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buf, "a") as zf:
            zf.writestr("word/document.xml", _DOCUMENT_XML)
    result = extract(buf.getvalue(), DOCX_TYPE)
    assert result.quality == Quality.MEDIUM
    assert result.flags == ["zip_duplicate_entry"]


def test_quiet_damaged_member_keeps_exact_flags():
    """Kills preflight masking a damaged member behind another refusal flag."""
    _refused(_corrupt_member(_make_docx(), "word/document.xml", "crc"), "corrupt_container")


def test_quiet_member_cap_keeps_exact_flags():
    """Kills preflight swallowing the per-member cap refusal."""
    limits = ExtractLimits(max_zip_member_bytes=100, max_zip_inflated_bytes=100_000)
    _refused(_make_docx(), "zip_member_exceeds_member_cap", limits=limits)


def test_quiet_cumulative_cap_keeps_exact_flags():
    """Kills preflight swallowing the cumulative-inflate cap refusal."""
    payload = _zip_with([(f"ppt/slides/slide{i}.xml", b"<a:t>" + b"x" * 1000 + b"</a:t>") for i in range(3)])
    limits = ExtractLimits(max_zip_member_bytes=2000, max_zip_inflated_bytes=3000)
    _refused(payload, "zip_inflated_exceeds_cumulative_cap", content_type=PPTX_TYPE, limits=limits)
