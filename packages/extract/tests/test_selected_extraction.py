"""A caller's css/xpath selection scopes extraction to the matched markup.

Ground truth: the two blocks below are hand-written, so "the selector ran" means block B
left the text, read in the same row as the unselected extraction of that page.
"""

from __future__ import annotations

import pytest

from crawlutron_extract import Extraction, Quality, extract
from crawlutron_extract.selection import Selectors

_PAGE = (
    "<html><body><nav>Navigation</nav>"
    "<div id='a'><p>First block</p></div>"
    "<div id='b'><p>Second block</p></div>"
    "<footer>Footer</footer></body></html>"
)
_HTML = "text/html; charset=utf-8"


def _extract(selectors: Selectors) -> Extraction:
    """The real door, handed the carrier so a swapped field is visible, not silent."""
    return extract(_PAGE.encode(), _HTML, selectors=selectors)


def _whole_page_text() -> str:
    """The unselected extraction: the page the selector must narrow away from."""
    return extract(_PAGE.encode(), _HTML).text or ""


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
    result = _extract(Selectors(css_selector="#missing"))
    assert result.quality == Quality.FAILED
    assert result.flags == ["selector_no_match"]
    assert result.text == ""


def test_an_unparseable_selector_is_a_named_refusal():
    """Kills: a SelectorError escaping ``extract`` instead of a failed extraction."""
    result = _extract(Selectors(css_selector="main["))
    assert result.quality == Quality.FAILED
    assert result.flags == ["selector_invalid"]


@pytest.mark.parametrize("selectors", [Selectors(css_selector="#a"), Selectors(xpath="//div[@id='b']")])
def test_a_selector_over_a_document_is_reported_as_ignored(selectors: Selectors):
    """Kills: a selector silently dropped for a body no markup selection can scope."""
    result = extract(b"%PDF-1.4\n%%EOF\n", "application/pdf", selectors=selectors)
    assert "selector_ignored" in result.flags
