"""Text and markdown emission sink: whitespace collapsing, emphasis, inline
code, lists, blockquotes, images, <hr>.
"""

from __future__ import annotations

from collections.abc import Callable

from crawlutron_extract.html_dom import DOMNode
from crawlutron_extract.limits import CappedText, ExtractLimits
from crawlutron_extract.url_carrier import caller_visible_text, caller_visible_url

_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_LIST_TAGS = frozenset({"ul", "ol"})
_CODE_TAGS = frozenset({"pre", "code"})

#: Predicate naming an element the caller's sink must not emit.
Skip = Callable[[str, dict[str, str]], bool]


class TextSink:
    """Collects plain-text and markdown parts during one parse pass."""

    def __init__(self, link_collector=None, limits: ExtractLimits | None = None) -> None:
        self._limits = ExtractLimits() if limits is None else limits
        self._text = CappedText(self._limits.max_text_chars)
        self._title = CappedText(self._limits.max_text_chars)
        self._link_cap = max(self._limits.max_text_chars, self._limits.max_markdown_chars)
        self._link_text = CappedText(self._link_cap)
        self._md_parts: list[str] = []
        self._md_length = 0
        self._markdown_capped = False
        self._in_code = 0
        self._in_em = 0
        self._in_strong = 0
        self._in_blockquote = 0
        self._in_title = False
        self._in_link = False
        self._link_href = ""
        self._list_stack: list[tuple[str, int]] = []
        self._link_collector = link_collector

    @property
    def text_capped(self) -> bool:
        return self._text.capped

    @property
    def markdown_capped(self) -> bool:
        return self._markdown_capped

    @property
    def title_capped(self) -> bool:
        return self._title.capped

    def handle_starttag(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == "strong":
            self._open_strong()
        elif tag == "em":
            self._open_em()
        elif tag in _CODE_TAGS:
            self._open_code()
        elif tag == "blockquote":
            self._open_blockquote()
            self._block_break()
        elif tag == "a":
            self._in_link = True
            self._link_href = attrs.get("href", "") or ""
            self._link_text = CappedText(self._link_cap)
        elif tag == "img":
            alt = caller_visible_text(attrs.get("alt", ""))
            self.append_md(f"![{alt}]({caller_visible_url(attrs.get('src', ''))})")
        elif tag == "hr":
            self.append_md("\n---\n")
            self._block_break()
        elif tag == "br":
            self.append_text("\n")
            self.append_md("\n")
        elif tag in _HEADING_TAGS:
            self._emit("#" * int(tag[1]) + " ")
        elif tag in _LIST_TAGS:
            start = 1
            if tag == "ol":
                try:
                    start = max(0, int(attrs.get("start", "1") or "1"))
                except ValueError:
                    start = 1
            self._list_stack.append((tag, start))
        elif tag == "li":
            self.append_md(self._list_marker())

    def handle_endtag(self, tag: str) -> None:
        if tag == "strong":
            self._close_strong()
        elif tag == "em":
            self._close_em()
        elif tag in _CODE_TAGS:
            self._close_code()
        elif tag == "blockquote":
            self._close_blockquote()
            self._block_break()
        elif tag == "a":
            self._emit_link()
        elif tag in _HEADING_TAGS:
            self.append_md("\n")
            self._block_break()
        elif tag == "p":
            self.append_md("\n")
            self._block_break()
        elif tag == "li":
            self._block_break()
        elif tag in _LIST_TAGS and self._list_stack:
            self._list_stack.pop()

    def handle_data(self, data: str) -> None:
        data = data.replace("\x00", "")
        if self._link_collector is not None and self._in_link:
            self._link_text.append(data)
            return
        if self._link_collector is not None and self._link_collector.is_in_link():
            return
        if self._in_title:
            self._title.append(data)
        else:
            self._text.append(data)
        free_text = not self._in_title
        if free_text:
            self.append_md(data)

    def _open_strong(self) -> None:
        self._in_strong += 1
        self.append_md("**")

    def _close_strong(self) -> None:
        self._in_strong = max(0, self._in_strong - 1)
        self.append_md("**")

    def _open_em(self) -> None:
        self._in_em += 1
        self.append_md("*")

    def _close_em(self) -> None:
        self._in_em = max(0, self._in_em - 1)
        self.append_md("*")

    def _open_code(self) -> None:
        self._in_code += 1
        self.append_md("`")

    def _close_code(self) -> None:
        self._in_code = max(0, self._in_code - 1)
        self.append_md("`")

    def _open_blockquote(self) -> None:
        self._in_blockquote += 1
        self.append_md("\n> ")

    def _close_blockquote(self) -> None:
        self._in_blockquote = max(0, self._in_blockquote - 1)
        self.append_md("\n")

    def _list_marker(self) -> str:
        depth = len(self._list_stack)
        indent = "  " * (depth - 1)
        if self._list_stack and self._list_stack[-1][0] == "ol":
            kind, count = self._list_stack[-1]
            self._list_stack[-1] = (kind, count + 1)
            return f"{indent}{count}. "
        return f"{indent}- "

    def _block_break(self) -> None:
        """Separate adjacent block elements so text parts never concatenate."""
        self.append_text("\n")

    def _emit_link(self) -> None:
        """Emit a captured ``<a>`` as inline text and ``[text](href)`` markdown.

        A link with no text emits nothing.
        """
        if not self._in_link:
            return
        link_text = self._link_text.result()
        link_capped = self._link_text.capped
        href = caller_visible_url(self._link_href)
        self._in_link = False
        self._link_href = ""
        self._link_text = CappedText(self._link_cap)
        if not link_text:
            return
        self.append_text(link_text)
        if href:
            self.append_md(f"[{link_text}]({href})")
        else:
            self.append_md(link_text)
        if link_capped:
            self._text.capped = True
            self._markdown_capped = True

    def append_text(self, text: str) -> None:
        self._text.append(text)

    def append_md(self, text: str) -> None:
        if self._markdown_capped:
            return
        remaining = self._limits.max_markdown_chars - self._md_length
        overflow = False
        if self._in_blockquote > 0:
            parts: list[str] = []
            used = 0
            for line in text.splitlines(keepends=True):
                available = remaining - used
                if len(line) + 2 > available:
                    if available >= 2:
                        parts.append("> " + line[: available - 2])
                    elif available > 0:
                        parts.append("> "[:available])
                    overflow = True
                    break
                parts.append("> " + line)
                used += len(line) + 2
            piece = "".join(parts)
        elif len(text) > remaining:
            piece, overflow = text[:remaining], True
        else:
            piece = text
        if piece:
            self._md_parts.append(piece)
            self._md_length += len(piece)
        if overflow:
            self._markdown_capped = True

    def _emit(self, text: str) -> None:
        self.append_text(text)
        self.append_md(text)

    def result(self) -> tuple[str, str, str]:
        text = self._text.result()
        markdown = "".join(self._md_parts)
        title = self._title.result()
        return text, markdown, title


def _emit_subtree(sink: TextSink, node: DOMNode, skip: Skip | None) -> TextSink:
    """Emit one subtree's tags and text into ``sink``, depth-first."""
    if skip is not None and skip(node.tag, node.attrs):
        return sink
    sink.handle_starttag(node.tag, node.attrs)
    if node._text:
        sink.handle_data(node._text)
    for child in node.children:
        _emit_subtree(sink, child, skip)
    sink.handle_endtag(node.tag)
    return sink


def _append_cap_flags(flags: list[str], sink: TextSink) -> None:
    """Record each cap the sink applied once, in a stable order."""
    for flag, capped in (
        ("text_capped", sink.text_capped),
        ("markdown_capped", sink.markdown_capped),
        ("title_capped", sink.title_capped),
    ):
        if capped and flag not in flags:
            flags.append(flag)


def render_both(
    node: DOMNode,
    skip: Skip | None = None,
    limits: ExtractLimits | None = None,
    flags: list[str] | None = None,
) -> tuple[str, str]:
    """One subtree's text and markdown from a single walk of the sink.

    ``skip`` is the caller's chrome predicate, so a narrowed extraction honours the
    same suppression the whole-page pass applies instead of inventing its own.
    """
    sink = TextSink(limits=limits)
    text, markdown, _title = _emit_subtree(sink, node, skip).result()
    if flags is not None:
        _append_cap_flags(flags, sink)
    return text, markdown


def render_markdown(
    node: DOMNode, limits: ExtractLimits | None = None, flags: list[str] | None = None
) -> str:
    """Render a DOM subtree as markdown through the shared TextSink emitter.

    Emphasis, lists, headings, code and images render as markdown instead of
    being flattened to plain text.
    """
    cap_flags: list[str] = []
    markdown = render_both(node, limits=limits, flags=cap_flags)[1]
    if flags is not None and "markdown_capped" in cap_flags and "markdown_capped" not in flags:
        flags.append("markdown_capped")
    return markdown
