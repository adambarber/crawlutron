"""Receipt HMAC keyring: typed parsing, hostile-input refusals, and secret containment."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import cast

import pytest

from crawlutron.config.env_reader_keys import RECOGNIZED_ENV_NAMES
from crawlutron.config.receipt_keyring import ReceiptKeyring, parse_receipt_keyring
from crawlutron.config.settings import CrawlerSettings, setting_field_keys
from crawlutron.safety.json_safe import (
    ParseRefused,
    json_default,
    parse_json,
    redacted_marker,
    redacted_projection,
)
from tests._log_sink import service_json_sink, sink_text

_KEY_ID = "2026-12"
_TEST_VAL_1 = "receipt-secret-0123456789abcdef-ghijkl"
_TEST_VAL_12 = "fallback-secret-zzzzzzzzzzzzzzzzzzzz-000"
_OTHER_ID = "old.key-1_a"
_MARKER = "SUPERSECRETMARKER0123456789abcdef"
_KEYRING_KNOB = "CRAWLUTRON_RECEIPT_HMAC_KEYRING"
_ACTIVE_KNOB = "CRAWLUTRON_RECEIPT_ACTIVE_KEY_ID"


def _keyring_text(mapping: Mapping[str, object]) -> str:
    return json.dumps(mapping)


def _valid_text() -> str:
    return _keyring_text({_KEY_ID: _TEST_VAL_1, _OTHER_ID: _TEST_VAL_12})


def _refusal(keyring: str, active: str) -> str:
    with pytest.raises(ValueError) as caught:
        parse_receipt_keyring(keyring, active)
    return str(caught.value)


def test_blank_keyring_and_blank_active_parse_disabled():
    """Both blank is the documented disabled state; kills an accidental required keyring."""
    for keyring, active in (("", ""), ("   ", ""), ("", "\t"), (" \n", " ")):
        parsed = parse_receipt_keyring(keyring, active)
        assert isinstance(parsed, ReceiptKeyring)
        assert parsed.enabled is False
        assert parsed.active_key_id == ""
        assert parsed.key_ids == ()
        assert parsed.secret_for(_KEY_ID) is None


def test_valid_keyring_exposes_named_accessors_and_hides_secret_from_repr():
    """Secrets leave only through secret_for; repr/serialization never carry one."""
    parsed = parse_receipt_keyring(_valid_text(), _KEY_ID)
    assert parsed.enabled is True
    assert parsed.active_key_id == _KEY_ID
    assert parsed.secret_for(_KEY_ID) == _TEST_VAL_1
    assert parsed.secret_for(_OTHER_ID) == _TEST_VAL_12
    assert parsed.secret_for("missing") is None
    assert parsed.active_secret() == _TEST_VAL_1
    assert parsed.key_ids == tuple(sorted((_KEY_ID, _OTHER_ID)))
    assert _TEST_VAL_1 not in repr(parsed)
    assert _TEST_VAL_12 not in repr(parsed)
    assert _TEST_VAL_1 not in str(parsed)
    rendered = json.dumps(parsed, default=json_default)
    assert _TEST_VAL_1 not in rendered and _TEST_VAL_12 not in rendered


def test_boundary_key_ids_and_secret_byte_lengths_are_accepted():
    """1/64-char ids and 32/4096-byte secrets sit on the admitted boundary."""
    one_char = {_KEY_ID: "x" * 32}
    assert parse_receipt_keyring(_keyring_text(one_char), _KEY_ID).secret_for(_KEY_ID) == "x" * 32
    long_id = "A" * 64
    max_secret = "\u00e9" * 2048
    assert len(max_secret.encode("utf-8")) == 4096
    parsed = parse_receipt_keyring(_keyring_text({long_id: max_secret}), long_id)
    assert parsed.active_key_id == long_id
    assert parsed.secret_for(long_id) == max_secret
    chars_id = "aZ0._-"
    assert parse_receipt_keyring(_keyring_text({chars_id: "y" * 40}), chars_id).enabled


@pytest.mark.parametrize(
    "keyring",
    [
        "{",
        "not json",
        "[]",
        '"text"',
        "42",
        "null",
        "true",
    ],
)
def test_malformed_or_non_object_keyring_refuses(keyring):
    """Malformed and non-object JSON both refuse; kills a best-effort parser."""
    message = _refusal(keyring, _KEY_ID)
    assert "receipt keyring" in message


@pytest.mark.parametrize(
    "keyring",
    [
        _keyring_text({_KEY_ID: _TEST_VAL_1})[:-1] + f',"{_KEY_ID}":"{_MARKER}"' + "}",
        '{"' + _KEY_ID + '":"' + _TEST_VAL_1 + '","\\u0032' + '026-12":"' + _MARKER + '"}',
        '{"' + _KEY_ID + '":"' + _TEST_VAL_1 + '","2026-1\\u0032":"' + _MARKER + '"}',
        '{"nested":{"x":"' + _MARKER + '","x":"' + _MARKER + '"}}',
    ],
)
def test_duplicate_key_ids_refuse_including_unicode_escaped_spellings(keyring):
    """Duplicate JSON keys fail closed at every nesting depth; kills last-wins"""
    message = _refusal(keyring, _KEY_ID)
    assert "duplicate" in message
    assert _MARKER not in message
    assert _TEST_VAL_1 not in message


def test_parse_json_duplicate_refusal_is_opt_in_and_default_is_unchanged():
    """The duplicate door only fires when requested; kills a global behavior flip."""
    duplicate = '{"a": 1, "\\u0061": 2}'
    assert parse_json(duplicate, expected=dict, max_depth=4) == {"a": 2}
    with pytest.raises(ParseRefused) as caught:
        parse_json(duplicate, expected=dict, max_depth=4, refuse_duplicate_keys=True)
    message = str(caught.value)
    assert "duplicate" in message
    assert "\\u0061" not in message


def test_parse_json_duplicate_refusal_reaches_nested_objects():
    """A nested duplicate is still a duplicate document; kills top-level-only detection."""
    with pytest.raises(ParseRefused) as caught:
        parse_json('{"a": {"b": 1, "b": 2}}', expected=dict, max_depth=4, refuse_duplicate_keys=True)
    assert "duplicate" in str(caught.value)


@pytest.mark.parametrize(
    "value",
    [
        1,
        None,
        True,
        [],
        {},
        ["x" * 40],
        {"s": "x" * 40},
    ],
)
def test_non_string_secret_refuses(value):
    """Every JSON shape but a string is refused as a secret value."""
    message = _refusal(_keyring_text({_KEY_ID: value}), _KEY_ID)
    assert "secret" in message


@pytest.mark.parametrize(
    ("secret", "admitted"),
    [
        ("", False),
        ("x" * 31, False),
        ("x" * 32, True),
        ("x" * 4096, True),
        ("x" * 4097, False),
        ("\u00e9" * 15, False),
        ("\u00e9" * 16, True),
        ("\u00e9" * 2048, True),
        ("\u00e9" * 2049, False),
    ],
)
def test_secret_utf8_byte_bounds(secret, admitted):
    """Secrets are opaque UTF-8 with a 32..4096 byte window; no hex spelling rule."""
    if admitted:
        parsed = parse_receipt_keyring(_keyring_text({_KEY_ID: secret}), _KEY_ID)
        assert parsed.secret_for(_KEY_ID) == secret
    else:
        message = _refusal(_keyring_text({_KEY_ID: secret}), _KEY_ID)
        assert "32" in message and "4096" in message
        if secret:
            assert secret not in message


def test_lone_surrogate_secret_refuses_without_echo():
    """A secret that cannot encode as UTF-8 refuses; the text never reaches the message."""
    lone = "x" * 31 + chr(0xD800)
    message = _refusal(_keyring_text({_KEY_ID: lone}), _KEY_ID)
    assert "surrogate" in message or "UTF-8" in message
    assert "x" * 31 not in message


@pytest.mark.parametrize(
    ("keyring", "active"),
    [
        ("", _KEY_ID),
        ("   ", _KEY_ID),
        (_valid_text(), ""),
        (_valid_text(), "   "),
        ("{}", ""),
        ("{}", _KEY_ID),
        (_valid_text(), "missing-id"),
        (_valid_text(), _KEY_ID + " "),
    ],
)
def test_blank_pairing_and_active_mismatch_refuse(keyring, active):
    """Half-configured signing fails closed instead of silently disabling."""
    message = _refusal(keyring, active)
    assert _TEST_VAL_1 not in message and _TEST_VAL_12 not in message


@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "a" * 65,
        "has space",
        "slash/id",
        "colon:id",
        "bad!id",
        "unic\u00f6de",
        "ctrl\tchar",
        "line\nbreak",
        "nul\u0000byte",
        _MARKER + "!",
    ],
)
def test_bad_key_id_shapes_refuse_without_echoing_the_id(bad_id):
    """Key ids are 1..64 chars of [A-Za-z0-9._-]; refusal names the rule, not the value."""
    message = _refusal(_keyring_text({bad_id: _TEST_VAL_1}), bad_id or "active")
    assert "key id" in message
    assert _TEST_VAL_1 not in message
    if bad_id:
        assert bad_id not in message


def test_oversized_keyring_document_refuses_at_the_json_byte_cap():
    """The existing JSON byte cap bounds the keyring input before parsing."""
    oversized = '{"a":"' + "x" * (4 * 1024 * 1024 + 1) + '"}'
    message = _refusal(oversized, "a")
    assert "byte cap" in message
    assert "x" * 64 not in message


def test_non_text_keyring_inputs_refuse_without_echoing_payload():
    """Direct non-str inputs refuse; a refusal never prints the object."""
    for raw, active in ((None, _KEY_ID), (_MARKER, None), (123, _KEY_ID)):
        with pytest.raises(ValueError) as caught:
            parse_receipt_keyring(cast("str", raw), cast("str", active))
        assert _MARKER not in str(caught.value)


def _valid_env() -> dict[str, str]:
    return {_KEYRING_KNOB: _valid_text(), _ACTIVE_KNOB: _KEY_ID}


def test_settings_parse_keyring_once_and_fail_closed_at_construction():
    """Valid settings cache the parsed keyring; invalid settings refuse at construction."""
    settings = CrawlerSettings.from_mapping(_valid_env())
    assert settings.receipt_hmac_keyring == _valid_text()
    assert settings.receipt_active_key_id == _KEY_ID
    parsed = settings.receipt_keyring
    assert parsed.enabled and parsed.secret_for(_KEY_ID) == _TEST_VAL_1
    assert settings.receipt_keyring is parsed

    for keyring, active in (
        ("{", _KEY_ID),
        (_valid_text(), "other"),
        (_keyring_text({_KEY_ID: "short"}), _KEY_ID),
    ):
        with pytest.raises(ValueError):
            CrawlerSettings.from_mapping({_KEYRING_KNOB: keyring, _ACTIVE_KNOB: active})
        with pytest.raises(ValueError):
            CrawlerSettings(receipt_hmac_keyring=keyring, receipt_active_key_id=active)


def test_env_reader_manifest_and_field_keys_include_both_receipt_knobs():
    """The generated reader manifest and settings field keys know both new knobs."""
    assert {_KEYRING_KNOB, _ACTIVE_KNOB} <= set(RECOGNIZED_ENV_NAMES)
    assert {_KEYRING_KNOB, _ACTIVE_KNOB} <= setting_field_keys()


def test_secret_redaction_across_repr_projection_logs_and_refusals(tmp_path):
    """A receipt secret never reaches repr, redacted_projection, a JSON log sink, or a refusal."""
    settings = CrawlerSettings.from_mapping(_valid_env())
    assert _TEST_VAL_1 not in repr(settings)
    assert _TEST_VAL_1 not in repr(settings.receipt_keyring)
    projection = redacted_projection(settings)
    assert projection["receipt_hmac_keyring"] == redacted_marker()
    assert _TEST_VAL_1 not in json.dumps(projection)
    rendered = json.dumps(settings, default=json_default)
    assert _TEST_VAL_1 not in rendered
    with service_json_sink(tmp_path / "receipts.jsonl") as log_file:
        logger = logging.getLogger("crawlutron.test.receipts")
        logger.warning("settings", extra={"settings": settings})
        logger.warning("keyring", extra={"keyring": settings.receipt_keyring})
        logger.warning("refusal", extra={"error": _refusal(_keyring_text({_KEY_ID: _MARKER}), "missing")})
        sink = sink_text(log_file)
    assert _TEST_VAL_1 not in sink
    assert _MARKER not in sink
    assert "settings" in sink
