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


#: The declared depth ceiling: ``limits.py`` owns the number, the extractor reads it.
_MAX_DEPTH = ExtractLimits().max_dom_depth


def _nested(tag: str, depth: int, inner: bytes = b"") -> bytes:
    """One document nesting ``tag`` to ``depth``, with ``inner`` at the bottom."""
    return f"<{tag}>".encode() * depth + inner + f"</{tag}>".encode() * depth


def test_unclosed_start_tags_stop_at_the_declared_depth():
    """Mutation: deleting the depth check reds this on a 5,000-tag document.

    Measured before the fix: 5,000 unclosed ``<div>`` reported ``truncated=False``.
    """
    result = extract(b"<div>" * 5000, "text/html")
    assert result.truncated is True


def test_the_depth_boundary_is_inclusive():
    """At max_dom_depth every frame is kept; one deeper caps, with no off-by-one."""
    at_cap = extract(_nested("div", _MAX_DEPTH - 1, b"<p>deep</p>"), "text/html")
    over = extract(_nested("div", _MAX_DEPTH, b"<p>deep</p>"), "text/html")
    assert at_cap.truncated is False
    assert at_cap.flags == []
    assert "deep" in at_cap.text
    assert over.truncated is True


def test_a_secret_body_past_the_ceiling_is_withheld_and_reported():
    """Mutation: pushing regardless reds this; the body leaks `hunter2`.

    A secret body deeper than the ceiling can never be bounded, so the rest of the
    document is withheld and the report says the suppression never closed.
    """
    doc = _nested("div", _MAX_DEPTH + 10, b'<textarea name="password">hunter2</textarea><p>after</p>')
    result = extract(doc, "text/html")
    assert "hunter2" not in result.text
    assert "after" not in result.text
    assert "secret_text_unclosed" in result.flags


def test_a_deep_boilerplate_run_past_the_ceiling_is_disclosed():
    """Past the ceiling nesting is unmodelled, so the result says truncated.

    Mutation: deleting the cap reds the truncated assertion on 5,000 unclosed tags.
    """
    result = extract(_nested("nav", _MAX_DEPTH + 10, b"<p>hidden</p>"), "text/html")
    assert result.truncated is True


def test_a_refused_frame_leaves_no_depth_behind():
    """Mutation: counting a refused frame reds this; the trailing text vanishes.

    Ten refused frames that still incremented a counter would leak that depth past
    the closing tags and swallow the paragraph that follows the run.
    """
    doc = _nested("nav", _MAX_DEPTH + 10, b"<p>hidden</p>") + b"<p>after</p>"
    result = extract(doc, "text/html")
    assert "after" in result.text
    assert result.truncated is True


def test_a_link_past_the_depth_ceiling_is_still_collected():
    """The cap bounds the stack, not the collectors: only the frame is refused."""
    doc = _nested("div", _MAX_DEPTH + 1, b'<a href="https://example.com/deep">deep</a>')
    result = extract(doc, "text/html")
    assert [str(link) for link in result.links] == ["https://example.com/deep"]
    assert result.truncated is True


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
