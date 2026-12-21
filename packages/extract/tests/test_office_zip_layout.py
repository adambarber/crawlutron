"""Zip preflight layout tests: ZipFile start_dir arithmetic, unconditional Zip64, damage family."""

from __future__ import annotations

import struct
import zipfile

import pytest

from crawlutron_extract import Quality, extract
from crawlutron_extract.office_zip import open_zip
from tests._office_container_harnesses import DOCX_TYPE, _make_docx
from tests._office_zip_harnesses import (
    _accepted_medium,
    _assert_open_zip_namelist_matches_stdlib,
    _asymmetric_cd_only_zip,
    _cd_offset,
    _cd_only_zip,
    _eocd_offset,
    _fake_eocd_in_payload,
    _invalid_utf8_name_zip,
    _patch_central,
    _patch_eocd_cd_size,
    _patch_eocd_fields,
    _patch_zipfile_spy,
    _refused,
    _refused_pre_open,
    _single_entry_docx,
    _stdlib_namelist,
    _valid_archive_shapes,
    _with_comment,
    _zip64_prepended_payload,
    _zip64_sentinel_free_payload,
)

_VALID_SHAPES = _valid_archive_shapes()


@pytest.mark.parametrize(
    ("records", "cap"),
    [(3_000, 1_000), (150_000, 10_000)],
    ids=["3k", "150k"],
)
def test_asymmetric_layout_refuses_pre_open(monkeypatch, records, cap):
    """Kills walking eocd cd_offset instead of ZipFile's start_dir = location - size_cd."""
    _refused_pre_open(monkeypatch, _asymmetric_cd_only_zip(records), cap)


def test_asymmetric_range_matches_stdlib_zipfile_parse(monkeypatch):
    """Reference-vs-refusal row: real ZipFile parses the dense EOF CD; production refuses cap 5."""
    payload = _asymmetric_cd_only_zip(8, 1)
    assert len(_stdlib_namelist(payload)) == 8
    _refused_pre_open(monkeypatch, payload, 5)


@pytest.mark.parametrize(("label", "payload"), _VALID_SHAPES, ids=[label for label, _ in _VALID_SHAPES])
def test_valid_shapes_parse_like_stdlib_zipfile(label, payload):
    """Production extraction parity for wrapper shapes; real ZipFile parses the same names."""
    assert _stdlib_namelist(payload) == _stdlib_namelist(_single_entry_docx())
    _accepted_medium(payload)


@pytest.mark.parametrize(("label", "payload"), _VALID_SHAPES, ids=[label for label, _ in _VALID_SHAPES])
def test_open_zip_namelist_equals_real_zipfile(label, payload):
    """Differential oracle: production open_zip(...).namelist() == real ZipFile namelist."""
    _assert_open_zip_namelist_matches_stdlib(payload)


@pytest.mark.parametrize("entries_total", [0, 1, 60_000], ids=["zero", "one", "high-count"])
def test_fake_eocd_in_payload_trailing_bytes_matches_real_zipfile(entries_total):
    """Kills old comment_len-to-EOF preference and fake high-count refusal (M15)."""
    payload = _fake_eocd_in_payload(entries_total)
    _assert_open_zip_namelist_matches_stdlib(payload)
    plain = extract(_single_entry_docx(), DOCX_TYPE)
    result = extract(payload, DOCX_TYPE)
    assert result.quality == plain.quality == Quality.MEDIUM
    assert result.flags == plain.flags == []
    assert result.text == plain.text == "Hello World"


def test_malformed_candidate_chain_beyond_bound_refuses_corrupt(monkeypatch):
    """Kills removing the bounded EOCD candidate evaluation limit (M16)."""
    bad_fake = struct.pack("<4s4H2LH", b"PK\x05\x06", 1, 0, 0, 0, 0, 0, 0)
    payload = _with_comment(_single_entry_docx(), bad_fake * 8)
    _refused_pre_open(monkeypatch, payload, 5, flag="corrupt_container")


def test_open_zip_refusals_map_to_exact_catalog_flags():
    """Kills catalog-code drift in the private refusal enum (M18); str mapping keeps flags."""
    corrupt = open_zip(b"", 5)
    assert corrupt.archive is None
    corrupt_refusal = corrupt.refusal
    assert corrupt_refusal is not None
    assert str(corrupt_refusal) == "corrupt_container"
    bomb = open_zip(_single_entry_docx(), 0)
    assert bomb.archive is None
    bomb_refusal = bomb.refusal
    assert bomb_refusal is not None
    assert str(bomb_refusal) == "zip_bomb_refused"


def test_extract_corrupt_flag_is_exact_str_boundary():
    """Boundary row: public extract refusal flag is exact str; kills deleting
    str() at frame_office_container (M19)."""
    result = extract(b"", DOCX_TYPE)
    assert result.quality == Quality.FAILED
    assert result.flags == ["corrupt_container"]
    assert type(result.flags[0]) is str


def test_eocd_at_last_record_offset_keeps_start_dir_in_content():
    """Flow proof: max candidate offset bounds start_dir; kills start_dir <= 0 boundary mutant (M17)."""
    outcome = open_zip(_cd_only_zip(2, 2), 5)
    assert outcome.refusal is None
    archive = outcome.archive
    assert archive is not None
    assert archive.namelist() == ["", ""]
    archive.close()


def test_valid_archive_constructs_zipfile_exactly_once(monkeypatch):
    """Exact spy row: an accepted archive opens exactly one ZipFile."""
    payload = _single_entry_docx()
    calls = _patch_zipfile_spy(monkeypatch)
    _accepted_medium(payload)
    assert len(calls) == 1


def test_start_dir_bounds_refuse_corrupt_pre_open(monkeypatch):
    """Both start_dir boundary directions: negative start_dir and negative concat."""
    base = _make_docx()
    payloads = (
        _patch_eocd_cd_size(base, _eocd_offset(base) + 1),
        _patch_eocd_fields(base, cd_offset=_cd_offset(base) + 1),
    )
    for payload in payloads:
        _refused_pre_open(monkeypatch, payload, 20, flag="corrupt_container")


def test_eocd_disk_fields_refuse_corrupt_pre_open(monkeypatch):
    """Named narrowing: multi-disk EOCD disk fields are refused before ZipFile."""
    base = _make_docx()
    for payload in (_patch_eocd_fields(base, disk=1), _patch_eocd_fields(base, cd_disk=1)):
        _refused_pre_open(monkeypatch, payload, 20, flag="corrupt_container")


def test_prepended_archive_data_is_accepted_and_refused_pre_open(monkeypatch):
    """Preserves Python's concat support: positive prepended data is walked and accepted."""
    payload = b"PREPENDED!" + _make_docx()
    _accepted_medium(payload)
    _refused_pre_open(monkeypatch, payload, 2)


def test_prepended_zip64_fallback_is_accepted():
    """Valid prepended Zip64 archive resolves the adjacent record and extracts."""
    _accepted_medium(_zip64_prepended_payload(_make_docx(), 3))


def test_sentinel_free_eocd_with_valid_zip64_is_accepted():
    """Kills ignoring a valid Zip64 locator when EOCD carries ordinary matching fields."""
    _accepted_medium(_zip64_sentinel_free_payload(_single_entry_docx(), 1))
    _accepted_medium(_zip64_sentinel_free_payload(_make_docx(), 3))


def test_sentinel_free_zip64_walks_lying_low_count(monkeypatch):
    """Kills trusting ordinary EOCD counts while a valid Zip64 record carries the layout."""
    base = _make_docx(extra=[(f"extra{i}.txt", b"x") for i in range(5)])
    _refused_pre_open(monkeypatch, _zip64_sentinel_free_payload(base, 1), 5)


def test_sentinel_free_zip64_100_record_contradiction_refuses_corrupt(monkeypatch):
    """Kills skipping the Zip64 locator on a 100-record directory with ordinary EOCD."""
    payload = _zip64_sentinel_free_payload(_cd_only_zip(100, 100), 100)
    payload = _patch_eocd_fields(payload, entries=1)
    _refused_pre_open(monkeypatch, payload, 1_000, flag="corrupt_container")


def test_zip64_contradictory_range_refuses_corrupt_pre_open(monkeypatch):
    """Kills preferring ordinary EOCD range over a contradicting valid Zip64 record."""
    payload = _patch_eocd_fields(_zip64_sentinel_free_payload(_make_docx(), 3), cd_offset=0)
    _refused_pre_open(monkeypatch, payload, 20, flag="corrupt_container")


def test_sentinel_free_zip64_field_contradictions_refuse_corrupt_pre_open(monkeypatch):
    """Named narrowing: EOCD fields contradicting the valid Zip64 record refuse pre-open."""
    payload = _zip64_sentinel_free_payload(_make_docx(), 3)
    for patched in (
        _patch_eocd_fields(payload, entries_disk=2),
        _patch_eocd_fields(payload, entries_total=2),
        _patch_eocd_cd_size(payload, 1),
    ):
        _refused_pre_open(monkeypatch, patched, 20, flag="corrupt_container")


def test_max_supported_extract_version_is_accepted():
    """Boundary row: extract_version 63 is accepted; kills >/= off-by-one."""
    _accepted_medium(_patch_central(_make_docx(), 6, "<B", zipfile.MAX_EXTRACT_VERSION))


def test_unsupported_extract_version_refuses_corrupt_pre_open(monkeypatch):
    """Kills letting ZipFile raise NotImplementedError for extract_version > 63."""
    payload = _patch_central(_make_docx(), 6, "<B", 64)
    _refused_pre_open(monkeypatch, payload, 20, flag="corrupt_container")


def test_invalid_utf8_flagged_name_refuses_corrupt_pre_open(monkeypatch):
    """Kills letting ZipFile raise UnicodeDecodeError for an invalid UTF-8 flagged name."""
    payload = _invalid_utf8_name_zip(_make_docx())
    _refused_pre_open(monkeypatch, payload, 20, flag="corrupt_container")


@pytest.mark.parametrize(
    "error",
    [
        zipfile.BadZipFile("bad zip"),
        OSError("io damage"),
        NotImplementedError("bad version"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad name"),
        struct.error("bad struct"),
        EOFError("truncated"),
    ],
    ids=["bad-zip", "os", "not-implemented", "unicode", "struct", "eof"],
)
def test_constructor_input_damage_maps_to_corrupt(monkeypatch, error):
    """Kills any narrower constructor family letting input-damage exceptions escape."""
    payload = _make_docx()
    calls: list[tuple[object, ...]] = []

    def boom(*args, **kwargs):
        calls.append(args)
        raise error

    monkeypatch.setattr(zipfile, "ZipFile", boom)
    _refused(payload, "corrupt_container")
    assert len(calls) == 1


def test_unexpected_constructor_fault_surfaces(monkeypatch):
    """Kills a broad except Exception swallowing programmer faults."""
    payload = _make_docx()

    def boom(*args, **kwargs):
        raise RuntimeError("programmer fault")

    monkeypatch.setattr(zipfile, "ZipFile", boom)
    with pytest.raises(RuntimeError):
        open_zip(payload, 20)


def test_constructor_plain_value_error_surfaces(monkeypatch):
    """Kills a broad ValueError catch: plain ValueError is a programmer fault, not damage."""
    payload = _make_docx()

    def boom(*args, **kwargs):
        raise ValueError("programmer fault")

    monkeypatch.setattr(zipfile, "ZipFile", boom)
    with pytest.raises(ValueError, match="programmer fault"):
        open_zip(payload, 20)


def test_trailing_garbage_after_eocd_is_tolerated():
    """Restores trailing-garbage tolerance: validated EOCD end truncates the ZipFile view."""
    plain = _make_docx()
    for payload in (plain + b"trailing garbage", _with_comment(plain, b"comment") + b"trailing garbage"):
        result = extract(payload, DOCX_TYPE)
        assert result.quality == Quality.MEDIUM
        assert result.flags == []
        assert "Hello World" in result.text
