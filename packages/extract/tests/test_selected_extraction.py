"""A caller's css/xpath selection scopes extraction to the matched markup.

Ground truth: the two blocks below are hand-written, so "the selector ran" means block B
left the text, read in the same row as the unselected extraction of that page.
"""

from __future__ import annotations

import pytest

from crawlutron_extract import DEFAULT_LIMITS, Extraction, Quality, extract
from crawlutron_extract.limits import RICH_TEXT_FLOOR, ExtractLimits
from crawlutron_extract.selection import Selectors

_PAGE = (
    "<html><body><nav>Navigation</nav>"
    "<div id='a'><p>First block</p></div>"
    "<div id='b'><p>Second block</p></div>"
    "<footer>Footer</footer></body></html>"
)
_HTML = "text/html; charset=utf-8"
#: A body wrapper whose script payload the whole-page text pass never reports.
_SCRIPT_PAGE = (
    "<html><body><div id='wrap'><script>var secret_token = 'leaked';</script>"
    "<p>Visible body</p></div></body></html>"
)
#: A secret control whose option text IS the submitted value (#1951).
_SECRET_SELECT_PAGE = (
    "<html><body><form><select name='password'><option>hunter2</option></select>"
    "<select name='colour'><option>amber</option></select></form></body></html>"
)


def _extract(selectors: Selectors, page: str = _PAGE, limits: ExtractLimits | None = None) -> Extraction:
    """The real door, handed the carrier so a swapped field is visible, not silent."""
    return extract(
        page.encode(),
        _HTML,
        selectors=selectors,
        limits=DEFAULT_LIMITS if limits is None else limits,
    )


def _whole_page_text(page: str = _PAGE) -> str:
    """The unselected extraction: the page each selector must narrow away from."""
    return extract(page.encode(), _HTML).text or ""


def test_a_css_selector_returns_only_the_matched_subtree():
    """Kills: ``Selectors.active`` never true, so the whole page comes back unselected."""
    assert "Second block" in _whole_page_text(), "the fixture lost its second block"
    result = _extract(Selectors(css_selector="#a"))
    assert "First block" in (result.text or "")
    assert "Second block" not in (result.text or "")
    assert result.metadata["selection"] == "css"


def test_an_xpath_returns_only_the_matched_nodes():
    """Kills: the css branch used for every selection (an xpath with no selector is inert)."""
    result = _extract(Selectors(xpath="//div[@id='b']"))
    assert "Second block" in (result.text or "")
    assert "First block" not in (result.text or "")
    assert result.metadata["selection"] == "xpath"


def test_the_selection_is_rendered_as_markdown_too():
    """Kills: a selected extraction whose markdown still renders the whole page."""
    result = _extract(Selectors(css_selector="#a"))
    assert result.markdown is not None
    assert "First block" in result.markdown
    assert "Second block" not in result.markdown


def test_a_selector_that_matches_nothing_is_a_named_refusal():
    """Kills: an empty match reported as a successful empty extraction."""
    for selectors in (Selectors(css_selector="#missing"), Selectors(xpath="//div[@id='missing']")):
        result = _extract(selectors)
        assert result.quality == Quality.FAILED
        assert result.flags == ["selector_no_match"]
        assert result.text == ""


def test_an_unparseable_selector_is_a_named_refusal():
    """Kills: a refusal that still returns the page it claimed to narrow."""
    for selectors in (Selectors(css_selector="main["), Selectors(xpath="//div[")):
        result = _extract(selectors)
        assert result.quality == Quality.FAILED
        assert result.flags == ["selector_invalid"]
        assert result.text == ""
        assert not result.markdown


def test_both_vocabularies_at_once_are_a_named_conflict():
    """Kills: one vocabulary silently honoured while the other is dropped."""
    result = _extract(Selectors(css_selector="#a", xpath="//div[@id='b']"))
    assert result.quality == Quality.FAILED
    assert result.flags == ["selector_conflict"]
    assert result.text == ""
    assert "selection" not in result.metadata


@pytest.mark.parametrize("selectors", [Selectors(css_selector="#a"), Selectors(xpath="//div[@id='b']")])
def test_a_selector_over_a_plain_body_is_reported_as_ignored(selectors: Selectors):
    """Kills: a selector silently dropped for a body no markup selection can scope."""
    body = b"plain body text"
    unselected = extract(body, "text/plain")
    assert unselected.text, "the fixture's dispatched extraction is empty, so it proves nothing"
    result = extract(body, "text/plain", selectors=selectors)
    assert "selector_ignored" in result.flags
    # The ignored selector must leave the dispatched extraction whole, not empty it.
    assert result.text == unselected.text


def test_a_selection_skips_the_chrome_the_whole_page_pass_skips():
    """Kills: a raw subtree walk emitting script source the text pass filters out."""
    assert "leaked" not in _whole_page_text(_SCRIPT_PAGE), "the fixture's script leaked unselected"
    result = _extract(Selectors(css_selector="#wrap"), _SCRIPT_PAGE)
    assert "Visible body" in (result.text or "")
    assert "leaked" not in (result.text or "")
    assert "leaked" not in (result.markdown or "")


def test_a_selection_withholds_a_secret_selects_option_text():
    """Kills: a raw subtree walk reporting an option's submitted value as text."""
    result = _extract(Selectors(css_selector="form"), _SECRET_SELECT_PAGE)
    assert "hunter2" not in (result.text or "")
    assert "amber" in (result.text or ""), "an ordinary select lost its option text"


def test_a_refusal_survives_a_lossy_charset():
    """Kills: a lossy decode downgrading a FAILED refusal to a weak success."""
    # 0xff is invalid UTF-8, so the decode is lossy and the no-match refusal must stand.
    result = extract(
        b"<html><body><div id='a'>\xff</div></body></html>",
        _HTML,
        selectors=Selectors(css_selector="#missing"),
    )
    assert "charset_lossy" in result.flags
    assert result.quality == Quality.FAILED


def test_a_degenerate_match_is_not_reported_as_rich_text():
    """Kills: empty text scored MEDIUM and any text scored HIGH, inverting the ladder."""
    empty = _extract(
        Selectors(css_selector="#empty"), "<html><body><div id='empty'><img src='x'></div></body></html>"
    )
    assert empty.quality == Quality.LOW
    short = _extract(Selectors(css_selector="#a"))
    assert short.quality == Quality.MEDIUM
    long_text = "x" * RICH_TEXT_FLOOR
    long = _extract(
        Selectors(css_selector="#a"), f"<html><body><div id='a'><p>{long_text}</p></div></body></html>"
    )
    assert long.quality == Quality.HIGH


def test_a_selection_is_capped_and_says_which_output_was_cut():
    """Kills: a selected subtree escaping the caps the whole-page path enforces."""
    page = f"<html><body><div id='a'><p>{'y' * 200}</p></div></body></html>"
    result = _extract(
        Selectors(css_selector="#a"), page, ExtractLimits(max_text_chars=50, max_markdown_chars=60)
    )
    assert len(result.text) == 50
    assert len(result.markdown) == 60
    assert result.truncated is True
    assert result.flags == ["text_capped", "markdown_capped"]
    exact = _extract(
        Selectors(css_selector="#a"),
        "<html><body><div id='a'><p>fits</p></div></body></html>",
        ExtractLimits(max_text_chars=50),
    )
    assert exact.text == "fits"
    assert exact.truncated is False
    assert exact.flags == []


def test_a_document_too_large_for_a_dom_is_reported_as_truncated():
    """Kills: a DOM cut off at the node cap reported as a complete, uncut match."""
    page = (
        "<html><body><div id='a'>" + "".join(f"<p>line {i}</p>" for i in range(40)) + "</div></body></html>"
    )
    result = _extract(Selectors(css_selector="#a"), page, ExtractLimits(max_dom_nodes=5))
    assert "dom_cap" in result.flags
    assert result.truncated is True
    assert result.quality != Quality.HIGH
