"""HTML single-pass extraction: text, markdown, metadata, links, frames, forms.

html.parser streaming: memory O(output); delegates collection to collaborators.
"""

from __future__ import annotations

from html import parser as html_parser
from typing import TypedDict

from crawlutron_extract.html_dom import FORM_VALUE_WITHHELD_FLAG
from crawlutron_extract.html_forms_frames import FormFrameCollector
from crawlutron_extract.html_links import LinkCollector
from crawlutron_extract.html_meta import MetadataCollector
from crawlutron_extract.html_refused import RefusedFrames
from crawlutron_extract.html_tables import TableBudget, TableCollector
from crawlutron_extract.html_text import TextSink
from crawlutron_extract.limits import ExtractLimits, depth_exceeded
from safe_url import HostPolicy, NormalizedUrl, admit_or_none
from safe_url.url_redaction import mask_urls_for_display, redacted_marker

__all__ = ["extract_html", "is_boilerplate"]

#: Upper bound on every ``feed`` slice so no single handle_data chunk is huge.
_FEED_WINDOW = 65_536
_BOILERPLATE_TAGS = frozenset({"nav", "aside", "footer", "script", "style"})
#: A raw-text element's body is code or CSS, never prose: it is withheld at any depth.
_RAW_TEXT_TAGS = frozenset({"script", "style"})
_ROLE_BOILERPLATE = frozenset({"banner", "navigation", "search", "complementary", "contentinfo"})
_MAIN_TAGS = frozenset({"article", "main"})
#: HTML void elements never close, so they never enter the depth stack (#1940).
_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


def is_boilerplate(tag: str, attrs: dict[str, str]) -> bool:
    """The one chrome opinion: a node is chrome when its tag or its role says so."""
    return tag in _BOILERPLATE_TAGS or _role_is_boilerplate(attrs)


def _role_is_boilerplate(attrs: dict[str, str]) -> bool:
    return any(token in _ROLE_BOILERPLATE for token in attrs.get("role", "").split())


class _HtmlResult(TypedDict):
    text: str
    markdown: str
    metadata: dict[str, str]
    links: list[NormalizedUrl]
    frames: list[dict]
    forms: list[dict]
    tables: list[list[list[str]]]
    truncated: bool
    found_main: bool
    links_refused: int
    flags: list[str]


def extract_html(
    content: str,
    limits: ExtractLimits,
    base_url: str | None = None,
    policy: HostPolicy | None = None,
) -> _HtmlResult:
    extractor = _HTMLExtractor(limits, base_url=base_url, policy=policy)
    extractor.feed(content)
    extractor.close()
    return extractor.result()


def _carried_srcdoc(srcdoc: str, flags: list[str]) -> str:
    """The sub-document a frame row may carry: masked, or the marker when it withheld."""
    if "form_value_withheld" in flags:
        return redacted_marker()
    return mask_urls_for_display(srcdoc, keep_fragment=True, strict_tokens=False)


def _run_nested(extractor, srcdoc: str) -> _HtmlResult:
    """Parse one srcdoc document sharing the parent's table budget."""
    nested = _HTMLExtractor(
        extractor._limits,
        base_url=extractor._base_url._raw if extractor._base_url is not None else None,
        policy=extractor._policy,
        _srcdoc_depth=extractor._srcdoc_depth,
        _table_budget=extractor._table_budget,
    )
    nested.feed(srcdoc)
    nested.close()
    return nested.result()


def _merge_tables(target: list[list[list[str]]], tables: list[list[list[str]]]) -> None:
    """Append the nested tables already admitted by the shared budget."""
    for table in tables:
        target.append(table)


def _merge_flags(target: list[str], flags: list[str]) -> None:
    """Append nested flags once each, preserving first-seen order."""
    for flag in flags:
        if flag not in target:
            target.append(flag)


def _cap_tables(
    tables: list[list[list[str]]], limit: int, table_flags: int, truncated: bool
) -> tuple[list[list[list[str]]], int, bool]:
    """Slice any merged tables past max_tables and mark table_capped/truncated."""
    if len(tables) > limit:
        return tables[:limit], table_flags | 8, True
    return tables, table_flags, truncated


def _strip_nul(data: str) -> str:
    """Remove NUL characters without copying a chunk that has none."""
    if "\x00" in data:
        return data.replace("\x00", "")
    return data


class _BoundedFeed(html_parser.HTMLParser):
    def feed(self, data: str) -> None:
        """Feed input in bounded windows so every handle_data chunk stays capped."""
        for start in range(0, len(data), _FEED_WINDOW):
            super().feed(data[start : start + _FEED_WINDOW])


class _HTMLExtractor(_BoundedFeed):
    def __init__(self, limits, base_url=None, policy=None, _srcdoc_depth=0, _table_budget=None) -> None:
        super().__init__(convert_charrefs=True)
        self._limits = limits
        self._open_by_tag: dict[str, list[dict]] = {}
        self._open_order: list[dict] = []
        self._open_frames_examined = 0
        self._in_main = 0
        self._boilerplate_depth = 0
        self._found_main = False
        self._policy = policy
        self._base_url = None
        if base_url is not None and policy is not None:
            try:
                self._base_url = admit_or_none(base_url, policy=policy)
            except ValueError:
                pass
        self._meta = MetadataCollector(self._base_url, limits)
        self._links = LinkCollector(limits, policy)
        self._links.set_base_url(self._base_url)
        self._table_budget = (
            TableBudget(limits.max_table_chars, limits.max_tables) if _table_budget is None else _table_budget
        )
        self._tables = TableCollector(limits, self._table_budget)
        self._nested_tables: list = []
        self._nested_flags: list[str] = []
        self._forms_frames = FormFrameCollector(limits)
        self._text = TextSink(self._links, limits)
        self._srcdoc_depth = _srcdoc_depth
        self._srcdoc_refused = False
        self._depth_refused = False
        self._truncated = False
        self._links_truncated = False
        self._secret_text_depth = 0
        self._secret_text_unclosed = False
        self._raw_text_depth = 0
        self._frame_seq = 0
        self._refused = RefusedFrames()

    @property
    def _in_boilerplate(self) -> bool:
        return self._boilerplate_depth > 0

    def handle_starttag(self, tag, attrs) -> None:
        attr_dict = {k: (v or "") for k, v in attrs}
        chrome = is_boilerplate(tag, attr_dict)
        is_main = tag in _MAIN_TAGS or "main" in attr_dict.get("role", "").split()
        secret_text = self._forms_frames.suppresses_text(tag, attr_dict)
        # Void elements never close; pushing one desyncs every later pop (#1940).
        # The stack is depth-capped, and a refused frame still counts its depth (#1671).
        if tag not in _VOID_TAGS:
            self._frame_seq += 1
            frame = {
                "tag": tag,
                "boilerplate": chrome,
                "main": is_main,
                "secret_text": secret_text,
                "raw_text": tag in _RAW_TEXT_TAGS,
                "seq": self._frame_seq,
            }
            if depth_exceeded(len(self._open_order), self._limits.max_dom_depth):
                # Past the ceiling the frame is refused, but its suppression still applies:
                # a dropped decision would emit a script body this pass exists to withhold.
                self._truncated = True
                self._depth_refused = True
                self._refused.record(tag, frame)
            else:
                self._open_by_tag.setdefault(tag, []).append(frame)
                self._open_order.append(frame)
            if secret_text:
                self._secret_text_depth += 1
            if frame["raw_text"]:
                self._raw_text_depth += 1
            if chrome:
                self._boilerplate_depth += 1
            if is_main:
                self._in_main += 1
                self._found_main = True
        if tag == "base" and attr_dict.get("href") and self._policy is not None:
            href = attr_dict["href"]
            resolved = self._base_url.resolve(href) if self._base_url is not None else None
            if resolved is None:
                try:
                    resolved = NormalizedUrl(href, policy=self._policy)
                except ValueError:
                    resolved = None
            if resolved is not None:
                self._base_url = resolved
                self._meta.set_base_url(self._base_url)
                self._links.set_base_url(self._base_url)
        if tag == "a":
            self._links.handle_starttag(tag, attr_dict)
        elif tag in ("iframe", "frame"):
            self._handle_frame_start(attr_dict)
        elif tag in ("form", "input", "button", "select", "option", "textarea"):
            self._forms_frames.handle_starttag(tag, attr_dict)
        self._meta.handle_starttag(tag, attr_dict)
        if self._in_boilerplate:
            return
        self._text.handle_starttag(tag, attr_dict)
        self._tables.handle_starttag(tag, attr_dict)

    def _handle_frame_start(self, attrs: dict[str, str]) -> None:
        srcdoc = attrs.get("srcdoc", "")
        carried: str | None = None
        if srcdoc and self._srcdoc_depth < 5 and not self._forms_frames.frames_full:
            self._srcdoc_depth += 1
            nr = _run_nested(self, srcdoc)
            self._text.append_text(nr["text"])
            self._text.append_md(nr["markdown"])
            for link in nr["links"]:
                self._links.add_link(link)
            self._links.add_links_refused(nr["links_refused"])
            self._forms_frames.add_frames(nr["frames"])
            self._forms_frames.add_forms(nr["forms"])
            _merge_tables(self._nested_tables, nr["tables"])
            _merge_flags(self._nested_flags, nr["flags"])
            self._meta.merge_metadata(nr["metadata"])
            if nr["truncated"]:
                self._truncated = True
            if "srcdoc_depth_refused" in nr["flags"]:
                self._truncated = True
                self._srcdoc_refused = True
            carried = _carried_srcdoc(srcdoc, nr["flags"])
            self._srcdoc_depth -= 1
        elif srcdoc and not self._forms_frames.frames_full:
            self._truncated = True
            self._srcdoc_refused = True
            carried = redacted_marker()
        elif attrs.get("srcdoc") is not None:
            carried = ""
        if not self._forms_frames.handle_frame_start(attrs, carried):
            self._truncated = True

    def handle_endtag(self, tag) -> None:
        if tag == "select":
            self._close_open_options()
        closed_refused = self._close_refused(tag)
        if closed_refused is None:
            for closed in self._pop_enclosing(tag):
                self._close_frame(closed)
        else:
            # A refused frame closes the kept frames opened inside it, as a kept one does.
            self._unwind_above(closed_refused)
        if tag == "a":
            self._links.handle_endtag(tag)
        self._meta.handle_endtag(tag)
        # Form state closes even inside boilerplate: its start tags are always seen.
        self._forms_frames.handle_endtag(tag)
        if self._in_boilerplate:
            return
        self._text.handle_endtag(tag)
        self._tables.handle_endtag(tag)

    def _pop_tail(self) -> dict:
        """Pop the innermost kept frame, releasing the refused frames it enclosed."""
        frame = self._open_order.pop()
        siblings = self._open_by_tag[frame["tag"]]
        siblings.pop()
        if not siblings:
            del self._open_by_tag[frame["tag"]]
        self._open_frames_examined += 1
        self._release_refused_above(frame["seq"])
        return frame

    def _release_refused_above(self, seq: int) -> None:
        """Close every refused frame opened inside the kept frame that just closed."""
        for entry in self._refused.above(seq):
            for _ in range(entry["count"]):
                self._close_frame(entry["frame"])

    def _unwind_above(self, seq: int) -> None:
        """Close every kept frame opened after ``seq``, as the enclosing end tag would."""
        while self._open_order and self._open_order[-1]["seq"] > seq:
            self._close_frame(self._pop_tail())

    def _close_open_options(self) -> None:
        """An omitted ``</option>`` must not keep suppression open past its select (#1951)."""
        while self._open_by_tag.get("option"):
            for frame in self._pop_enclosing("option"):
                self._close_frame(frame)
        for entry in self._refused.pop_all("option"):
            for _ in range(entry["count"]):
                self._close_frame(entry["frame"])

    def _close_refused(self, tag: str) -> int | None:
        """Close this tag's innermost refused frame, returning its position when it wins."""
        entry = self._refused.innermost(tag)
        if entry is None:
            return None
        kept = self._open_by_tag.get(tag)
        if kept and kept[-1]["seq"] > entry["frame"]["seq"]:
            return None
        self._close_frame(entry["frame"])
        self._refused.forget(tag, entry["frame"])
        return entry["frame"]["seq"]

    def _close_frame(self, frame: dict) -> None:
        """Release the depth a closed frame held, in whatever way it held it."""
        if frame["secret_text"]:
            self._secret_text_depth -= 1
        if frame["raw_text"]:
            self._raw_text_depth -= 1
        if frame["boilerplate"]:
            self._boilerplate_depth -= 1
        if frame["main"]:
            self._in_main -= 1

    def _pop_enclosing(self, tag: str) -> list[dict]:
        """Pop the nearest frame for ``tag`` and every frame it encloses.

        The per-tag index answers the lookup, and the tail unwind does the work.
        """
        frames = self._open_by_tag.get(tag)
        if not frames:
            return []
        target = frames[-1]
        closed: list[dict] = []
        while self._open_order:
            frame = self._pop_tail()
            closed.append(frame)
            if frame is target:
                break
        return closed

    def handle_data(self, data) -> None:
        if self._secret_text_depth:
            return
        self._meta.handle_data(data)
        self._links.handle_data(data)
        data = _strip_nul(data)
        if self._raw_text_depth:
            # Code and CSS bodies never become prose, but meta/links already saw them.
            return
        if self._in_boilerplate and self._in_main == 0:
            return
        if self._tables.in_table <= 1:
            self._text.handle_data(data)
        self._tables.handle_data(data)
        self._forms_frames.handle_data(data)

    def _flags(
        self, forms_capped: bool, fields_capped: bool, frames_capped: bool, table_flags: int
    ) -> list[str]:
        """The caller-visible flag roster, one row per refused, capped or withheld thing."""
        flags: list[str] = []
        if self._srcdoc_refused:
            flags.append("srcdoc_depth_refused")
        if self._depth_refused:
            flags.append("dom_depth_refused")
        if forms_capped:
            flags.append("forms_capped")
        if fields_capped:
            flags.append("fields_capped")
        if self._forms_frames.value_withheld:
            flags.append(FORM_VALUE_WITHHELD_FLAG)
        if frames_capped:
            flags.append("frames_capped")
        if self._secret_text_unclosed:
            flags.append("secret_text_unclosed")
        if table_flags & 1:
            flags.append("nested_table_flattened")
        if table_flags & 2:
            flags.append("table_grid_degraded")
        if table_flags & 16:
            flags.append("table_rows_capped")
        if table_flags & 4:
            flags.append("table_cell_capped")
        if table_flags & 8:
            flags.append("table_capped")
        if table_flags & 32:
            flags.append("table_cols_capped")
        flags.extend(flag for flag in self._nested_flags if flag not in flags)
        return flags

    def result(self) -> _HtmlResult:
        if self._secret_text_depth:
            self._secret_text_unclosed = True
        self._secret_text_depth = 0
        text, markdown = self._text.result()
        tables, _, table_flags, tables_truncated = self._tables.result()
        tables, table_flags, tables_truncated = _cap_tables(
            tables + self._nested_tables, self._limits.max_tables, table_flags, tables_truncated
        )
        forms, frames = self._forms_frames.result()
        links, links_refused = self._links.result()
        metadata = self._meta.result()
        forms_capped = self._forms_frames.forms_capped
        fields_capped = self._forms_frames.fields_capped
        frames_capped = self._forms_frames.frames_capped
        remaining_markdown = max(0, self._limits.max_markdown_chars - len(markdown))
        markdown = markdown + self._tables.markdown(remaining_markdown)
        markdown_capped = self._text.markdown_capped or self._tables.markdown_capped
        text_capped = self._text.text_capped
        title_capped = self._meta.title_capped
        truncated = (
            self._truncated
            or self._srcdoc_refused
            or tables_truncated
            or self._links._links_truncated
            or forms_capped
            or fields_capped
            or frames_capped
            or text_capped
            or markdown_capped
            or title_capped
            or self._meta.metadata_capped
        )
        flags = self._flags(forms_capped, fields_capped, frames_capped, table_flags)
        if text_capped and "text_capped" not in flags:
            flags.append("text_capped")
        if markdown_capped and "markdown_capped" not in flags:
            flags.append("markdown_capped")
        if title_capped and "title_capped" not in flags:
            flags.append("title_capped")
        if self._meta.metadata_capped and "metadata_capped" not in flags:
            flags.append("metadata_capped")
        return {
            "text": text,
            "markdown": markdown,
            "metadata": metadata,
            "links": links,
            "frames": frames,
            "forms": forms,
            "tables": tables,
            "truncated": truncated,
            "found_main": self._found_main,
            "links_refused": links_refused,
            "flags": flags,
        }
