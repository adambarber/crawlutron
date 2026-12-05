"""An end tag closes what it encloses: the DOM build and the text pass agree (#1951)."""

from __future__ import annotations

from crawlutron_extract import extract
from crawlutron_extract.html_dom import DOMNode, build_dom

_MALFORMED = "<nav><div>skip</nav><p>visible passage</p>"


def _root_of(html: str) -> DOMNode:
    """The built tree's root; ``build_dom`` types it optional for an empty document."""
    root, _, _ = build_dom(html, 2000, 50)
    assert root is not None
    return root


def _child_tags(node: DOMNode) -> list[str]:
    return [child.tag for child in node.children]


def test_the_dom_build_closes_the_open_div_at_the_nav_end_tag() -> None:
    """``</nav>`` implicitly closes the ``<div>`` it encloses, so the ``<p>`` is a sibling."""
    root = _root_of(_MALFORMED)
    assert _child_tags(root) == ["nav", "p"]
    assert _child_tags(root.children[0]) == ["div"]


def test_the_text_pass_closes_the_boilerplate_at_the_nav_end_tag() -> None:
    """The same end tag ends boilerplate suppression, so the later passage is page text."""
    assert "visible passage" in extract(_MALFORMED.encode(), "text/html").text


def test_a_stray_end_tag_closes_nothing_in_either_parser() -> None:
    """Quiet row: an end tag with no open element leaves the document unchanged."""
    root = _root_of("<p>alpha</p></section><p>beta</p>")
    assert _child_tags(root) == ["p", "p"]
    assert "beta" in extract(b"<p>alpha</p></section><p>beta</p>", "text/html").text


_IMPLICITLY_CLOSED = (
    # Boilerplate outside main: the passage is page text and the nav is suppressed.
    ("<div><nav>x</div><p>body text</p>", "body text"),
    ("<blockquote><aside>q</blockquote><p>body text</p>", "body text"),
    # Boilerplate inside main: main keeps its text, and the passage still survives.
    ("<article><footer>x</article><p>body text</p>", "xbody text"),
)


def test_a_passage_after_an_implicitly_closed_boilerplate_survives() -> None:
    """An end tag unwinds every frame it encloses, so suppression ends with it (#1948)."""
    for html, expected in _IMPLICITLY_CLOSED:
        assert extract(html.encode(), "text/html").text == expected, html


def test_a_boilerplate_free_document_keeps_dom_and_stream_text_equal() -> None:
    """Quiet row: with nothing suppressed, both parses report the same visible text."""
    html = "<div><span>x</div><p>body text</p>"
    assert extract(html.encode(), "text/html").text == _root_of(html).get_text()
