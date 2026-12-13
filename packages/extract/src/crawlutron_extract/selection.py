"""A caller's css/xpath selection, resolved over one bounded DOM.

A selection narrows the extraction to the markup it matched; a failed match or an
unparseable expression is a named refusal, never a whole-page extraction."""

from __future__ import annotations

from dataclasses import dataclass

from crawlutron_extract.css_match import find_all_any
from crawlutron_extract.css_select import SelectorError, parse_selector_list
from crawlutron_extract.html_dom import DOMNode, build_dom
from crawlutron_extract.html_pass import is_boilerplate
from crawlutron_extract.html_text import render_both
from crawlutron_extract.limits import RICH_TEXT_FLOOR, ExtractLimits, apply_caps
from crawlutron_extract.models import Extraction, Quality
from crawlutron_extract.xpath_eval import select as select_xpath
from crawlutron_extract.xpath_select import validate_xpath

__all__ = [
    "SELECTION_APPLIED",
    "SELECTION_CONFLICT",
    "SELECTION_DOM_CAP",
    "SELECTION_IGNORED",
    "SELECTION_INVALID",
    "SELECTION_MARKDOWN_CAPPED",
    "SELECTION_NO_MATCH",
    "Selectors",
    "extract_selected",
]

#: Flag on a request whose body cannot be scoped by markup selection.
SELECTION_IGNORED = "selector_ignored"
#: Flag on a selector the parsers refuse.
SELECTION_INVALID = "selector_invalid"
#: Flag on a request that supplied both a css selector and an xpath expression.
SELECTION_CONFLICT = "selector_conflict"
#: Flag on a selector that resolved against the DOM and matched nothing.
SELECTION_NO_MATCH = "selector_no_match"
#: Flag on a document too large to build a DOM for, so no selection could be honoured.
SELECTION_DOM_CAP = "dom_cap"
#: Flag on a narrowed markdown that hit ``max_markdown_chars``.
SELECTION_MARKDOWN_CAPPED = "markdown_capped"
#: Metadata key naming which selection produced the extraction.
SELECTION_APPLIED = "selection"


@dataclass(frozen=True)
class Selectors:
    """A caller's markup selection: one css selector or one xpath expression."""

    css_selector: str | None = None
    xpath: str | None = None

    @property
    def active(self) -> bool:
        """Whether the caller asked for a narrowed extraction at all."""
        return bool(self.css_selector or self.xpath)

    @property
    def kind(self) -> str:
        """Which vocabulary the selection is expressed in."""
        return "css" if self.css_selector else "xpath"


def _refusal(flag: str, metadata: dict[str, str]) -> Extraction:
    """The named refusal a selection that could not be honoured returns."""
    return Extraction(quality=Quality.FAILED, flags=[flag], metadata=metadata)


def _check(selectors: Selectors) -> str | None:
    """The refusal an unusable selection earns, checked before any parse work.

    Two vocabularies at once is a conflict rather than a silent precedence: honouring
    one and dropping the other reports a match the caller never asked for.
    """
    if selectors.css_selector and selectors.xpath:
        return SELECTION_CONFLICT
    try:
        if selectors.css_selector:
            parse_selector_list(selectors.css_selector)
        else:
            validate_xpath(selectors.xpath or "")
    except SelectorError:
        return SELECTION_INVALID
    return None


def _match(dom: DOMNode, selectors: Selectors) -> list[DOMNode]:
    """Resolve the validated selection against ``dom``."""
    if selectors.css_selector:
        return find_all_any(dom, parse_selector_list(selectors.css_selector))
    return select_xpath(dom, selectors.xpath or "")


def _quality(text: str) -> Quality:
    """The package's text ladder: a degenerate match is never reported richer."""
    if len(text) >= RICH_TEXT_FLOOR:
        return Quality.HIGH
    return Quality.MEDIUM if text else Quality.LOW


def extract_selected(
    html: str,
    selectors: Selectors,
    *,
    limits: ExtractLimits | None = None,
    metadata: dict[str, str] | None = None,
) -> Extraction:
    """The extraction narrowed to what ``selectors`` matched, or a named refusal."""
    limits = ExtractLimits() if limits is None else limits
    metadata = {} if metadata is None else metadata
    refused = _check(selectors)
    if refused is not None:
        return _refusal(refused, metadata)
    dom, dom_capped, _withheld = build_dom(html, limits.max_dom_nodes, limits.max_dom_depth)
    if dom is None:
        return _refusal(SELECTION_DOM_CAP, metadata)
    nodes = _match(dom, selectors)
    if not nodes:
        return _refusal(SELECTION_NO_MATCH, metadata)
    rendered = [render_both(node, is_boilerplate) for node in nodes]
    flags: list[str] = []
    text, truncated = apply_caps(" ".join(part for part, _md in rendered).strip(), limits, flags)
    markdown = "\n\n".join(md for _text, md in rendered)
    if len(markdown) > limits.max_markdown_chars:
        markdown = markdown[: limits.max_markdown_chars]
        truncated = True
        flags.append(SELECTION_MARKDOWN_CAPPED)
    if dom_capped:
        truncated = True
        flags.append(SELECTION_DOM_CAP)
    return Extraction(
        text=text,
        markdown=markdown,
        metadata={**metadata, SELECTION_APPLIED: selectors.kind},
        quality=_quality(text),
        flags=flags,
        truncated=truncated,
    )
