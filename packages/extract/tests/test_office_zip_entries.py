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
from tests._office_zip_harnesses import (
    _DOCUMENT_XML,
    _accepted_medium,
    _bad_record_sig,
    _cd_only_zip,
    _commented_docx,
    _corrupt_central_sig,
    _patch_central,
    _patch_eocd_cd_offset,
    _patch_eocd_cd_size,
    _patch_eocd_entries,
    _patch_locator,
    _patch_record,
    _patch_zip64_cd_offset,
    _refused,
    _refused_pre_open,
    _sentinel_eocd,
    _single_entry_docx,
    _stdlib_namelist,
    _truncated_record,
    _with_comment,
    _zip64_count_only_payload,
    _zip64_payload,
    _zip64_prepended_payload,
    _zip_with,
)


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
        ("partial-trailing-eocd", _single_entry_docx() + b"PK\x05\x06"),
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


def test_entry_cap_boundary_is_exact(monkeypatch):
    """R4: cap3 accepts 3, refuses 2 and 4, accepts 4 at cap4; kills >=/> boundary mutants."""
    three = _make_docx()
    four = _make_docx(extra=[("extra.txt", b"x")])
    _accepted_medium(three, limits=ExtractLimits(max_zip_entries=3))
    _refused_pre_open(monkeypatch, three, 2)
    _refused_pre_open(monkeypatch, four, 3)
    _accepted_medium(four, limits=ExtractLimits(max_zip_entries=4))


def test_lying_low_eocd_count_refuses_pre_open(monkeypatch):
    """R5: lying count 1 on 8 entries is caught by the CD walk; kills declared-only trust."""
    payload = _patch_eocd_entries(_make_docx(extra=[(f"extra{i}.txt", b"x") for i in range(5)]), 1)
    _refused_pre_open(monkeypatch, payload, 5)


def test_hostile_high_eocd_count_is_refused_before_construction(monkeypatch):
    """Kills trusting only post-open names: a lying high count refuses before ZipFile opens."""
    _refused_pre_open(monkeypatch, _patch_eocd_entries(_make_docx(), 2000), 100)


def test_zip64_fallback_locator_offset_reads_adjacent_record(monkeypatch):
    """Kills dropping the locator_abs-56 fallback: prepended Zip64 still refuses pre-open."""
    payload = _zip64_prepended_payload(_make_docx(), 3)
    _refused_pre_open(monkeypatch, payload, 2)


@pytest.mark.parametrize(("label", "payload"), _MALFORMED, ids=[label for label, _ in _MALFORMED])
def test_malformed_or_hostile_tails_refuse_corrupt_without_raising(monkeypatch, label, payload):
    """R6: malformed EOCD/Zip64 tails refuse corrupt pre-open; kills unguarded ZipFile path."""
    _refused_pre_open(monkeypatch, payload, 5, flag="corrupt_container")


def test_hostile_central_directory_offset_is_corrupt_container(monkeypatch):
    """Kills an unguarded central-directory seek on hostile offsets: corrupt pre-open."""
    payload = _patch_eocd_cd_offset(_make_docx(), 0x7FFFFFFF)
    _refused_pre_open(monkeypatch, payload, 5, flag="corrupt_container")


def test_fake_eocd_outside_bounded_tail_is_not_scanned(monkeypatch):
    """Kills an unbounded tail scan: a fake EOCD beyond 22+65535 is ignored pre-open."""
    fake = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 1, 60000, 0, 0, 65_535)
    _refused_pre_open(monkeypatch, fake + b"\x00" * 70_000, 5, flag="corrupt_container")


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


@pytest.mark.parametrize("prepended", [False, True], ids=["locator", "fallback"])
def test_zip64_walk_refuses_lying_low_count(monkeypatch, prepended):
    """Kills trusting Zip64 count or dropping the locator_abs-56 fallback walk."""
    base = _make_docx(extra=[(f"extra{i}.txt", b"x") for i in range(5)])
    payload = _zip64_prepended_payload(base, 1) if prepended else _zip64_payload(base, 1)
    _refused_pre_open(monkeypatch, payload, 5)


def test_bad_zip64_locator_or_reloff_refuses_corrupt_pre_open(monkeypatch):
    """Kills unbounded fallthrough on bad/missing Zip64 locator/reloff/record shapes."""
    base = _make_docx(extra=[(f"extra{i}.txt", b"x") for i in range(5)])
    zip64 = _zip64_payload(base, 8)
    for payload in (
        _patch_locator(zip64, "diskno", 1),
        _patch_locator(zip64, "disks", 2),
        _patch_locator(zip64, "reloff", len(zip64) * 2),
        _bad_record_sig(zip64),
        _bad_record_sig(_zip64_prepended_payload(base, 8)),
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
    """Kills comment selection that misclassifies a fake EOCD as a quiet bomb.

    Named divergence: raw ZipFile latches the fake EOCD in the comment and sees
    zero entries; preflight selects the comment-consistent EOCD and keeps parity.
    """
    plain = _make_docx()
    payload = _with_comment(plain, comment)
    assert _stdlib_namelist(payload) == []
    baseline = extract(plain, DOCX_TYPE)
    result = extract(payload, DOCX_TYPE)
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


def test_empty_zip_at_negative_cap_refuses_pre_open(monkeypatch):
    """Negative cap refuses even an empty archive before ZipFile; kills an early-cap gap."""
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, mode="w"):
        pass
    _refused_pre_open(monkeypatch, stream.getvalue(), -1)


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
