"""Text and markdown emission sink: whitespace collapsing, emphasis, inline
code, lists, blockquotes, images, <hr>.
"""

from __future__ import annotations

from collections.abc import Callable

from crawlutron_extract.html_dom import DOMNode
from crawlutron_extract.url_carrier import caller_visible_text, caller_visible_url

_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_LIST_TAGS = frozenset({"ul", "ol"})
_CODE_TAGS = frozenset({"pre", "code"})

#: Predicate naming an element the caller's sink must not emit.
Skip = Callable[[str, dict[str, str]], bool]


class TextSink:
    """Collects plain-text and markdown parts during one parse pass."""

    def __init__(self, link_collector=None) -> None:
        self._text_parts: list[str] = []
        self._md_parts: list[str] = []
        self._title_parts: list[str] = []
        self._in_code = 0
        self._in_em = 0
        self._in_strong = 0
        self._in_blockquote = 0
        self._in_title = False
        self._in_link = False
        self._link_href = ""
        self._link_text_parts: list[str] = []
        self._list_stack: list[tuple[str, int]] = []
        self._link_collector = link_collector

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
            self._link_text_parts = []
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
            self._link_text_parts.append(data)
            return
        if self._link_collector is not None and self._link_collector.is_in_link():
            return
        if self._in_title:
            self._title_parts.append(data)
        elif self._in_code > 0:
            self._text_parts.append(data)
        else:
            self._text_parts.append(data)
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
        link_text = " ".join("".join(self._link_text_parts).split())
        href = caller_visible_url(self._link_href)
        self._in_link = False
        self._link_href = ""
        self._link_text_parts = []
        if not link_text:
            return
        self.append_text(link_text)
        if href:
            self.append_md(f"[{link_text}]({href})")
        else:
            self.append_md(link_text)

    def append_text(self, text: str) -> None:
        self._text_parts.append(text)

    def append_md(self, text: str) -> None:
        if self._in_blockquote > 0:
            text = "".join("> " + line for line in text.splitlines(True))
        self._md_parts.append(text)

    def _emit(self, text: str) -> None:
        self.append_text(text)
        self.append_md(text)

    def result(self) -> tuple[str, str, str]:
        text = " ".join("".join(self._text_parts).split())
        markdown = "".join(self._md_parts)
        title = " ".join("".join(self._title_parts).split())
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


def render_both(node: DOMNode, skip: Skip | None = None) -> tuple[str, str]:
    """One subtree's text and markdown from a single walk of the sink.

    ``skip`` is the caller's chrome predicate, so a narrowed extraction honours the
    same suppression the whole-page pass applies instead of inventing its own.
    """
    text, markdown, _title = _emit_subtree(TextSink(), node, skip).result()
    return text, markdown


def render_markdown(node: DOMNode) -> str:
    """Render a DOM subtree as markdown through the shared TextSink emitter.

    Emphasis, lists, headings, code and images render as markdown instead of
    being flattened to plain text.
    """
    return render_both(node)[1]


def render_text(node: DOMNode) -> str:
    """The visible text of one subtree, emitted by the same sink as markdown."""
    return render_both(node)[0]
