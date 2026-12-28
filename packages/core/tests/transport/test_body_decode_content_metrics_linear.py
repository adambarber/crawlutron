"""content_metrics: linear tag scanner parity and no bounded-regex door (#2408)."""

from __future__ import annotations

from crawlutron.transport.body_decode import content_metrics
from tests._assertions import install_bounded_door_guard


def _counts(html: str | None) -> dict[str, object]:
    result = content_metrics("hello", html)
    return {
        "link_count": result["link_count"],
        "frame_count": result["frame_count"],
        "form_count": result["form_count"],
        "has_frameset": result["has_frameset"],
    }


def test_content_metrics_never_reaches_the_bounded_regex_door(monkeypatch):
    """A 20k-tag page scans linearly even when the bounded door refuses.

    Named mutant: reintroducing match_bounded/compile_bounded in content_metrics
    must be caught by the injected door.
    """
    calls = install_bounded_door_guard(monkeypatch)
    html = "<a href=x></a><form></form><iframe></iframe>" * 20_000
    result = content_metrics("hello", html)
    assert result["link_count"] == 20_000
    assert result["form_count"] == 20_000
    assert result["frame_count"] == 20_000
    assert calls == [], f"bounded regex door was called: {calls}"


def test_content_metrics_parity_corpus():
    """Parity corpus for the retired tag regex.

    Named mutants: dropping casefold miscounts mixed-case; dropping boundary check
    admits <article>/<framesetter>; dropping iframe/frame distinction miscounts
    frame_count; missing frameset flag breaks has_frameset.
    """
    cases: list[tuple[str, str | None, dict[str, object]]] = [
        (
            "basic",
            '<a href="x">x</a><form></form><iframe></iframe><frame></frame><frameset></frameset>',
            {"link_count": 1, "frame_count": 2, "form_count": 1, "has_frameset": True},
        ),
        (
            "mixed_case",
            '<A HREF="x">x</A><FORM></FORM><IFRAME></IFRAME><FRAME></FRAME><FRAMESET></FRAMESET>',
            {"link_count": 1, "frame_count": 2, "form_count": 1, "has_frameset": True},
        ),
        (
            "self_closing_and_attrs",
            '<a class="x" href="y"/><form action="/"><iframe src="z"/>',
            {"link_count": 1, "frame_count": 1, "form_count": 1, "has_frameset": False},
        ),
        (
            "newline_boundary",
            '<a\nhref="x">ok</a><form\nid="f">',
            {"link_count": 1, "frame_count": 0, "form_count": 1, "has_frameset": False},
        ),
        (
            "comments_and_cdata_count_like_before",
            '<!-- <a href="x"> --><![CDATA[<form>]]><a href="y">ok</a>',
            {"link_count": 2, "frame_count": 0, "form_count": 1, "has_frameset": False},
        ),
        (
            "script_text_counts_like_before",
            '<script>var a="<a href=x>";</script><a href="y">ok</a>',
            {"link_count": 2, "frame_count": 0, "form_count": 0, "has_frameset": False},
        ),
        (
            "frame_vs_frameset",
            "<frameset><frame src=x></frame></frameset>",
            {"link_count": 0, "frame_count": 1, "form_count": 0, "has_frameset": True},
        ),
        (
            "unknown_tags_ignored",
            "<article><section><formatted></formatted></section></article>",
            {"link_count": 0, "frame_count": 0, "form_count": 0, "has_frameset": False},
        ),
        (
            "partial_tag_at_end",
            "<a",
            {"link_count": 1, "frame_count": 0, "form_count": 0, "has_frameset": False},
        ),
        ("empty", "", {"link_count": 0, "frame_count": 0, "form_count": 0, "has_frameset": False}),
        ("none", None, {"link_count": 0, "frame_count": 0, "form_count": 0, "has_frameset": False}),
        (
            "nested_links",
            '<div><a href="a"><a href="b"></a></a></div>',
            {"link_count": 2, "frame_count": 0, "form_count": 0, "has_frameset": False},
        ),
    ]
    for name, html, expected in cases:
        assert _counts(html) == expected, name


def test_content_metrics_preserves_lengths_and_ratio():
    """Length/ratio fields are unchanged by the scanner refactor.

    Named mutant: breaking the scan must not alter text/html measurement fields.
    """
    result = content_metrics("  hi  ", "<p>hello</p><a href=x>h</a>")
    assert result["visible_text_length"] == 2
    assert result["html_length"] == len("<p>hello</p><a href=x>h</a>")
    assert result["link_count"] == 1
    assert result["text_to_html_ratio"] == round(2 / result["html_length"], 4)
