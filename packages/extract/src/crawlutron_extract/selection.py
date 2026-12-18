"""A caller's css/xpath selection, resolved over one bounded DOM.

A selection narrows the extraction to the markup it matched; a failed match or an
unparseable expression is a named refusal, never a whole-page extraction."""

from __future__ import annotations

from dataclasses import dataclass

from crawlutron_extract.css_match import find_all_any
from crawlutron_extract.css_select import SelectorChain, SelectorError, parse_selector_list
from crawlutron_extract.html_dom import FORM_VALUE_WITHHELD_FLAG, DOMNode, build_dom
from crawlutron_extract.html_pass import is_boilerplate
from crawlutron_extract.html_text import render_both
from crawlutron_extract.limits import RICH_TEXT_FLOOR, ExtractLimits, apply_caps
from crawlutron_extract.models import Extraction, Quality
from crawlutron_extract.xpath_eval import select as select_xpath
from crawlutron_extract.xpath_select import validate_xpath

__all__ = [
    "SELECTION_APPLIED",
    "SELECTION_CONFLICT_FLAG",
    "SELECTION_DOM_CAP_FLAG",
    "SELECTION_IGNORED_FLAG",
    "SELECTION_INVALID_FLAG",
    "SELECTION_MARKDOWN_CAPPED_FLAG",
    "SELECTION_NO_MATCH_FLAG",
    "Selectors",
    "extract_selected",
]

#: Flag on a request whose body cannot be scoped by markup selection.
SELECTION_IGNORED_FLAG = "selector_ignored"
#: Flag on a selector the parsers refuse.
SELECTION_INVALID_FLAG = "selector_invalid"
#: Flag on a request that supplied both a css selector and an xpath expression.
SELECTION_CONFLICT_FLAG = "selector_conflict"
#: Flag on a selector that resolved against the DOM and matched nothing.
SELECTION_NO_MATCH_FLAG = "selector_no_match"
#: Flag on a selection whose every match was page chrome; the README table names it.
_SUPPRESSED_FLAG = "selection_suppressed"
#: Flag on a document too large to build a DOM for, so no selection could be honoured.
SELECTION_DOM_CAP_FLAG = "dom_cap"
#: Flag on a narrowed markdown that hit ``max_markdown_chars``.
SELECTION_MARKDOWN_CAPPED_FLAG = "markdown_capped"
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


def _resolve(selectors: Selectors) -> tuple[str | None, list[SelectorChain] | None]:
    """The refusal an unusable selection earns, plus the parsed css chains when usable.

    Two vocabularies at once is a conflict rather than a silent precedence: one parse
    decides validation and matching, so the two cannot disagree.
    """
    if selectors.css_selector and selectors.xpath:
        return SELECTION_CONFLICT_FLAG, None
    if selectors.css_selector:
        try:
            chains = parse_selector_list(selectors.css_selector)
        except SelectorError:
            return SELECTION_INVALID_FLAG, None
        # A slot with no simple selector parses to an empty chain; matching indexes
        # into it, so a selector like "," or ",#a" would raise instead of refusing.
        if not chains or not all(chains):
            return SELECTION_INVALID_FLAG, None
        return None, chains
    try:
        validate_xpath(selectors.xpath or "")
    except SelectorError:
        return SELECTION_INVALID_FLAG, None
    return None, None


def _match(dom: DOMNode, selectors: Selectors, chains: list[SelectorChain] | None) -> list[DOMNode]:
    """Resolve the validated selection against ``dom``."""
    if chains is not None:
        return find_all_any(dom, chains)
    return select_xpath(dom, selectors.xpath or "")


def _outermost(nodes: list[DOMNode]) -> list[DOMNode]:
    """Drop a match an earlier match contains, so shared text is rendered once."""
    matched = {id(node) for node in nodes}
    kept: list[DOMNode] = []
    for node in nodes:
        ancestor = node.parent
        while ancestor is not None and id(ancestor) not in matched:
            ancestor = ancestor.parent
        if ancestor is None:
            kept.append(node)
    return kept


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
    refused, chains = _resolve(selectors)
    if refused is not None:
        return _refusal(refused, metadata)
    dom, dom_capped, value_withheld = build_dom(html, limits.max_dom_nodes, limits.max_dom_depth)
    if dom is None:
        return _refusal(SELECTION_DOM_CAP_FLAG, metadata)
    nodes = _outermost(_match(dom, selectors, chains))
    if not nodes:
        return _refusal(SELECTION_NO_MATCH_FLAG, metadata)
    rendered = []
    cap_flags: list[str] = []
    for node in nodes:
        rendered.append(render_both(node, is_boilerplate, limits=limits, flags=cap_flags))
    flags: list[str] = []
    text, truncated = apply_caps(" ".join(part for part, _md in rendered).strip(), limits, flags)
    flags.extend(flag for flag in cap_flags if flag not in flags)
    markdown = "\n\n".join(md for _text, md in rendered)
    if len(markdown) > limits.max_markdown_chars:
        markdown = markdown[: limits.max_markdown_chars]
        truncated = True
        if SELECTION_MARKDOWN_CAPPED_FLAG not in flags:
            flags.append(SELECTION_MARKDOWN_CAPPED_FLAG)
    truncated = truncated or bool(cap_flags)
    if value_withheld:
        # The delivered pass reports its own withholding; a selection over the same
        # tree must report the same omission, or the narrowed report looks cleaner.
        flags.append(FORM_VALUE_WITHHELD_FLAG)
    if not text and not markdown and all(is_boilerplate(node.tag, node.attrs) for node in nodes):
        # Every match was chrome: distinct from matching nothing, and not silent.
        flags.append(_SUPPRESSED_FLAG)
    if dom_capped:
        truncated = True
        flags.append(SELECTION_DOM_CAP_FLAG)
    return Extraction(
        text=text,
        markdown=markdown,
        metadata={**metadata, SELECTION_APPLIED: selectors.kind},
        quality=_quality(text),
        flags=flags,
        truncated=truncated,
    )
