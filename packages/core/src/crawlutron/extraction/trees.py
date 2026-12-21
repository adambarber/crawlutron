"""HTML tree parsing, frame/form collection and diagnostics over crawlutron_extract."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from html import unescape
from typing import TypedDict

from crawlutron_extract.html_dom import DOMNode, build_dom, is_secret_control
from crawlutron_extract.limits import ExtractLimits, cap_attr
from crawlutron_extract.url_carrier import caller_visible_url, project_reference
from safe_url._url_syntax import RefusedReference, UnparseableReason, parse_reference
from safe_url.normalized_url import NormalizedUrl

Tree = DOMNode


class FrameDiagnostic(TypedDict):
    """One frame/iframe intercepted, admitted through the source URL's policy."""

    url: str
    normalized_url: str
    name: str
    title: str
    source_url: str | None
    host: str
    is_same_host: bool


class FormDiagnostic(TypedDict):
    """One form and its controls, with the action admitted through policy."""

    method: str
    action: str
    normalized_action: str
    target: str
    name: str
    id: str
    controls: list[dict[str, str]]


class HtmlDiagnostics(TypedDict, total=False):
    """The diagnostics block a parsed page contributes (both sides optional)."""

    frames: list[FrameDiagnostic]
    forms: list[FormDiagnostic]


_parse_tally_lock = threading.Lock()

_parse_tally = 0


def parse_html_tree(html: str | None) -> tuple[Tree | None, bool]:
    """Build one bounded DOM tree from HTML; report whether it was truncated.

    Returns ``(tree, truncated)``. Empty input yields ``(None, False)`` and is
    not tallied as a parse.
    """
    global _parse_tally
    if not html:
        return None, False
    with _parse_tally_lock:
        _parse_tally += 1
    root, truncated, _ = build_dom(html, ExtractLimits().max_dom_nodes, ExtractLimits().max_dom_depth)
    if root is not None and root.tag != "html":
        html_root = DOMNode("html", {}, None)
        html_root.add_child(root)
        root.parent = html_root
        root = html_root
    return root, truncated


def _walk(tree: Tree):
    """Yield every DOM node in document order, root first."""
    yield tree
    for child in tree.children:
        yield from _walk(child)


def _frame_elements(tree: Tree):
    for node in _walk(tree):
        if node.tag in ("frame", "iframe"):
            yield node


def _form_elements(tree: Tree):
    for node in _walk(tree):
        if node.tag == "form":
            yield node


@dataclass(frozen=True)
class _Walkable:
    """A source URL and the DOM tree to walk, both known good."""

    source_url: NormalizedUrl
    tree: Tree


def walkable(
    html: str | None, source_url: NormalizedUrl | None, tree: Tree | None = None
) -> _Walkable | None:
    """Preconditions for a diagnostic extractor: a source URL and a usable tree."""
    if not source_url:
        return None
    if tree is None:
        tree, _ = parse_html_tree(html)
    if tree is None:
        return None
    return _Walkable(source_url=source_url, tree=tree)


class FrameCollector:
    """Back-compat collector: build one DOM tree and collect frame/iframe srcs."""

    def __init__(self, source_url: NormalizedUrl) -> None:
        self.source_url = source_url
        self.frames: list[dict[str, str]] = []

    def feed(self, html: str) -> None:
        tree, _ = parse_html_tree(html)
        if tree is None:
            return
        seen: set[str] = set()
        for el in _frame_elements(tree):
            src = (el.get_attribute("src") or "").strip()
            if not src:
                continue
            outcome = project_reference(
                src, base=self.source_url, policy=self.source_url.policy, keep_fragment=True
            )
            key = outcome.resolved.raw if outcome.resolved is not None else outcome.text
            if key in seen:
                continue
            seen.add(key)
            self.frames.append(
                {
                    "url": outcome.text,
                    "name": el.get_attribute("name") or "",
                    "title": "",
                }
            )


def _frame_skippable(src: str) -> bool:
    parsed = parse_reference(src, allow_bare=False)
    return isinstance(parsed, RefusedReference) and parsed.reason is UnparseableReason.NOT_A_REFERENCE


def _frame_diagnostic(
    el: DOMNode, walkable: _Walkable, source_url: NormalizedUrl | None, limits: ExtractLimits
) -> FrameDiagnostic | None:
    src = (el.get_attribute("src") or "").strip()
    if not src or _frame_skippable(src):
        return None
    outcome = project_reference(
        src, base=walkable.source_url, policy=walkable.source_url.policy, keep_fragment=True
    )
    frame_host = outcome.host
    return {
        "url": outcome.text,
        "normalized_url": outcome.text,
        "name": cap_attr(el.get_attribute("name") or "", limits),
        "title": cap_attr(el.get_attribute("title") or "", limits),
        "source_url": (caller_visible_url(source_url.raw) if source_url is not None else None),
        "host": frame_host,
        "is_same_host": outcome.is_same_host and frame_host == walkable.source_url.host,
    }


def _form_diagnostic(form_el: DOMNode, walkable: _Walkable, limits: ExtractLimits) -> FormDiagnostic:
    attrs = {key.lower(): value for key, value in form_el.attrs.items()}
    action = unescape(str(attrs.get("action", "")).strip())
    raw_action = action or walkable.source_url.raw
    outcome = project_reference(
        raw_action,
        base=walkable.source_url,
        policy=walkable.source_url.policy,
        keep_fragment=True,
    )
    controls: list[dict[str, str]] = []
    for node in _walk(form_el):
        if node.tag not in _CONTROL_TAGS:
            continue
        cattrs = {key.lower(): value for key, value in node.attrs.items()}
        tag = node.tag
        control_type = (cattrs.get("type") or "text").lower() if tag == "input" else cattrs.get("type", "")
        control = {
            "tag": tag,
            "type": control_type,
            "name": cap_attr(cattrs.get("name", ""), limits),
            "id": cap_attr(cattrs.get("id", ""), limits),
        }
        if not is_secret_control(cattrs):
            control["value"] = cap_attr(cattrs.get("value", ""), limits)
        controls.append(control)
    return {
        "method": (attrs.get("method") or "GET").upper(),
        "action": outcome.text,
        "normalized_action": outcome.text,
        "target": cap_attr(attrs.get("target", ""), limits),
        "name": cap_attr(attrs.get("name", ""), limits),
        "id": cap_attr(attrs.get("id", ""), limits),
        "controls": controls,
    }


def frames_from(
    walkable: _Walkable,
    source_url: NormalizedUrl | None = None,
    *,
    limits: ExtractLimits | None = None,
) -> list[FrameDiagnostic]:
    """Frame/iframe diagnostics admitted through the source URL's policy."""
    if limits is None:
        limits = ExtractLimits()
    frames: list[FrameDiagnostic] = []
    seen: set[str] = set()
    for el in _frame_elements(walkable.tree):
        if len(frames) >= limits.max_frames:
            break
        diagnostic = _frame_diagnostic(el, walkable, source_url, limits)
        if diagnostic is None:
            continue
        key = diagnostic["normalized_url"]
        if key in seen:
            continue
        seen.add(key)
        frames.append(diagnostic)
    return frames


_CONTROL_TAGS = ("input", "select", "textarea", "button")


def forms_from(
    walkable: _Walkable,
    *,
    limits: ExtractLimits | None = None,
) -> list[FormDiagnostic]:
    if limits is None:
        limits = ExtractLimits()
    forms: list[FormDiagnostic] = []
    for form_el in _form_elements(walkable.tree):
        if len(forms) >= limits.max_forms:
            break
        forms.append(_form_diagnostic(form_el, walkable, limits))
    return forms


def html_diagnostics(
    html: str | None,
    source_url: NormalizedUrl | None,
    *,
    tree: Tree | None = None,
    limits: ExtractLimits | None = None,
) -> HtmlDiagnostics:
    """Frame and form diagnostics for one page: one parse, one guard."""
    if limits is None:
        limits = ExtractLimits()
    diagnostics: HtmlDiagnostics = {}
    walked = walkable(html, source_url, tree)
    if walked is None:
        return diagnostics
    frames = frames_from(walked, source_url, limits=limits)
    forms = forms_from(walked, limits=limits)
    if frames:
        diagnostics["frames"] = frames
    if forms:
        diagnostics["forms"] = forms
    return diagnostics
