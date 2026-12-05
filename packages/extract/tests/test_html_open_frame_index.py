"""The open-frame index: a pop costs one lookup, never a scan (#1948)."""

from __future__ import annotations

from crawlutron_extract.html_pass import _HTMLExtractor
from crawlutron_extract.limits import ExtractLimits


def test_each_end_tag_examines_a_constant_number_of_open_frames():
    """The pop path is O(1) amortised: a counting probe, never a wall-clock bound."""
    openers = 1000
    html = "<div>" * openers + "<p>" * openers + "</div>" * openers
    extractor = _HTMLExtractor(ExtractLimits())
    split = html.index("</div>")
    extractor.feed(html[:split])
    before = extractor._open_frames_examined
    extractor.feed(html[split:])
    extractor.close()
    examined = extractor._open_frames_examined - before
    assert examined == openers, f"{examined} frame probes for {openers} end tags"


def test_a_stray_end_tag_costs_no_frame_probe():
    """A tag with no open frame is refused at the mapping, so hostile closers stay free."""
    extractor = _HTMLExtractor(ExtractLimits())
    extractor.feed("<div>" + "</span>" * 500)
    assert extractor._open_frames_examined == 0
