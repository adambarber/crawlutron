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


def test_a_refused_boilerplate_body_never_reaches_the_text():
    """Mutation: refusing a frame without counting it reds this; LEAK appears in text.

    A script past the ceiling is still boilerplate: its body is parsed by no prose
    pass, and the paragraph after it survives because the end tag unwinds it.
    """
    doc = _nested("div", _MAX_DEPTH + 5, b"<script>var token = 'LEAK';</script><p>after</p>")
    result = extract(doc, "text/html")
    assert "LEAK" not in result.text
    assert "after" in result.text
    assert result.truncated is True


def test_a_script_body_inside_main_never_reaches_the_text():
    """Mutation: deleting the raw-text guard reds this; the JS source reaches `text`.

    ``_in_main`` exists so main prose is never suppressed, but a script body is not
    prose: it is withheld wherever it sits, including inside ``<main>``.
    """
    html = b"<main><p>body</p><script>var t = 'SECRETJS';</script></main>"
    result = extract(html, "text/html")
    assert "body" in result.text
    assert "SECRETJS" not in result.text


def test_a_sibling_heavy_list_is_still_fully_extracted():
    """Mutation: removing the ceiling reds the first assert; the cap is the contract.

    Unclosed ``<li>`` siblings count as open frames, so a long list reports
    ``truncated``; every link and item text still arrives (measured, not assumed).
    """
    items = b"".join(b'<li>Item %d <a href="/p%d">x</a> tail%d' % (i, i, i) for i in range(200))
    result = extract(b"<main><ul>" + items + b"</ul></main>", "text/html", url="http://example.com/")
    assert result.truncated is True
    assert len(result.links) == 200
    assert "tail199" in result.text


def test_the_depth_boundary_is_inclusive():
    """At max_dom_depth every frame is kept; one deeper caps, with no off-by-one."""
    at_cap = extract(_nested("div", _MAX_DEPTH - 1, b"<p>deep</p>"), "text/html")
    over = extract(_nested("div", _MAX_DEPTH, b"<p>deep</p>"), "text/html")
    assert at_cap.truncated is False
    assert at_cap.flags == []
    assert "deep" in at_cap.text
    assert over.truncated is True


def test_a_secret_body_past_the_ceiling_is_withheld_until_it_closes():
    """Mutation: counting no depth for a refused frame reds this; `hunter2` leaks.

    The refused frame suppresses until its end tag, so the trailing paragraph
    survives and `secret_text_unclosed` stays off because the control closed.
    """
    doc = _nested("div", _MAX_DEPTH + 10, b'<textarea name="password">hunter2</textarea><p>after</p>')
    result = extract(doc, "text/html")
    assert "hunter2" not in result.text
    assert "after" in result.text
    assert "secret_text_unclosed" not in result.flags
    assert result.truncated is True


def test_a_secret_body_past_the_ceiling_that_never_closes_is_reported():
    """Mutation: dropping the depth check reds this; the never-closed flag goes off.

    A refused secret control with no end tag keeps suppressing to document end, so
    `secret_text_unclosed` keeps the meaning the README gives it.
    """
    doc = _nested("div", _MAX_DEPTH + 10, b'<textarea name="password">hunter2')
    result = extract(doc, "text/html")
    assert "hunter2" not in result.text
    assert "secret_text_unclosed" in result.flags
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
