"""Office container extraction (DOCX, PPTX, XLSX, EPUB) via zip+XML.

Regex-based XML parsing; DTD/DOCTYPE refused; outputs bounded by limits and deadline.
"""

from __future__ import annotations

import time
import zipfile
from collections.abc import Callable, Iterator

from crawlutron_extract.limits import ExtractLimits, empty_result
from crawlutron_extract.office_frame import frame_office_container, read_zip_member
from crawlutron_extract.office_notes import notes_member_name
from safe_url.safe_regex import compile_bounded as compile_bounded
from safe_url.safe_regex import match_bounded as match_bounded

__all__ = ["extract_office"]

type _Zip = zipfile.ZipFile
type _Strs = list[str]
type _Lim = ExtractLimits
type _Bud = dict[str, int]
type _Stop = Callable[[], bool]
type _Spine = tuple[list[str], dict[str, str], set[str], str]


#: DOCTYPE/ENTITY markers must be refused: never expand external entities (XML bomb).
_DTD_MARKERS = ("<!doctype", "<!entity")

_HEADING_PREFIXES = {"Heading1": "# ", "Heading2": "## ", "Heading3": "### "}


def _find_tag_texts(xml: str, tag: str) -> list[str]:
    """Return inner text of each complete <tag ...>...</tag> with no nested markup."""
    open_marker = f"<{tag}"
    close_marker = f"</{tag}>"
    out: list[str] = []
    pos = 0
    while True:
        start = xml.find(open_marker, pos)
        if start < 0:
            return out
        after = start + len(open_marker)
        i = after
        while i < len(xml):
            ch = xml[i]
            if ch == ">":
                break
            if ch == "<":
                i = -1
                break
            i += 1
        if i < 0:
            pos = after
            continue
        content_start = i + 1
        lt = xml.find("<", content_start)
        if lt < 0:
            return out
        if not xml.startswith(close_marker, lt):
            pos = after
            continue
        out.append(xml[content_start:lt])
        pos = lt + len(close_marker)


def _find_pstyle(text: str) -> str | None:
    """Return the w:pStyle val, or None when absent."""
    marker = '<w:pStyle w:val="'
    start = text.find(marker)
    if start < 0:
        return None
    value_start = start + len(marker)
    end = text.find('"', value_start)
    if end <= value_start:
        return None
    return text[value_start:end]


def _has_sld_num_ph(text: str) -> bool:
    """True when text contains a p:ph slide-number placeholder marker."""
    marker = "<p:ph"
    pos = 0
    while True:
        start = text.find(marker, pos)
        if start < 0:
            return False
        after = start + len(marker)
        if after < len(text):
            nxt = text[after]
            if nxt.isalnum() or nxt == "_":
                pos = after
                continue
        i = after
        while i < len(text):
            ch = text[i]
            if ch in '<>"':
                break
            if text.startswith('type="sldNum"', i):
                return True
            i += 1
        pos = after


#: SpreadsheetML inline strings and shared strings. Linear scan (no regex): the
#: former bounded ``<t[^<>]*>([^<]*)</t>`` pattern is static-literal and stays
#: linear only by construction, so we scan deterministically (#2408).
def _t_tag_texts(text: str) -> list[str]:
    """Text content of each ``<t ...>...</t>`` span (linear, no regex)."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        start = text.find("<t", i)
        if start == -1:
            break
        j = start + 2
        while j < n and text[j] != "<" and text[j] != ">":
            j += 1
        if j >= n or text[j] == "<":
            i = start + 2
            continue
        content_start = j + 1
        k = content_start
        while k < n and text[k] != "<":
            k += 1
        if text.startswith("</t>", k):
            out.append(text[content_start:k])
            i = k + 4
        else:
            i = start + 2
    return out


def _cell_type_attr(head: str) -> str | None:
    """Value of the ``t="..."`` cell attribute, or None (linear, no regex)."""
    i = 0
    n = len(head)
    while i < n:
        j = head.find('t="', i)
        if j == -1:
            return None
        if j == 0 or not (head[j - 1] == "_" or head[j - 1].isalnum()):
            k = j + 3
            while k < n and head[k] != '"':
                k += 1
            if k < n:
                return head[j + 3 : k]
            return None
        i = j + 1
    return None


#: EPUB container OPF rootfile path: an optional namespace prefix, then a bounded span.
def _epub_attr_value(tag: str, name: str) -> str | None:
    """Return the value of a quoted ``name="..."`` attribute in ``tag``.

    Linear scan; preserves the retired regex semantics (first quoted, non-empty match).
    """
    needle = name + '="'
    pos = 0
    while pos <= len(tag) - len(needle):
        idx = tag.find(needle, pos)
        if idx == -1:
            return None
        end = tag.find('"', idx + len(needle))
        if end == -1:
            return None
        value = tag[idx + len(needle) : end]
        if value:
            return value
        pos = idx + 1
    return None


def _find_attr_match(tag: str, name: str) -> _MiniMatch | None:
    value = _epub_attr_value(tag, name)
    if value is None:
        return None
    return _MiniMatch(f'{name}="{value}"', value)


class _MiniMatch:
    __slots__ = ("_groups",)

    def __init__(self, *groups: str) -> None:
        self._groups = groups

    def group(self, n: int = 0) -> str:
        return self._groups[n]


def _find_opf_rootfile_path(text: str) -> _MiniMatch | None:
    """Find EPUB container rootfile full-path (linear, no regex)."""
    needle = "rootfile"
    pos = 0
    while pos <= len(text) - len(needle):
        idx = text.find(needle, pos)
        if idx == -1:
            return None
        # accept optional "<ns:" prefix immediately before rootfile
        start = idx
        if idx > 0 and text[idx - 1] == ":":
            # walk back over namespace chars
            j = idx - 2
            while j >= 0 and (text[j].isalnum() or text[j] == "_"):
                j -= 1
            if j >= 0 and text[j] == "<":
                start = j
        # scan forward up to 512 chars, no < or >
        limit = min(len(text), idx + len(needle) + 512)
        i = idx + len(needle)
        while i < limit:
            ch = text[i]
            if ch in {"<", ">"}:
                break
            if text.startswith('full-path="', i):
                value_start = i + len('full-path="')
                end = text.find('"', value_start)
                if end == -1:
                    break
                if end > value_start:
                    return _MiniMatch(text[start : end + 1], text[value_start:end])
            i += 1
        pos = idx + 1
    return None


def _findall_itemref_idrefs(text: str) -> list[str]:
    """Find EPUB spine itemref idref values (linear, no regex)."""
    needle = "<itemref"
    out: list[str] = []
    pos = 0
    while pos < len(text):
        idx = text.find(needle, pos)
        if idx == -1:
            break
        after = idx + len(needle)
        # scan within tag but do not cross < >
        j = after
        tag_end = -1
        while j < len(text):
            ch = text[j]
            if ch == "<":
                # malformed / nested: recover idref from scanned region, then continue at '<'
                tag_end = -2  # sentinel: unclosed due to '<'
                break
            if ch == ">":
                tag_end = j
                break
            j += 1
        if tag_end == -1:
            # EOF without closing '>': recover from scanned region
            region = text[idx:j]
            value = _extract_idref_from_region(region)
            if value:
                out.append(value)
            break
        if tag_end == -2:
            region = text[idx:j]
            value = _extract_idref_from_region(region)
            if value:
                out.append(value)
            pos = j  # continue at '<' so next <itemref can be found
            continue
        region = text[idx : tag_end + 1]
        value = _extract_idref_from_region(region)
        if value:
            out.append(value)
        pos = tag_end + 1
    return out


def _extract_idref_from_region(region: str) -> str | None:
    """Extract first non-empty idref="..." value from an itemref tag region."""
    # original: <itemref[^<>]+idref="([^"]+)" means >=1 char between <itemref and idref="
    needle_attr = 'idref="'
    search = len("<itemref") + 1
    while search <= len(region) - len(needle_attr):
        attr_idx = region.find(needle_attr, search)
        if attr_idx == -1:
            break
        end = region.find('"', attr_idx + len(needle_attr))
        if end == -1:
            break
        value = region[attr_idx + len(needle_attr) : end]
        if value:
            return value
        search = attr_idx + 1
    return None


def _iter_manifest_item_tags(text: str):
    """Yield manifest <item ...> tags as _MiniMatch(group0) (linear, no regex)."""
    needle = "<item"
    pos = 0
    while pos < len(text):
        idx = text.find(needle, pos)
        if idx == -1:
            return
        after = idx + len(needle)
        # \b boundary: next char must not be alnum or underscore
        if after < len(text) and (text[after].isalnum() or text[after] == "_"):
            pos = after
            continue
        j = after
        while j < len(text):
            ch = text[j]
            if ch == ">":
                yield _MiniMatch(text[idx : j + 1])
                pos = j + 1
                break
            if ch == "<":
                # malformed
                pos = idx + 1
                break
            j += 1
        else:
            return


def _v_tag_texts(text: str) -> list[str]:
    """Text content of each ``<v>...</v>`` span (linear, no regex)."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        start = text.find("<v>", i)
        if start == -1:
            break
        content_start = start + 3
        k = content_start
        while k < n and text[k] != "<":
            k += 1
        if text.startswith("</v>", k):
            out.append(text[content_start:k])
            i = k + 4
        else:
            i = start + 3
    return out


#: XML declaration / PI / comment / tag stripping: linear scanner, no regex/timeout.
#: A body may hold a ``<`` but not one opening nested markup -- which keeps scans linear.

#: Monotonic clock seam: tests pin it, production reads the real clock.
_now = time.monotonic


def _complete_spans(
    text: str,
    tag: str,
    *,
    word_bounded: bool = False,
    deadline_hit: Callable[[], bool] | None = None,
) -> Iterator[tuple[int, int, str]]:
    """Yield ``(start, end, span)`` for each complete ``<tag ...>...</tag>``.

    The cursor advances past each span, so no candidate rescans the tail: linear.
    """
    open_marker = f"<{tag}"
    close_marker = f"</{tag}>"
    cursor = 0
    while True:
        if deadline_hit is not None and deadline_hit():
            return
        start = text.find(open_marker, cursor)
        if start < 0:
            return
        after = start + len(open_marker)
        if word_bounded and after < len(text):
            next_char = text[after]
            if next_char.isalnum() or next_char == "_":
                cursor = after
                continue
        head_end = text.find(">", start)
        if head_end < 0:
            return
        close_at = text.find(close_marker, head_end)
        if close_at < 0:
            return
        yield start, close_at + len(close_marker), text[start : close_at + len(close_marker)]
        cursor = close_at + len(close_marker)


def _has_dtd_or_entities(content: bytes) -> bool:
    """Check for DOCTYPE or entity declarations in XML content (linear, no regex)."""
    text = content.decode("utf-8", errors="replace")
    lower = text.lower()
    for needle in _DTD_MARKERS:
        pos = 0
        needle_len = len(needle)
        while True:
            found = lower.find(needle, pos)
            if found < 0:
                break
            after = found + needle_len
            if after < len(text) and text[after].isspace():
                return True
            pos = found + 1
    return False


def _check_no_dtd_or_entities(content: bytes, flags: list[str]) -> bool:
    """Refuse DOCTYPE/entity content; return False when refused, True otherwise."""
    if _has_dtd_or_entities(content):
        flags.append("xml_dtd_refused")
        return False
    return True


def _scan_xml_decl(text: str, i: int) -> int:
    """End index after a strict '<?xml...?>' declaration, or -1."""
    if not text.startswith("<?xml", i):
        return -1
    j = i + 5
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == "<":
            return -1
        if ch == ">":
            return j + 1 if text[j - 1] == "?" else -1
        j += 1
    return -1


def _scan_pi(text: str, i: int) -> int:
    """End index after a processing instruction '<?...?>', or -1."""
    if not (i + 1 < len(text) and text[i] == "<" and text[i + 1] == "?"):
        return -1
    j = i + 2
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == ">":
            return j + 1 if text[j - 1] == "?" else -1
        if ch == "<":
            if j + 1 < n and text[j + 1] == "?":
                return -1
            j += 1
            continue
        j += 1
    return -1


def _scan_comment(text: str, i: int) -> int:
    """End index after an XML/HTML comment '<!--...-->', or -1."""
    if not text.startswith("<!--", i):
        return -1
    j = i + 4
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == ">":
            return -1
        if ch == "<":
            if j + 1 < n and text[j + 1] == "!":
                return -1
            j += 1
            continue
        if ch == "-" and j + 2 < n and text[j + 1] == "-" and text[j + 2] == ">":
            return j + 3
        j += 1
    return -1


def _scan_tag(text: str, i: int) -> int:
    """End index after a simple tag '<...>' with no nested angle brackets, or -1."""
    if not (i < len(text) and text[i] == "<"):
        return -1
    j = i + 1
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == "<":
            return -1
        if ch == ">":
            return j + 1
        j += 1
    return -1


def _strip_construct(text: str, scan: Callable[[str, int], int]) -> str:
    """Replace every matched construct with a space in one linear left-to-right scan."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "<":
            end = scan(text, i)
            if end != -1:
                out.append(" ")
                i = end
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_tags(xml_content: bytes, deadline_hit: Callable[[], bool] | None = None) -> str:
    """Strip every declaration, instruction, comment and tag; collapse spaces."""
    text = xml_content.decode("utf-8", errors="replace")
    for scan in (_scan_xml_decl, _scan_pi, _scan_comment, _scan_tag):
        if deadline_hit is not None and deadline_hit():
            return ""
        text = _strip_construct(text, scan)
    if deadline_hit is not None and deadline_hit():
        return ""
    return " ".join(text.split())


def _docx_read(zf: _Zip, flags: _Strs, limits: _Lim, budget: _Bud, names: _Strs, stop: _Stop) -> str | None:
    """Extract text from DOCX document.xml with paragraph structure and tables."""
    xml = read_zip_member(zf, "word/document.xml", limits, budget, flags, stop)
    if xml is None:
        return ""
    if not _check_no_dtd_or_entities(xml, flags):
        return None
    if stop():
        return ""
    xml_str = xml.decode("utf-8", errors="replace")
    # The table sweep owns every paragraph inside a w:tbl: a cell's w:p is table
    # content, so the body sweep below must skip the spans the table sweep reads.
    table_spans = []
    for start, end, _span in _complete_spans(xml_str, "w:tbl", deadline_hit=stop):
        if stop():
            return ""
        table_spans.append((start, end))
    parts: list[str] = []
    table_cursor = 0
    for para_start, _para_end, para_xml in _complete_spans(xml_str, "w:p", deadline_hit=stop):
        if stop():
            return "\n".join(parts)
        # Spans and paragraphs both advance, so one cursor tests membership: O(P + T),
        # where a per-paragraph scan of every span was O(P x T).
        while table_cursor < len(table_spans) and table_spans[table_cursor][1] <= para_start:
            table_cursor += 1
        if table_cursor < len(table_spans) and table_spans[table_cursor][0] <= para_start:
            continue
        texts = _find_tag_texts(para_xml, "w:t")
        if not texts:
            continue
        para_text = " ".join(texts)
        style = _find_pstyle(para_xml) or ""
        parts.append(_HEADING_PREFIXES.get(style, "") + para_text)
    if stop():
        return "\n".join(parts)
    return "\n".join(_docx_tables(xml_str, stop, parts))


def _docx_tables(xml: str, stop: _Stop, parts: _Strs) -> _Strs:
    """Extract DOCX tables into ``parts``; return the partial list on a deadline."""
    for _tbl_start, _tbl_end, tbl_xml in _complete_spans(xml, "w:tbl", deadline_hit=stop):
        if stop():
            return parts
        table_rows: list[str] = []
        for _tr_start, _tr_end, tr_xml in _complete_spans(tbl_xml, "w:tr", deadline_hit=stop):
            if stop():
                return parts
            cell_texts: list[str] = []
            for _tc_start, _tc_end, tc_xml in _complete_spans(tr_xml, "w:tc", deadline_hit=stop):
                if stop():
                    return parts
                tc_texts = _find_tag_texts(tc_xml, "w:t")
                cell_texts.append(" ".join(tc_texts))
            if cell_texts:
                table_rows.append(" | ".join(cell_texts))
        if table_rows:
            parts.append("[Table] " + " || ".join(table_rows))
    return parts


def _notes_text(notes_xml: bytes, stop: _Stop) -> str:
    """Strip a notes slide to its text, dropping slide-number placeholder shapes."""
    text = notes_xml.decode("utf-8", errors="replace")
    kept: list[str] = []
    cursor = 0
    for start, end, span in _complete_spans(text, "p:sp", deadline_hit=stop):
        if _has_sld_num_ph(span.split("<p:txBody", 1)[0]):
            kept.append(text[cursor:start])
            cursor = end
    if stop():
        return ""
    kept.append(text[cursor:])
    return _strip_tags("".join(kept).encode("utf-8"), stop)


def _pptx_read(zf: _Zip, flags: _Strs, limits: _Lim, budget: _Bud, entries: _Strs, stop: _Stop) -> str | None:
    """Extract text from every slide, with slide boundaries and speaker notes."""
    text_parts: list[str] = []
    slide_num = 0
    for name in entries:
        if stop():
            return "\n".join(text_parts)
        if not (name.startswith("ppt/slides/slide") and name.endswith(".xml")):
            continue
        if not name.removeprefix("ppt/slides/slide").removesuffix(".xml").isdigit():
            continue
        parts = _pptx_slide(zf, name, flags, limits, budget, stop)
        if stop():
            return "\n".join(text_parts)
        if parts is None and "xml_dtd_refused" in flags:
            return None
        if not parts:
            continue
        slide_num += 1
        text_parts.append(f"[Slide {slide_num}]")
        text_parts.extend(parts)
    return "\n".join(text_parts)


def _pptx_slide(arc: _Zip, part: str, flags: _Strs, limits: _Lim, budget: _Bud, stop: _Stop) -> _Strs | None:
    """Return one slide's content parts; None on a skip, DTD refusal or deadline stop."""
    slide_xml = read_zip_member(arc, part, limits, budget, flags, stop)
    if slide_xml is None:
        return None
    if not _check_no_dtd_or_entities(slide_xml, flags):
        return None
    if stop():
        return None
    slide_text = slide_xml.decode("utf-8", errors="replace")
    slide_text_content = " ".join(_find_tag_texts(slide_text, "a:t"))
    if stop():
        return None
    notes_name = notes_member_name(
        part, lambda member: read_zip_member(arc, member, limits, budget, flags, stop), flags, stop
    )
    if stop():
        return None
    notes_xml = read_zip_member(arc, notes_name, limits, budget, flags, stop) if notes_name else None
    notes_text = ""
    if notes_xml:
        if not _check_no_dtd_or_entities(notes_xml, flags):
            return None
        if stop():
            return None
        notes_text = _notes_text(notes_xml, stop).strip()
        if stop():
            return None
    parts: list[str] = []
    if slide_text_content:
        parts.append(slide_text_content)
    if notes_text:
        parts.append("[Notes] " + notes_text)
    return parts


def _cell_values(
    body: str,
    cell_type: str,
    shared_strings: list[str],
    stop: _Stop,
) -> list[str]:
    """One cell's text; only t="s" resolves <v> against the shared table."""
    if stop():
        return []
    raw_values = _v_tag_texts(body)
    if stop():
        return []
    if cell_type != "s":
        inline = _t_tag_texts(body)
        if stop():
            return []
        return inline if inline else raw_values
    values: list[str] = []
    for raw in raw_values:
        if stop():
            return values
        try:
            index = int(raw)
        except ValueError:
            values.append(raw)
            continue
        values.append(shared_strings[index] if 0 <= index < len(shared_strings) else raw)
    return values


def _xlsx_read(archive: _Zip, flags: _Strs, limits: _Lim, budget: dict[str, int], names: _Strs, stop: _Stop):
    """Extract text from every worksheet, using shared strings for cached values."""
    text_parts: list[str] = []

    # Load shared strings
    shared_strings: list[str] = []
    sst_xml = read_zip_member(archive, "xl/sharedStrings.xml", limits, budget, flags, stop)
    if sst_xml is not None:
        if not _check_no_dtd_or_entities(sst_xml, flags):
            return None
        if stop():
            return ""
        sst_text = sst_xml.decode("utf-8", errors="replace")
        shared_strings = _t_tag_texts(sst_text)

    for name in names:
        if stop():
            return " ".join(text_parts)
        if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
            sheet_xml = read_zip_member(archive, name, limits, budget, flags, stop)
            if sheet_xml is None:
                continue
            if not _check_no_dtd_or_entities(sheet_xml, flags):
                return None
            if stop():
                return " ".join(text_parts)
            sheet_text = sheet_xml.decode("utf-8", errors="replace")
            cell_values: list[str] = []
            for _cell_start, _cell_end, cell_span in _complete_spans(
                sheet_text, "c", word_bounded=True, deadline_hit=stop
            ):
                if stop():
                    break
                head_end = cell_span.index(">")
                cell_type = _cell_type_attr(cell_span[:head_end]) or ""
                body = cell_span[head_end + 1 : len(cell_span) - len("</c>")]
                cell_values.extend(_cell_values(body, cell_type, shared_strings, stop))
                if stop():
                    break
            if cell_values:
                text_parts.append(" ".join(cell_values))
    return " ".join(text_parts)


def _epub_read(
    archive: zipfile.ZipFile,
    flags: list[str],
    limits: ExtractLimits,
    budget: _Bud,
    entries: _Strs,
    stop: _Stop,
):
    """Extract XHTML text from EPUB spine documents in spine order, excluding nav."""
    container_xml = read_zip_member(archive, "META-INF/container.xml", limits, budget, flags, stop)
    if container_xml is None:
        return ""
    if not _check_no_dtd_or_entities(container_xml, flags):
        return None
    if stop():
        return ""
    opf_match = _find_opf_rootfile_path(container_xml.decode("utf-8", errors="replace"))
    if not opf_match:
        return ""
    if stop():
        return ""
    opf_path = opf_match.group(1)
    opf_dir = opf_path.rsplit("/", 1)[0] if "/" in opf_path else ""
    opf_content = read_zip_member(archive, opf_path, limits, budget, flags, stop)
    if opf_content is None:
        return ""
    if not _check_no_dtd_or_entities(opf_content, flags):
        return None
    if stop():
        return ""
    opf_text = opf_content.decode("utf-8", errors="replace")

    # Parse spine order
    spine_items = _findall_itemref_idrefs(opf_text)
    if stop():
        return ""

    # Parse manifest to get href for each id, flagging nav documents to skip.
    manifest: dict[str, str] = {}
    nav_ids: set[str] = set()
    for manifest_match in _iter_manifest_item_tags(opf_text):
        if stop():
            return ""
        tag = manifest_match.group(0)
        id_match = _find_attr_match(tag, "id")
        href_match = _find_attr_match(tag, "href")
        if not id_match or not href_match:
            continue
        manifest[id_match.group(1)] = href_match.group(1)
        if 'properties="nav"' in tag or "properties='nav'" in tag:
            nav_ids.add(id_match.group(1))
    if stop():
        return ""
    spine = (spine_items, manifest, nav_ids, opf_dir)
    chapters = _epub_chapters(archive, spine, flags, limits, budget, stop)
    if chapters is None:
        return None
    return " ".join(chapters)


def _epub_chapters(
    arc: _Zip, spine: _Spine, flags: _Strs, limits: _Lim, budget: _Bud, stop: _Stop
) -> _Strs | None:
    """Return chapter texts in spine order; None on a DTD refusal."""
    spine_items, manifest, nav_ids, opf_dir = spine
    text_parts: list[str] = []
    for item_id in spine_items:
        if stop():
            return text_parts
        if item_id in nav_ids:
            # The navigation document is structure, not content: skip it.
            continue
        href = manifest.get(item_id, "")
        if not href.endswith((".xhtml", ".html", ".htm")):
            continue
        item_path = href
        if not item_path.startswith("/"):
            item_path = opf_dir + "/" + href if opf_dir else href
        item_content = read_zip_member(arc, item_path.lstrip("/"), limits, budget, flags, stop)
        if item_content is None:
            continue
        if not _check_no_dtd_or_entities(item_content, flags):
            return None
        if stop():
            return text_parts
        item_text = _strip_tags(item_content, stop)
        if stop():
            return text_parts
        text_parts.append(item_text)
    return text_parts


def extract_office(
    content: bytes,
    content_type: str,
    limits: ExtractLimits,
) -> dict:
    """Extract text from office containers (DOCX/PPTX/XLSX/EPUB).

    A hit regex bound raises ``RegexTimeout`` for the ``extract()`` boundary to
    report; every other input returns a result dict.
    """
    ctype = content_type.lower()
    flags: list[str] = []
    if ctype == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return frame_office_container(
            content, limits, flags, _docx_read, "docx", "wordprocessingml.document", _now
        )
    if ctype == "application/vnd.openxmlformats-officedocument.presentationml.presentation":
        return frame_office_container(
            content, limits, flags, _pptx_read, "pptx", "presentationml.presentation", _now
        )
    if ctype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        return frame_office_container(content, limits, flags, _xlsx_read, "xlsx", "spreadsheetml.sheet", _now)
    if ctype == "application/epub+zip":
        return frame_office_container(content, limits, flags, _epub_read, "epub", "epub+zip", _now)
    # .doc legacy binary and other unrecognized containers.
    return empty_result("unsupported_container", ["format_refused"])
