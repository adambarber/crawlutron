"""Body-decode charset header scan: deterministic linear parity and branch coverage."""

from __future__ import annotations

import pytest

from crawlutron.transport.body_decode import decode_body

_BODY = "café".encode()


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        ("text/html; charset=utf-8", "café"),
        ("text/html; charset=latin-1", "cafÃ©"),
        ("text/html; CHARSET=latin-1", "cafÃ©"),
        ("text/html; char\u017fet=latin-1", "cafÃ©"),
        ("text/html; charset=latin-1; foo=bar", "cafÃ©"),
        ("text/html; charset=; charset=utf-8", "café"),
        ("text/html; charset=", "café"),
        ("text/html; charset=;x", "café"),
        ("text/html; charset", "café"),
        ("text/html", "café"),
        ("text/html; xcharset=latin-1", "cafÃ©"),
    ],
)
def test_declared_charset_scan_like_retired_regex(content_type, expected):
    """First case-insensitive ``charset=<non-semicolon>`` match drives decoding."""
    assert decode_body(_BODY, content_type) == expected


def test_decode_body_without_content_type_defaults_to_utf8():
    """No content type skips the declared-charset scan and uses the utf-8 default."""
    assert decode_body(_BODY, None) == "café"
