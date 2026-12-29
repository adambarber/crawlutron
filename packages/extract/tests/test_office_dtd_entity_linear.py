"""DTD/entity detection must be linear and regex-free (S4b, #2408).

The DOCTYPE/ENTITY refusal is a static-literal scan; it must not route through
the bounded-regex engine (compile_bounded/match_bounded).
"""

from __future__ import annotations

import crawlutron_extract.office as office


def test_has_dtd_or_entities_does_not_use_bounded_regex(monkeypatch):
    """Mutant: reintroduce bounded-regex scan => match_bounded/compile_bounded called."""
    calls: list[object] = []

    def boom(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("bounded regex used on DTD/entity path")

    monkeypatch.setattr(office, "match_bounded", boom)
    monkeypatch.setattr(office, "compile_bounded", boom)

    assert office._has_dtd_or_entities(b"<!DOCTYPE html SYSTEM 'x'>") is True
    assert office._has_dtd_or_entities(b"<!ENTITY foo 'bar'>") is True
    assert office._has_dtd_or_entities(b"<root/>") is False
    assert calls == []


def test_doctype_detected_case_insensitive_and_whitespace_variants():
    assert office._has_dtd_or_entities(b"<!DOCTYPE html>") is True
    assert office._has_dtd_or_entities(b"<!doctype html>") is True
    assert office._has_dtd_or_entities(b"<!DoCtYpE\thtml>") is True
    assert office._has_dtd_or_entities(b"<!DOCTYPE\nhtml>") is True
    assert office._has_dtd_or_entities(b"<!DOCTYPE\rhtml>") is True
    assert office._has_dtd_or_entities(b"<!DOCTYPE\fhtml>") is True
    assert office._has_dtd_or_entities(b"<!DOCTYPE\vhtml>") is True
    assert office._has_dtd_or_entities(b"  \n  <!DOCTYPE root []>") is True


def test_entity_detected_case_insensitive_and_whitespace_variants():
    assert office._has_dtd_or_entities(b"<!ENTITY xxe 'bar'>") is True
    assert office._has_dtd_or_entities(b"<!entity xxe 'bar'>") is True
    assert office._has_dtd_or_entities(b"<!EnTiTy\txxe 'bar'>") is True
    assert office._has_dtd_or_entities(b"<!ENTITY\nxxe 'bar'>") is True
    assert office._has_dtd_or_entities(b"prefix<!ENTITY\rxxe 'bar'>suffix") is True


def test_no_false_positive_on_normal_xml():
    assert office._has_dtd_or_entities(b'<?xml version="1.0"?><root/>') is False
    assert office._has_dtd_or_entities(b"<root><child>text</child></root>") is False
    # Not followed by whitespace: ">" / end-of-token cases must not match.
    assert office._has_dtd_or_entities(b"<!DOCTYPE>") is False
    assert office._has_dtd_or_entities(b"<!ENTITY>") is False
    assert office._has_dtd_or_entities(b"<!DOCTYPE") is False
    assert office._has_dtd_or_entities(b"<!ENTITY") is False
    # Lookalikes without required whitespace after keyword.
    assert office._has_dtd_or_entities(b"<!DOCTYPEx") is False
    assert office._has_dtd_or_entities(b"<!ENTITYx") is False


def test_bytes_decode_replacement_still_detected():
    # Invalid UTF-8 bytes should be replaced, not crash; detection still works.
    payload = b"\xff\xfe<!DOCTYPE html>\x80"
    assert office._has_dtd_or_entities(payload) is True
    payload2 = b"\xff\xfe<!ENTITY x 'y'>\x80"
    assert office._has_dtd_or_entities(payload2) is True
    # And no false positive on broken bytes alone.
    assert office._has_dtd_or_entities(b"\xff\xfe\x80<root/>") is False


def test_large_input_no_timeout_linear_scan():
    # Large benign input: linear scan must complete and return False.
    big = b"<root>" + (b"abcdefghijklmnop" * 200_000) + b"</root>"
    assert office._has_dtd_or_entities(big) is False
    # Large input with marker near the end.
    big2 = b"a" * 2_000_000 + b"<!doctype " + b"b" * 1000
    assert office._has_dtd_or_entities(big2) is True
    big3 = b"a" * 2_000_000 + b"<!entity " + b"b" * 1000
    assert office._has_dtd_or_entities(big3) is True
