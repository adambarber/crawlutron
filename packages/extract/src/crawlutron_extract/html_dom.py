"""Bounded DOM builder for schema-driven extraction.

Hard caps on node count and depth; streaming fast path is the default.
"""

from __future__ import annotations

from html import parser as html_parser

from crawlutron_extract.limits import depth_exceeded
from safe_url.secret_name_opinion import NameSink, is_secret_name
from safe_url.url_redaction import mask_urls_for_display

#: Control types whose value is a secret by declaration, not by name.
_SECRET_CONTROL_TYPES = frozenset({"hidden", "password"})

#: Set on a node whose value was withheld, so a caller reads a marker, never a guess.
WITHHELD_ATTRIBUTE = "data-crawlutron-withheld"

#: Flag a walk sets when it saw ``build_dom`` withhold a value, so no two walks disagree.
FORM_VALUE_WITHHELD_FLAG = "form_value_withheld"


def is_secret_by_name(attrs: dict[str, str]) -> bool:
    """True when the control's NAME is a secret marker, matched segment-exactly."""
    return is_secret_name(attrs.get("name") or "", sink=NameSink.CALLER_VISIBLE)


def is_secret_by_type(attrs: dict[str, str]) -> bool:
    """True when the control's declared type is hidden or password."""
    return (attrs.get("type") or "").strip().lower() in _SECRET_CONTROL_TYPES


def is_secret_control(attrs: dict[str, str]) -> bool:
    """True when a control's value must never be copied to caller-visible output.

    Secret by declared type (hidden/password) OR by a segment-exact secret name;
    a name merely containing a marker such as "code" is not secret (#1948).
    """
    return is_secret_by_type(attrs) or is_secret_by_name(attrs)


class DOMNode:
    """A node in the bounded extraction DOM."""

    def __init__(self, tag: str, attrs: dict[str, str], parent: DOMNode | None = None) -> None:
        self.tag = tag
        self.attrs = dict(attrs)
        self.parent = parent
        self.children: list[DOMNode] = []
        self._text = ""

    def add_text(self, text: str) -> None:
        self._text += text

    def add_child(self, child: DOMNode) -> None:
        self.children.append(child)

    def get_attribute(self, name: str) -> str | None:
        return self.attrs.get(name)

    def get_text(self) -> str:
        """All descendant text concatenated."""
        parts = [self._text]
        for child in self.children:
            parts.append(child.get_text())
        return "".join(parts)


class DOMBuilder(html_parser.HTMLParser):
    """Builds a bounded DOM tree from HTML using html.parser."""

    def __init__(self, max_nodes: int, max_depth: int) -> None:
        super().__init__(convert_charrefs=True)
        self.max_nodes = max_nodes
        self.max_depth = max_depth
        self.root: DOMNode | None = None
        self._stack: list[DOMNode] = []
        self._open_by_tag: dict[str, list[DOMNode]] = {}
        self._node_count = 0
        self._truncated = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._truncated:
            return
        if self._node_count >= self.max_nodes:
            self._truncated = True
            return
        if depth_exceeded(len(self._stack), self.max_depth):
            self._truncated = True
            return
        attr_dict = {k: (v or "") for k, v in attrs}
        node = DOMNode(tag, attr_dict, self._stack[-1] if self._stack else None)
        if self._stack:
            self._stack[-1].add_child(node)
        else:
            self.root = node
        self._stack.append(node)
        self._open_by_tag.setdefault(tag, []).append(node)
        self._node_count += 1

    def handle_endtag(self, tag: str) -> None:
        """Close the nearest open ``tag``, implicitly closing what opened after it.

        A stray end tag closes nothing; the streaming pass makes the same choice,
        so ``build_dom`` and ``extract().text`` never disagree about nesting (#1948).
        """
        if tag not in self._open_by_tag:
            return
        while self._stack:
            node = self._stack.pop()
            frames = self._open_by_tag.get(node.tag)
            if frames:
                frames.pop()
                if not frames:
                    del self._open_by_tag[node.tag]
            if node.tag == tag:
                return

    def handle_data(self, data: str) -> None:
        if self._truncated:
            return
        if self._stack:
            self._stack[-1].add_text(data)

    def result(self) -> tuple[DOMNode | None, bool]:
        if self.root is None:
            return None, self._truncated
        if len(self._stack) > 0:
            # Multiple top-level elements: wrap in synthetic root
            synthetic = DOMNode("root", {}, None)
            for root_child in self._stack:
                synthetic.add_child(root_child)
            return synthetic, self._truncated
        return self.root, self._truncated


def build_dom(content: str, max_nodes: int, max_depth: int) -> tuple[DOMNode | None, bool, bool]:
    """Build a bounded DOM tree from HTML.

    Full documents parse as-is; fragments wrap so <html>/<body> never duplicate.
    Returns the root, the truncation signal, and whether any value was withheld.
    """
    builder = DOMBuilder(max_nodes, max_depth)
    full = _is_full_document(content)
    if full:
        builder.feed(content)
    else:
        builder.feed("<html><body>" + content + "</body></html>")
    builder.close()
    root, truncated = builder.result()
    # Wrapped fragments expose their <body> root; full documents keep their real
    # <html> root so html/body selectors match exactly once.
    if not full and root is not None and root.tag == "html" and root.children:
        root = root.children[0]
    withheld = False
    if root is not None:
        withheld = _redact_secret_subtrees(root)
    return root, truncated, withheld


def _redact_secret_subtrees(root: DOMNode) -> bool:
    """Withhold secret control values once, before any sink reads the tree (#1948).

    Sink-level fixes leak: get_text concatenates descendants and markdown re-walks.
    """
    withheld = False
    pending = [root]
    while pending:
        node = pending.pop()
        pending.extend(node.children)
        if node.tag == "textarea" and is_secret_control(node.attrs):
            node._text = ""
            _clear_subtree_text(node)
            _mark_withheld(node)
            withheld = True
        elif node.tag == "select" and is_secret_control(node.attrs):
            # A secret select's own text and value are values like any option's: a page
            # can put the secret beside the options, where no option subtree catches it.
            node._text = ""
            node.attrs.pop("value", None)
            _mark_withheld(node)
            _withhold_options(node)
            withheld = True
        elif node.tag == "option" and is_secret_control(node.attrs):
            # The streaming pass withholds a secret option inside any select; the DOM
            # walk has to reach the same verdict or the narrowed read leaks it (#1951).
            _withhold_option(node)
            withheld = True
        elif is_secret_control(node.attrs) and node.attrs.pop("value", None) is not None:
            _mark_withheld(node)
            withheld = True
        if node.tag in ("iframe", "frame"):
            for attribute in ("src", "srcdoc"):
                if attribute not in node.attrs:
                    continue
                strict = attribute != "srcdoc"
                node.attrs[attribute] = mask_urls_for_display(
                    node.attrs[attribute],
                    keep_fragment=True,
                    strict_tokens=strict,
                )
    return withheld


def _mark_withheld(node: DOMNode) -> None:
    """Record the omission on the node: a caller distinguishes it from a literal value."""
    node.attrs[WITHHELD_ATTRIBUTE] = ""


def _clear_subtree_text(node: DOMNode) -> None:
    """Drop every descendant's text so no child can re-supply a secret body."""
    pending = list(node.children)
    while pending:
        child = pending.pop()
        child._text = ""
        pending.extend(child.children)


def _withhold_option(option: DOMNode) -> None:
    """Withhold one option: a value-less option submits its text as its value."""
    option._text = ""
    _clear_subtree_text(option)
    option.attrs.pop("value", None)
    _mark_withheld(option)


def _withhold_options(select: DOMNode) -> None:
    """Withhold a secret select's option values, text included.

    A value-less option submits its text, so clearing the text is the only way a
    raw-subtree sink cannot re-supply the value (#1951).
    """
    pending = list(select.children)
    while pending:
        child = pending.pop()
        pending.extend(child.children)
        if child.tag == "option":
            _withhold_option(child)


def _is_full_document(content: str) -> bool:
    """True when ``content`` already carries its own <html> document root."""
    stripped = content.lstrip()
    return stripped.lower().startswith(("<html", "<!doctype"))
