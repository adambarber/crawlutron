"""A caller's css/xpath selection, resolved over one bounded DOM.

A selection narrows the extraction to the markup it matched; a failed match or an
unparseable expression is a named refusal, never a whole-page extraction."""

from __future__ import annotations

from dataclasses import dataclass, field

from crawlutron_extract.css_match import find_all_any
from crawlutron_extract.css_select import SelectorError, parse_selector_list
from crawlutron_extract.html_dom import DOMNode, build_dom
from crawlutron_extract.html_text import render_markdown, render_text
from crawlutron_extract.limits import ExtractLimits, apply_caps
from crawlutron_extract.models import Extraction, Quality
from crawlutron_extract.xpath_eval import select as select_xpath

__all__ = [
    "SELECTION_APPLIED",
    "SELECTION_IGNORED",
    "SELECTION_INVALID",
    "SELECTION_NO_MATCH",
    "Selectors",
    "extract_selected",
]

#: Flag on a request whose body cannot be scoped by markup selection.
SELECTION_IGNORED = "selector_ignored"
#: Flag on a selector the parsers refuse.
SELECTION_INVALID = "selector_invalid"
#: Flag on a selector that resolved against the DOM and matched nothing.
SELECTION_NO_MATCH = "selector_no_match"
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


@dataclass
class _Match:
    """The nodes a selection matched, with the refusal a bad selection earns."""

    nodes: list[DOMNode] = field(default_factory=list)
    refused: str | None = None


def _match(dom: DOMNode, selectors: Selectors) -> _Match:
    """Resolve the selection against ``dom``; a parser refusal becomes a flag."""
    try:
        if selectors.css_selector:
            return _Match(nodes=find_all_any(dom, parse_selector_list(selectors.css_selector)))
        return _Match(nodes=select_xpath(dom, selectors.xpath or ""))
    except SelectorError:
        return _Match(refused=SELECTION_INVALID)


def _refusal(flag: str, metadata: dict[str, str]) -> Extraction:
    """The named refusal a selection that could not be honoured returns."""
    return Extraction(quality=Quality.FAILED, flags=[flag], metadata=metadata)


def extract_selected(
    html: str,
    selectors: Selectors,
    *,
    limits: ExtractLimits | None = None,
    metadata: dict[str, str] | None = None,
) -> Extraction:
    """The extraction narrowed to what ``selection`` matched, or a named refusal."""
    limits = ExtractLimits() if limits is None else limits
    metadata = {} if metadata is None else metadata
    dom, _truncated, _value_withheld = build_dom(html, limits.max_dom_nodes, limits.max_dom_depth)
    if dom is None:
        return _refusal("dom_cap", metadata)
    matched = _match(dom, selectors)
    if matched.refused is not None:
        return _refusal(matched.refused, metadata)
    if not matched.nodes:
        return _refusal(SELECTION_NO_MATCH, metadata)
    text = " ".join(render_text(node) for node in matched.nodes).strip()
    markdown = "\n\n".join(render_markdown(node) for node in matched.nodes)
    flags: list[str] = []
    text, truncated = apply_caps(text, limits, flags)
    if len(markdown) > limits.max_markdown_chars:
        markdown = markdown[: limits.max_markdown_chars]
        truncated = True
    return Extraction(
        text=text,
        markdown=markdown,
        metadata={**metadata, SELECTION_APPLIED: selectors.kind},
        quality=Quality.MEDIUM if not text else Quality.HIGH,
        flags=flags,
        truncated=truncated,
    )
