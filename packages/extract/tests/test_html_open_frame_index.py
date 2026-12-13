"""The open-frame index: a pop costs one lookup, never a scan (#1948)."""

from __future__ import annotations

from crawlutron_extract.html_pass import _HTMLExtractor
from crawlutron_extract.limits import ExtractLimits


class _TailOnly(list):
    """An open-frame order that admits the tail pop and refuses every scan door.

    A scan reaches an interior frame; counting popped frames cannot see it.
    """

    def __iter__(self):
        raise AssertionError("the end tag scanned the whole open order")

    def __getitem__(self, index):
        raise AssertionError(f"the end tag indexed an interior frame at {index!r}")

    def __delitem__(self, index):
        raise AssertionError(f"the end tag deleted an interior frame at {index!r}")

    def index(self, *args, **kwargs):
        raise AssertionError("the end tag scanned the open order for its tag")

    def __contains__(self, item):
        raise AssertionError("the end tag scanned the open order for a frame")

    def count(self, item):
        raise AssertionError("the end tag counted frames in the open order")


def test_a_kept_frame_above_a_refused_one_closes_first():
    """Mutation: ignoring frame order reds this; the nav body leaks into `text`.

    An end tag frees a slot, so a frame is kept above an open refused boilerplate
    frame; `</div>` closes the innermost by position, keeping the body suppressed.
    """
    ext = _HTMLExtractor(ExtractLimits())
    doc = (
        "<div>" * 49
        + "<span>"
        + '<div role="navigation">'
        + "</span>"
        + "<div>"
        + "</div>"
        + "SECRETNAV"
        + "</div>"
        + "</div>" * 49
    )
    ext.feed(doc)
    ext.close()
    assert "SECRETNAV" not in ext.result()["text"]
    assert ext._open_order == []
    assert ext._refused_by_tag == {}
    assert ext._boilerplate_depth == 0


def test_a_capped_run_closes_every_counter_it_opened():
    """Mutation: counting a refused frame reds this; ten ``<nav>`` leave depth ten.

    Ten refused frames closed by ten end tags must unwind the four kept ones and
    leave nothing behind, so a later body is never silenced by a phantom depth.
    """
    extractor = _HTMLExtractor(ExtractLimits(max_dom_depth=4))
    extractor.feed("<nav>" * 10 + "</nav>" * 10)
    assert extractor._boilerplate_depth == 0
    assert len(extractor._open_order) == 0
    assert extractor._open_by_tag == {}


def test_the_open_stack_never_exceeds_the_declared_depth():
    """Mutation: flagging after the push reds this; ten frames would land, not four."""
    extractor = _HTMLExtractor(ExtractLimits(max_dom_depth=4))
    extractor.feed("<div>" * 10)
    assert len(extractor._open_order) == 4
    assert extractor._truncated is True


def test_the_pop_never_scans_the_open_order():
    """A closing tag reaches its frame through the index, never through the order (#1948)."""
    openers = 50
    html = "<div>" * openers + "<p>" * openers + "</div>" * openers
    split = html.index("</div>")
    extractor = _HTMLExtractor(ExtractLimits(max_dom_depth=2 * openers))
    extractor.feed(html[:split])
    extractor._open_order = _TailOnly(extractor._open_order)
    extractor.feed(html[split:])
    extractor.close()
    assert extractor._open_order == []


def test_each_end_tag_examines_only_the_frames_it_closes():
    """The pop costs the frames it actually closes: a counting probe, not a clock (#1948).

    The limit admits the fixture so the walk is measured, not the depth cap (#1671).
    """
    openers = 1000
    html = "<div>" * openers + "<p>" * openers + "</div>" * openers
    extractor = _HTMLExtractor(ExtractLimits(max_dom_depth=2 * openers))
    split = html.index("</div>")
    extractor.feed(html[:split])
    before = extractor._open_frames_examined
    extractor.feed(html[split:])
    extractor.close()
    examined = extractor._open_frames_examined - before
    assert examined == 2 * openers, f"{examined} frame probes for {2 * openers} frames closed"


def test_a_stray_end_tag_costs_no_frame_probe():
    """A tag with no open frame is refused at the mapping, so hostile closers stay free."""
    extractor = _HTMLExtractor(ExtractLimits())
    extractor.feed("<div>" + "</span>" * 500)
    assert extractor._open_frames_examined == 0
