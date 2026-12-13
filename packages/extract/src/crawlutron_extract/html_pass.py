"""HTML single-pass extraction: text, markdown, metadata, links, frames, forms.

html.parser streaming: memory O(output); delegates collection to collaborators.
"""

from __future__ import annotations

from html import parser as html_parser
from typing import TypedDict

from crawlutron_extract.html_forms_frames import FormFrameCollector
from crawlutron_extract.html_links import LinkCollector
from crawlutron_extract.html_meta import MetadataCollector
from crawlutron_extract.html_tables import TableCollector
from crawlutron_extract.html_text import TextSink
from crawlutron_extract.limits import ExtractLimits
from safe_url import HostPolicy, NormalizedUrl, admit_or_none
from safe_url.url_redaction import mask_urls_for_display, redacted_marker

__all__ = ["extract_html"]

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
    return mask_urls_for_display(srcdoc, keep_fragment=True)


#: A tag outside the ceiling's vocabulary fold: never matched by an end tag, so only an
#: enclosing frame releases it, and the tag dimension cannot grow with the document.
_OVERFLOW_TAG = ""


def _frame_signature(frame: dict) -> tuple[bool, bool, bool, bool]:
    """The suppression a frame contributes: refused frames fold only when this matches."""
    return (frame["boilerplate"], frame["main"], frame["secret_text"], frame["raw_text"])


class _RefusedFrames:
    """Frames past the depth ceiling, folded into one counted entry per signature (#1671).

    Both dimensions are bounded: signatures per tag, and distinct tags (an unknown tag
    folds into one shared bucket, released only by an enclosing frame).
    """

    __slots__ = ("by_tag", "limit")

    def __init__(self, limit: int = 64) -> None:
        self.by_tag: dict[str, dict[tuple[bool, bool, bool, bool], dict]] = {}
        self.limit = limit

    def record(self, tag: str, frame: dict) -> None:
        """Fold a refused frame into its tag's entry, keeping the newest position."""
        key = tag if tag in self.by_tag or len(self.by_tag) < self.limit else _OVERFLOW_TAG
        entries = self.by_tag.setdefault(key, {})
        signature = _frame_signature(frame)
        entry = entries.get(signature)
        if entry is None:
            entries[signature] = {"frame": frame, "count": 1}
            return
        entry["count"] += 1
        entry["frame"]["seq"] = frame["seq"]

    def innermost(self, tag: str) -> dict | None:
        """The entry for ``tag`` whose last occurrence came deepest in the document."""
        entries = self.by_tag.get(tag)
        return max(entries.values(), key=lambda entry: entry["frame"]["seq"]) if entries else None

    def forget(self, tag: str, frame: dict) -> None:
        """Release one count of ``frame``, dropping the entry and tag once empty."""
        entries = self.by_tag[tag]
        entry = entries[_frame_signature(frame)]
        entry["count"] -= 1
        if entry["count"] == 0:
            del entries[_frame_signature(frame)]
        if not entries:
            del self.by_tag[tag]

    def pop_all(self, tag: str) -> list[dict]:
        """Take this tag's folded entries, each carrying its own count."""
        return list(self.by_tag.pop(tag, {}).values())

    def above(self, seq: int) -> list[dict]:
        """Take every entry opened after ``seq``, as closing an enclosing frame releases."""
        taken: list[dict] = []
        for tag in list(self.by_tag):
            entries = self.by_tag[tag]
            for signature in [s for s, entry in entries.items() if entry["frame"]["seq"] > seq]:
                taken.append(entries.pop(signature))
            if not entries:
                del self.by_tag[tag]
        return taken


class _HTMLExtractor(html_parser.HTMLParser):
    def __init__(self, limits, base_url=None, policy=None, _srcdoc_depth=0) -> None:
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
        self._meta = MetadataCollector(self._base_url)
        self._links = LinkCollector(limits, policy)
        self._links.set_base_url(self._base_url)
        self._tables = TableCollector(limits)
        self._nested_tables: list = []
        self._nested_flags: list[str] = []
        self._forms_frames = FormFrameCollector(limits)
        self._text = TextSink(self._links)
        self._srcdoc_depth = _srcdoc_depth
        self._srcdoc_refused = False
        self._depth_refused = False
        self._truncated = False
        self._links_truncated = False
        self._secret_text_depth = 0
        self._secret_text_unclosed = False
        self._raw_text_depth = 0
        self._frame_seq = 0
        self._refused = _RefusedFrames()

    @property
    def _in_boilerplate(self) -> bool:
        return self._boilerplate_depth > 0

    def handle_starttag(self, tag, attrs) -> None:
        attr_dict = {k: (v or "") for k, v in attrs}
        is_boilerplate = tag in _BOILERPLATE_TAGS or _role_is_boilerplate(attr_dict)
        is_main = tag in _MAIN_TAGS or "main" in attr_dict.get("role", "").split()
        secret_text = self._forms_frames.suppresses_text(tag, attr_dict)
        # Void elements never close; pushing one desyncs every later pop (#1940).
        # The stack is depth-capped, and a refused frame still counts its depth (#1671).
        if tag not in _VOID_TAGS:
            self._frame_seq += 1
            frame = {
                "tag": tag,
                "boilerplate": is_boilerplate,
                "main": is_main,
                "secret_text": secret_text,
                "raw_text": tag in _RAW_TEXT_TAGS,
                "seq": self._frame_seq,
            }
            if len(self._open_order) >= self._limits.max_dom_depth:
                # Past the ceiling the frame is refused, but its suppression still applies:
                # a dropped decision would emit a script body this pass exists to withhold.
                self._truncated = True
                self._depth_refused = True
                self._record_refused(tag, frame)
            else:
                self._open_by_tag.setdefault(tag, []).append(frame)
                self._open_order.append(frame)
            if secret_text:
                self._secret_text_depth += 1
            if frame["raw_text"]:
                self._raw_text_depth += 1
            if is_boilerplate:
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
        if srcdoc and self._srcdoc_depth < 5:
            self._srcdoc_depth += 1
            nested = _HTMLExtractor(
                self._limits,
                base_url=self._base_url._raw if self._base_url is not None else None,
                policy=self._policy,
                _srcdoc_depth=self._srcdoc_depth,
            )
            nested.feed(srcdoc)
            nested.close()
            nr = nested.result()
            self._text.append_text(nr["text"])
            self._text.append_md(nr["markdown"])
            for link in nr["links"]:
                self._links.add_link(link)
            self._links.add_links_refused(nr["links_refused"])
            self._forms_frames.add_frames(nr["frames"])
            self._forms_frames.add_forms(nr["forms"])
            self._nested_tables.extend(nr["tables"])
            self._nested_flags.extend(nr["flags"])
            self._meta.merge_metadata(nr["metadata"])
            if nr["truncated"]:
                self._truncated = True
            if "srcdoc_depth_refused" in nr["flags"]:
                self._truncated = True
                self._srcdoc_refused = True
            carried = _carried_srcdoc(srcdoc, nr["flags"])
            self._srcdoc_depth -= 1
        elif srcdoc:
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

    def _record_refused(self, tag: str, frame: dict) -> None:
        """Fold a refused frame into one count per tag and suppression signature."""
        self._refused.record(tag, frame)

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

    def _end_secret_body(self) -> None:
        """Close any suppression still open at document end, and set the flag that reports it."""
        if self._secret_text_depth:
            self._secret_text_unclosed = True
        self._secret_text_depth = 0

    def handle_data(self, data) -> None:
        if self._secret_text_depth:
            return
        self._meta.handle_data(data)
        self._links.handle_data(data)
        data = data.replace("\x00", "")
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
            flags.append("form_value_withheld")
        if frames_capped:
            flags.append("frames_capped")
        if self._secret_text_unclosed:
            flags.append("secret_text_unclosed")
        if table_flags & 1:
            flags.append("nested_table_flattened")
        if table_flags & 2:
            flags.append("table_grid_degraded")
        flags.extend(flag for flag in self._nested_flags if flag not in flags)
        return flags

    def result(self) -> _HtmlResult:
        self._end_secret_body()
        text, markdown, title = self._text.result()
        if title:
            self._meta.set_title(title)
        tables, _, table_flags, tables_truncated = self._tables.result()
        tables = tables + self._nested_tables
        forms, frames = self._forms_frames.result()
        links, links_refused = self._links.result()
        metadata = self._meta.result()
        forms_capped = self._forms_frames.forms_capped
        fields_capped = self._forms_frames.fields_capped
        frames_capped = self._forms_frames.frames_capped
        truncated = (
            self._truncated
            or self._srcdoc_refused
            or tables_truncated
            or self._links._links_truncated
            or forms_capped
            or fields_capped
            or frames_capped
        )
        markdown = markdown + self._tables.markdown()
        flags = self._flags(forms_capped, fields_capped, frames_capped, table_flags)
        if len(text) > self._limits.max_text_chars:
            text = text[: self._limits.max_text_chars]
            truncated = True
        if len(markdown) > self._limits.max_markdown_chars:
            markdown = markdown[: self._limits.max_markdown_chars]
            truncated = True
            flags.append("markdown_capped")
        return {
            "text": text,
            "markdown": markdown[: self._limits.max_markdown_chars],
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
