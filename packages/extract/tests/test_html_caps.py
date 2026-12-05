"""Frame and attribute ceilings: exact cap boundaries, refusals, and per-attr caps."""

from __future__ import annotations

from crawlutron_extract import ExtractLimits, extract


def _iframes(count: int) -> bytes:
    """count iframes on one page, each with a distinguishable src."""
    return b"".join(b'<iframe src="https://example.com/%d"></iframe>' % index for index in range(count))


def _srcdoc_iframes(count: int) -> bytes:
    """One document whose single outer iframe carries count nested iframes."""
    inner = _iframes(count)
    escaped = (
        inner.replace(b"&", b"&amp;").replace(b'"', b"&quot;").replace(b"<", b"&lt;").replace(b">", b"&gt;")
    )
    return b'<iframe srcdoc="' + escaped + b'"></iframe>'


def test_frame_cap_applies_on_the_main_html_path():
    """150 iframes cap at max_frames and report the drop as truncation."""
    result = extract(_iframes(150), "text/html")
    assert len(result.frames) == 100
    assert result.truncated is True
    assert "frames_capped" in result.flags


def test_frame_cap_boundary_is_exact():
    """At the cap every frame survives; one past it drops the surplus, no off-by-one."""
    quiet = extract(_iframes(100), "text/html")
    over = extract(_iframes(101), "text/html")
    assert [frame["src"] for frame in quiet.frames] == [
        f"https://example.com/{index}" for index in range(100)
    ]
    assert quiet.truncated is False
    assert quiet.flags == []
    assert len(over.frames) == 100
    assert over.truncated is True
    assert "frames_capped" in over.flags


def test_srcdoc_nested_frames_enter_the_same_capped_door():
    """Nested srcdoc frames cannot push the total past max_frames."""
    assert len(extract(_srcdoc_iframes(150), "text/html").frames) == 100


def test_frame_attributes_are_capped_at_max_attr_chars():
    """A 5,000-char sandbox arrives at max_attr_chars, not verbatim."""
    sandbox = "s" * 5_000
    html = f'<iframe sandbox="{sandbox}" src="https://example.com/x"></iframe>'.encode()
    result = extract(html, "text/html")
    assert len(result.frames[0]["sandbox"]) == ExtractLimits().max_attr_chars
    assert result.frames[0]["src"] == "https://example.com/x"


def test_field_attributes_are_capped_at_max_attr_chars():
    """A 5,000-char control name and value arrive capped, not verbatim."""
    oversized = "n" * 5_000
    html = f'<form action="/go"><input name="{oversized}" value="{oversized}"></form>'.encode()
    field = extract(html, "text/html").forms[0]["fields"][0]
    assert len(field["name"]) == ExtractLimits().max_attr_chars
    assert len(field["value"]) == ExtractLimits().max_attr_chars


def test_textarea_body_is_capped_at_max_attr_chars():
    """A 5,000-char textarea body is capped while chunks accumulate."""
    html = b"<textarea name=msg>" + b"x" * 5_000 + b"</textarea>"
    field = extract(html, "text/html").forms[0]["fields"][0]
    assert len(field["value"]) == ExtractLimits().max_attr_chars
