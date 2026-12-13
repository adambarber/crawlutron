"""Frame and attribute ceilings: exact cap boundaries, refusals, and per-attr caps."""

from __future__ import annotations

from crawlutron_extract import ExtractLimits, extract
from crawlutron_extract.html_dom import build_dom
from crawlutron_extract.html_pass import _HTMLExtractor
from crawlutron_extract.html_refused import RefusedFrames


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


#: The ceiling in ``limits.py``, pinned: reading it back would let a ceiling change pass.
_MAX_DEPTH = 50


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
    """At max_dom_depth every frame is kept; the next one caps, with no off-by-one.

    Mutation: an off-by-one in the ceiling reds the exact-cap arm; deleting the
    check reds the over arm. Both fixtures count frames, not paragraphs.
    """
    under = extract(_nested("div", _MAX_DEPTH - 1, b"<p>deep</p>"), "text/html")
    exact = extract(_nested("div", _MAX_DEPTH, b""), "text/html")
    over = extract(_nested("div", _MAX_DEPTH + 1, b""), "text/html")
    assert under.truncated is False
    assert "deep" in under.text
    assert exact.truncated is False
    assert exact.flags == []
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
    `secret_text_unclosed` keeps its README meaning and the prose after it is withheld.
    """
    doc = _nested("div", _MAX_DEPTH + 10, b'<textarea name="password">hunter2') + b"<p>after</p>"
    result = extract(doc, "text/html")
    assert "hunter2" not in result.text
    assert "after" not in result.text
    assert "secret_text_unclosed" in result.flags


def test_a_deep_boilerplate_run_past_the_ceiling_is_disclosed():
    """Past the ceiling nesting is unmodelled, so the result says truncated.

    Mutation: deleting the cap reds this, because 60 nested tags pass the ceiling.
    """
    result = extract(_nested("nav", _MAX_DEPTH + 10, b"<p>hidden</p>"), "text/html")
    assert result.truncated is True


def test_a_refused_frame_leaves_no_depth_behind():
    """Mutation: skipping the release in ``_close_refused`` reds this; the tail vanishes.

    Ten refused frames whose end tags never release their counter leak that depth past
    the closing tags and swallow the paragraph that follows the run.
    """
    doc = _nested("nav", _MAX_DEPTH + 10, b"<p>hidden</p>") + b"<p>after</p>"
    result = extract(doc, "text/html")
    assert "after" in result.text
    assert result.truncated is True


def test_a_link_past_the_depth_ceiling_is_still_collected():
    """Mutation: returning right after a refused frame reds this; the link is lost.

    The cap bounds the stack, not the collectors: only the frame is refused, so a link
    opened inside it still reaches `result.links` while the frame's body is withheld.
    """
    doc = _nested("div", _MAX_DEPTH + 1, b'<a href="https://example.com/deep">deep</a>')
    result = extract(doc, "text/html")
    assert [str(link) for link in result.links] == ["https://example.com/deep"]
    assert result.truncated is True


def test_closing_a_kept_frame_releases_the_refused_frame_it_encloses():
    """Mutation: dropping the release in ``_pop_tail`` reds this; `after` is withheld.

    The refused nav was opened inside the kept div, so that div's end tag closes the
    nav's suppression exactly as a kept nav's would; only the refusal is recorded.
    """
    extractor = _HTMLExtractor(ExtractLimits(max_dom_depth=4))
    extractor.feed("<div>" * 4 + "<nav>hidden</div><p>after</p>")
    extractor.close()
    result = extractor.result()
    assert "hidden" not in result["text"]
    assert "after" in result["text"]
    assert extractor._refused.by_tag == {}
    assert extractor._boilerplate_depth == 0


def test_a_refused_option_releases_every_count_it_folded():
    """Mutation: releasing a folded entry once reds this; `after` is withheld.

    Two unclosed options fold into one entry with count 2, so the select's drain must
    release each count or the secret depth outlives the closed control.
    """
    doc = _nested("div", _MAX_DEPTH, b'<select name="password"><option>a<option>b</select><p>after</p>')
    result = extract(doc, "text/html")
    assert "after" in result.text
    assert "secret_text_unclosed" not in result.flags


def test_a_flood_of_distinct_tags_stays_bounded():
    """Mutation: keying every tag reds this; the map would grow with the document.

    Past the ceiling a document of distinct element names folds into one shared
    bucket per signature, so the tag dimension cannot carry the input size.
    """
    extractor = _HTMLExtractor(ExtractLimits(max_dom_depth=4))
    extractor.feed("<div>" * 4 + "".join(f"<x{i}>" for i in range(1_000)))
    folded = [entry for entries in extractor._refused.by_tag.values() for entry in entries.values()]
    assert len(extractor._refused.by_tag) <= 65
    assert sum(entry["count"] for entry in folded) == 1_000


def test_a_refused_option_does_not_keep_suppression_past_its_select():
    """Mutation: draining only kept option frames reds this; the page tail vanishes.

    Past the ceiling both select and option are refused, so the omitted `</option>`
    must be drained where the kept-frame path drains its option.
    """
    doc = _nested("div", _MAX_DEPTH + 1, b'<select name="password"><option>hunter2</select><p>after</p>')
    result = extract(doc, "text/html")
    assert "hunter2" not in result.text
    assert "after" in result.text
    assert "secret_text_unclosed" not in result.flags


def test_a_depth_refusal_names_its_reason():
    """Mutation: setting only ``_truncated`` reds this; the refusal keeps no reason.

    An over-nested page is distinguishable from a text or frame cap by its flag row.
    """
    result = extract(b"<div>" * (_MAX_DEPTH + 1), "text/html")
    assert result.truncated is True
    assert "dom_depth_refused" in result.flags


def test_a_flood_of_refused_frames_costs_one_entry():
    """Mutation: storing each refused frame reds this; the cap would not bound memory.

    The ceiling bounds memory as well as depth, so refused frames of one tag and
    suppression signature fold into a count rather than refilling the stack.
    """
    extractor = _HTMLExtractor(ExtractLimits())
    extractor.feed("<div>" * 20_000)
    entries = extractor._refused.by_tag["div"]
    assert len(entries) == 1
    assert sum(entry["count"] for entry in entries.values()) == 20_000 - _MAX_DEPTH


def test_a_flood_that_alternates_signatures_stays_bounded():
    """Mutation: folding only against the newest entry reds this; entries grow per tag.

    Two suppression signatures alternate, so a newest-entry comparison appends one entry
    per frame; the map holds one count per signature however long the document runs.
    """
    extractor = _HTMLExtractor(ExtractLimits())
    extractor.feed("<div>" * _MAX_DEPTH + ('<div role="navigation">' + "<div>") * 5_000)
    entries = extractor._refused.by_tag["div"]
    assert len(entries) <= 2
    assert sum(entry["count"] for entry in entries.values()) == 10_000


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


def _full_document(total_depth: int) -> str:
    """A full document whose open start-tag depth is exactly ``total_depth``."""
    inner = total_depth - 2
    body = "<div>" * inner + "</div>" * inner
    return "<!doctype html><html><body>" + body + "</body></html>"


def test_both_openers_read_one_depth_ceiling():
    """Mutation: moving the one shared boundary reds this on the ``ceiling + 1`` arm.

    Both openers read ``limits.depth_exceeded``; an opener whose ceiling disagrees reds the equality.
    """
    for ceiling in (ExtractLimits().max_dom_depth, 4):
        limits = ExtractLimits(max_dom_depth=ceiling)
        for depth in (ceiling - 1, ceiling, ceiling + 1):
            document = _full_document(depth)
            _, dom_truncated, _ = build_dom(document, limits.max_dom_nodes, ceiling)
            extractor = _HTMLExtractor(limits)
            extractor.feed(document)
            extractor.close()
            assert dom_truncated == extractor.result()["truncated"], (ceiling, depth)
            assert dom_truncated is (depth > ceiling), (ceiling, depth)


def test_a_distinct_tag_flood_cannot_swallow_a_secret_control():
    """Mutation: folding a suppression frame at the tag cap reds ``filler=64``.

    At 64 depth-free tags the refused ``<textarea>`` was folded into the shared bucket, so
    its own end tag could not find it: ``text=''`` and a false ``secret_text_unclosed``.
    """
    for filler in (63, 64):
        tags = b"".join(b"<x%d>" % index for index in range(filler))
        inner = tags + b'<textarea name="password">hunter2</textarea><p>after</p>'
        result = extract(_nested("div", _MAX_DEPTH, inner), "text/html")
        assert "hunter2" not in result.text, filler
        assert "after" in result.text, filler
        assert "secret_text_unclosed" not in result.flags, filler
        assert result.truncated is True


def _refused_frame(seq: int, *, secret: bool = False) -> dict:
    """One refused frame as the streaming pass builds it, with just the fold's dimensions."""
    return {"seq": seq, "boilerplate": not secret, "main": False, "secret_text": secret, "raw_text": False}


def _folded(fold: RefusedFrames) -> int:
    """Every recorded frame, whether it kept its own bucket or folded into the shared one."""
    return sum(entry["count"] for entries in fold.by_tag.values() for entry in entries.values())


def test_a_hostile_tag_flood_stays_inside_the_tag_ceiling():
    """Mutation: deleting the ceiling bound reds this; the eviction is the tiny-limit row's kill.

    A page can open unlimited distinct boilerplate tags past the ceiling, and each is
    released by position, so the fold may evict its bucket and still release every frame.
    """
    fold = RefusedFrames()
    peak = 0
    for seq in range(200):
        fold.record(f"t{seq}", _refused_frame(seq))
        peak = max(peak, len(fold.by_tag))
    assert peak <= fold.limit
    assert _folded(fold) == 200


def test_a_hostile_tag_flood_leaves_a_secret_control_releasable():
    """Mutation: the pre-fix fold reds both arms; the refused secret body never closed.

    Taking the shared bucket whenever the map is full swallowed the open ``<textarea>``, so
    its own end tag could not release it: ``text=''`` and a false ``secret_text_unclosed``.
    """
    hostile = "".join(f'<t{index} role="navigation">x' for index in range(200))
    for closers in (1, 0):
        document = "<div>" * _MAX_DEPTH + hostile
        document += '<textarea name="password">hunter2</textarea><p>after</p>'
        document += "</div>" * closers + "<p>tail</p>"
        result = extract(document.encode(), "text/html")
        assert "hunter2" not in result.text, closers
        assert "secret_text_unclosed" not in result.flags, closers
        assert ("tail" in result.text) is bool(closers), closers


def test_the_shared_bucket_absorbs_a_ceiling_of_secret_buckets():
    """Mutation: answering ``True`` where no slot is free, or evicting a secret bucket.

    Every bucket here is released only by its own end tag, so a full fold must refuse the
    slot and route the rest into the shared bucket instead of exceeding the ceiling.
    """
    fold = RefusedFrames(limit=2)
    for seq, tag in enumerate(("textarea", "option", "select", "input")):
        fold.record(tag, _refused_frame(seq, secret=True))
    assert len(fold.by_tag) <= fold.limit
    assert "textarea" in fold.by_tag
    assert _folded(fold) == 4
