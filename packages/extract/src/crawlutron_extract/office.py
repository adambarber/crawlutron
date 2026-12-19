"""Office container extraction (DOCX, PPTX, XLSX, EPUB) via zip+XML.

Regex-based XML parsing; DTD/DOCTYPE refused; outputs bounded by limits.
"""

from __future__ import annotations

import zipfile
from collections.abc import Callable, Iterator

from crawlutron_extract.limits import ExtractLimits, apply_caps, empty_result
from crawlutron_extract.office_notes import notes_member_name
from crawlutron_extract.office_zip import ZIP_INPUT_DAMAGE, open_zip
from crawlutron_extract.pdf_inflate import ZLIB_DAMAGE_ERRORS
from safe_url.safe_regex import (
    DEFAULT_MATCH_TIMEOUT_SECONDS,
    compile_bounded,
    match_bounded,
)

__all__ = ["extract_office"]

_ZIPFILE_TYPE = zipfile.ZipFile


#: DOCTYPE must be refused: never expand external entities (XML bomb).
_DOCTYPE_RE = compile_bounded(r"(?i)<!DOCTYPE\s")

#: XML entity declarations must be refused.
_ENTITY_DECL_RE = compile_bounded(r"(?i)<!ENTITY\s")

#: WordprocessingML text elements.
_WT_TEXT_RE = compile_bounded(r"<w:t[^<>]*>([^<]*)</w:t>")
_WT_PSTYLE_RE = compile_bounded(r'<w:pStyle w:val="([^"]+)"')

#: DrawingML text elements.
_DRAWING_TEXT_RE = compile_bounded(r"<a:t[^<>]*>([^<]*)</a:t>")
#: Speaker-notes slide-number placeholder shape, whose field text is not notes.
_SLD_NUM_PH_RE = compile_bounded(r'<p:ph\b[^<>"]*type="sldNum"')

#: SpreadsheetML inline strings and shared strings.
_SST_TEXT_RE = compile_bounded(r"<t[^<>]*>([^<]*)</t>")

#: SpreadsheetML cells: the t attribute decides what <v> means.
_CELL_TYPE_RE = compile_bounded(r'\bt="([^"]*)"')
_CELL_TEXT_RE = compile_bounded(r"<t[^<>]*>([^<]*)</t>")

#: EPUB container OPF rootfile path: an optional namespace prefix, then a bounded span.
_OPF_ROOTFILE_RE = compile_bounded(r'(?:<\w+:)?rootfile[^<>]{0,512}full-path="([^"]+)"')
#: EPUB spine itemref idrefs.
_SPINE_ITEMREF_RE = compile_bounded(r'<itemref[^<>]+idref="([^"]+)"')
#: EPUB manifest item tags.
_MANIFEST_ITEM_RE = compile_bounded(r"<item\b[^<>]*/?>")
#: Manifest id and href attributes.
_ID_ATTR_RE = compile_bounded(r'id="([^"]+)"')
_HREF_ATTR_RE = compile_bounded(r'href="([^"]+)"')
#: XLSX cell <v> values.
_XLSX_V_RE = compile_bounded(r"<v>([^<]*)</v>")

#: XML declaration / PI / comment / tag stripping patterns. A body may hold a ``<``
#: but not one opening nested markup -- which is also what keeps the floods linear.
_XML_DECL_RE = compile_bounded(r"<\?xml[^<>]*\?>")
_PI_RE = compile_bounded(r"<\?(?:[^<>]|<(?![?]))*\?>")
_COMMENT_RE = compile_bounded(r"<!--(?:[^<>]|<(?!!))*-->")
_TAG_RE = compile_bounded(r"<[^<>]*>")


#: Raised internally when a zip member is refused: over a cap, or undecodable
#: (damaged stream, CRC mismatch, encrypted entry). _zip_frame converts it to a flag.
class _ZipMemberRefused(Exception):
    """Internal signal: a zip member breached a cap or could not be inflated."""


def _member_damage() -> dict[int, tuple[type[Exception], ...]]:
    """Each codec's own damage, keyed by the method zipfile picks per MEMBER.

    bzip2 raises ``OSError`` and lzma ``LZMAError`` (measured over blanked, truncated
    and header-wiped members); lzma is optional, so its row exists only when importable.
    """
    damage: dict[int, tuple[type[Exception], ...]] = {
        zipfile.ZIP_STORED: (),
        zipfile.ZIP_DEFLATED: ZLIB_DAMAGE_ERRORS,
        zipfile.ZIP_BZIP2: (OSError,),
    }
    try:
        from lzma import LZMAError
    except ImportError:  # a build without liblzma cannot dispatch ZIP_LZMA at all
        return damage
    damage[zipfile.ZIP_LZMA] = (LZMAError,)
    return damage


#: bzip2 raises OSError, lzma LZMAError -- one codec's tuple is the #1670 hole.
_ZIP_MEMBER_DAMAGE = _member_damage()

#: General-purpose flag bits that make zipfile refuse an entry: encrypted, strong encryption.
_ZIP_ENCRYPTED_FLAGS = 0x1 | 0x40


def _zip_names(zf: zipfile.ZipFile) -> list[str]:
    """Return member names, mapping any post-construction input damage to one refusal."""
    try:
        return zf.namelist()
    except ZIP_INPUT_DAMAGE as corrupt:
        raise _ZipMemberRefused("corrupt_container") from corrupt


def _zip_info(zf: zipfile.ZipFile, name: str) -> zipfile.ZipInfo:
    """Return one member record, mapping post-construction input damage to one refusal."""
    try:
        return zf.getinfo(name)
    except ZIP_INPUT_DAMAGE as corrupt:
        raise _ZipMemberRefused("corrupt_container") from corrupt


def _read_zip_member(
    zf: zipfile.ZipFile, name: str, limits: ExtractLimits, budget: dict[str, int]
) -> bytes | None:
    """Read a zip member under per-member/cumulative inflated caps; refuse.

    The fence is the shared input-damage family plus the member's codec row; a
    programmer fault with no row surfaces instead of being relabelled.
    """
    try:
        info = _zip_info(zf, name)
    except KeyError:
        return None
    if info.file_size > limits.max_zip_member_bytes:
        raise _ZipMemberRefused("zip_member_exceeds_member_cap")
    if info.flag_bits & _ZIP_ENCRYPTED_FLAGS:
        raise _ZipMemberRefused("corrupt_container")
    damage = ZIP_INPUT_DAMAGE + _ZIP_MEMBER_DAMAGE.get(info.compress_type, ())
    try:
        with zf.open(info) as fh:
            inflated = fh.read(limits.max_zip_member_bytes + 1)
    except damage as corrupt:
        raise _ZipMemberRefused("corrupt_container") from corrupt
    budget["used"] += len(inflated)
    if budget["used"] > limits.max_zip_inflated_bytes:
        raise _ZipMemberRefused("zip_inflated_exceeds_cumulative_cap")
    return inflated


def _complete_spans(text: str, tag: str, *, word_bounded: bool = False) -> Iterator[tuple[int, int, str]]:
    """Yield ``(start, end, span)`` for each complete ``<tag ...>...</tag>``.

    The cursor advances past each span, so no candidate rescans the tail: linear.
    """
    open_marker = f"<{tag}"
    close_marker = f"</{tag}>"
    cursor = 0
    while True:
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
    """Check for DOCTYPE or entity declarations in XML content."""
    text = content.decode("utf-8", errors="replace")
    return bool(_DOCTYPE_RE.search(text) or _ENTITY_DECL_RE.search(text))


def _check_no_dtd_or_entities(content: bytes, flags: list[str]) -> bool:
    """Refuse DOCTYPE/entity content; return False when refused, True otherwise."""
    if _has_dtd_or_entities(content):
        flags.append("xml_dtd_refused")
        return False
    return True


def _strip_tags(xml_content: bytes) -> str:
    """Strip every declaration, instruction, comment and tag; collapse spaces."""
    text = xml_content.decode("utf-8", errors="replace")
    text = _XML_DECL_RE.sub(" ", text, timeout=DEFAULT_MATCH_TIMEOUT_SECONDS)
    text = _PI_RE.sub(" ", text, timeout=DEFAULT_MATCH_TIMEOUT_SECONDS)
    text = _COMMENT_RE.sub(" ", text, timeout=DEFAULT_MATCH_TIMEOUT_SECONDS)
    text = _TAG_RE.sub(" ", text, timeout=DEFAULT_MATCH_TIMEOUT_SECONDS)
    return " ".join(text.split())


def _zip_frame(
    content: bytes,
    limits: ExtractLimits,
    flags: list[str],
    read_members: Callable[[zipfile.ZipFile, list[str], ExtractLimits, dict[str, int]], str | None],
    container: str,
    fmt: str,
) -> dict:
    """Open zip; ``read_members(zf, flags, limits, budget)`` returns extracted text or None on DTD refusal.

    Security: entry-count cap, no ``../`` traversal, duplicate-entry last-wins,
    ratio-bomb refusal, per-member cap, cumulative budget, undecodable member.
    """
    resolved = open_zip(content, limits.max_zip_entries).resolved()
    if isinstance(resolved, _ZIPFILE_TYPE):
        zf = resolved
    else:
        return empty_result("corrupt_container", [str(resolved)])

    try:
        names = _zip_names(zf)
        # Duplicate-entry detection: last entry wins (zipfile default behavior)
        seen: set[str] = set()
        for name in names:
            if name in seen:
                flags.append("zip_duplicate_entry")
            seen.add(name)
            # Path-traversal refusal
            if ".." in name.split("/"):
                return empty_result("corrupt_container", ["zip_traversal_refused"])
        # Ratio-bomb guard: compressed size vs uncompressed size
        total_compressed = sum(_zip_info(zf, name).compress_size for name in names)
        total_uncompressed = sum(_zip_info(zf, name).file_size for name in names)
        if total_compressed > 0 and total_uncompressed / total_compressed > limits.max_zip_ratio:
            return empty_result("corrupt_container", ["zip_bomb_refused"])
        budget: dict[str, int] = {"used": 0}
        text = read_members(zf, flags, limits, budget)
    except _ZipMemberRefused as refusal:
        return empty_result("corrupt_container", [str(refusal)])
    if text is None:
        return empty_result("xml_dtd_refused", ["xml_dtd_refused"])
    return _assemble_extraction(text, limits, flags, False, container, fmt)


def _docx_read(zf: zipfile.ZipFile, flags: list[str], limits: ExtractLimits, budget: dict[str, int]):
    """Extract text from DOCX document.xml with paragraph structure and tables."""
    xml = _read_zip_member(zf, "word/document.xml", limits, budget)
    if xml is None:
        return ""
    if not _check_no_dtd_or_entities(xml, flags):
        return None
    xml_str = xml.decode("utf-8", errors="replace")
    # The table sweep owns every paragraph inside a w:tbl: a cell's w:p is table
    # content, so the body sweep below must skip the spans the table sweep reads.
    table_spans = [(start, end) for start, end, _span in _complete_spans(xml_str, "w:tbl")]
    parts: list[str] = []
    table_cursor = 0
    for para_start, _para_end, para_xml in _complete_spans(xml_str, "w:p"):
        # Spans and paragraphs both advance, so one cursor tests membership: O(P + T),
        # where a per-paragraph scan of every span was O(P x T).
        while table_cursor < len(table_spans) and table_spans[table_cursor][1] <= para_start:
            table_cursor += 1
        if table_cursor < len(table_spans) and table_spans[table_cursor][0] <= para_start:
            continue
        texts = match_bounded(_WT_TEXT_RE, para_xml, op="findall")
        if not texts:
            continue
        para_text = " ".join(texts)
        pstyle_match = match_bounded(_WT_PSTYLE_RE, para_xml)
        if pstyle_match:
            style = pstyle_match.group(1)
            if style == "Heading1":
                parts.append("# " + para_text)
            elif style == "Heading2":
                parts.append("## " + para_text)
            elif style == "Heading3":
                parts.append("### " + para_text)
            else:
                parts.append(para_text)
        else:
            parts.append(para_text)
    # Extract tables
    for _tbl_start, _tbl_end, tbl_xml in _complete_spans(xml_str, "w:tbl"):
        table_rows: list[str] = []
        for _tr_start, _tr_end, tr_xml in _complete_spans(tbl_xml, "w:tr"):
            cell_texts: list[str] = []
            for _tc_start, _tc_end, tc_xml in _complete_spans(tr_xml, "w:tc"):
                tc_texts = match_bounded(_WT_TEXT_RE, tc_xml, op="findall")
                cell_texts.append(" ".join(tc_texts))
            if cell_texts:
                table_rows.append(" | ".join(cell_texts))
        if table_rows:
            parts.append("[Table] " + " || ".join(table_rows))
    return "\n".join(parts)


def _notes_text(notes_xml: bytes) -> str:
    """Strip a notes slide to its text, dropping slide-number placeholder shapes."""
    text = notes_xml.decode("utf-8", errors="replace")
    kept: list[str] = []
    cursor = 0
    for start, end, span in _complete_spans(text, "p:sp"):
        if match_bounded(_SLD_NUM_PH_RE, span.split("<p:txBody", 1)[0]):
            kept.append(text[cursor:start])
            cursor = end
    kept.append(text[cursor:])
    return _strip_tags("".join(kept).encode("utf-8"))


def _pptx_read(zf: zipfile.ZipFile, flags: list[str], limits: ExtractLimits, budget: dict[str, int]):
    """Extract text from every slide, with slide boundaries and speaker notes."""
    text_parts: list[str] = []
    slide_num = 0
    for name in _zip_names(zf):
        if not (name.startswith("ppt/slides/slide") and name.endswith(".xml")):
            continue
        stem = name.removeprefix("ppt/slides/slide").removesuffix(".xml")
        if not stem.isdigit():
            continue
        slide_xml = _read_zip_member(zf, name, limits, budget)
        if slide_xml is None:
            continue
        if not _check_no_dtd_or_entities(slide_xml, flags):
            return None
        slide_text = slide_xml.decode("utf-8", errors="replace")
        slide_text_content = " ".join(match_bounded(_DRAWING_TEXT_RE, slide_text, op="findall"))
        notes_name = notes_member_name(name, lambda part: _read_zip_member(zf, part, limits, budget))
        notes_xml = _read_zip_member(zf, notes_name, limits, budget) if notes_name else None
        notes_text = ""
        if notes_xml:
            if not _check_no_dtd_or_entities(notes_xml, flags):
                return None
            notes_text = _notes_text(notes_xml).strip()
        if not slide_text_content and not notes_text:
            continue
        slide_num += 1
        text_parts.append(f"[Slide {slide_num}]")
        if slide_text_content:
            text_parts.append(slide_text_content)
        if notes_text:
            text_parts.append("[Notes] " + notes_text)
    return "\n".join(text_parts)


def _cell_values(body: str, cell_type: str, shared_strings: list[str]) -> list[str]:
    """One cell's text; only t="s" resolves <v> against the shared table."""
    raw_values = match_bounded(_XLSX_V_RE, body, op="findall")
    if cell_type != "s":
        inline = match_bounded(_CELL_TEXT_RE, body, op="findall")
        return inline if inline else raw_values
    values: list[str] = []
    for raw in raw_values:
        try:
            index = int(raw)
        except ValueError:
            values.append(raw)
            continue
        values.append(shared_strings[index] if 0 <= index < len(shared_strings) else raw)
    return values


def _xlsx_read(zf: zipfile.ZipFile, flags: list[str], limits: ExtractLimits, budget: dict[str, int]):
    """Extract text from every worksheet, using shared strings for cached values."""
    text_parts: list[str] = []

    # Load shared strings
    shared_strings: list[str] = []
    sst_xml = _read_zip_member(zf, "xl/sharedStrings.xml", limits, budget)
    if sst_xml is not None:
        if not _check_no_dtd_or_entities(sst_xml, flags):
            return None
        sst_text = sst_xml.decode("utf-8", errors="replace")
        shared_strings = match_bounded(_SST_TEXT_RE, sst_text, op="findall")

    for name in _zip_names(zf):
        if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
            sheet_xml = _read_zip_member(zf, name, limits, budget)
            if sheet_xml is None:
                continue
            if not _check_no_dtd_or_entities(sheet_xml, flags):
                return None
            sheet_text = sheet_xml.decode("utf-8", errors="replace")
            cell_values: list[str] = []
            for _cell_start, _cell_end, cell_span in _complete_spans(sheet_text, "c", word_bounded=True):
                head_end = cell_span.index(">")
                match = match_bounded(_CELL_TYPE_RE, cell_span[:head_end])
                cell_type = match.group(1) if match else ""
                body = cell_span[head_end + 1 : len(cell_span) - len("</c>")]
                cell_values.extend(_cell_values(body, cell_type, shared_strings))
            if cell_values:
                text_parts.append(" ".join(cell_values))
    return " ".join(text_parts)


def _epub_read(zf: zipfile.ZipFile, flags: list[str], limits: ExtractLimits, budget: dict[str, int]):
    """Extract XHTML text from EPUB spine documents in spine order, excluding nav."""
    container_xml = _read_zip_member(zf, "META-INF/container.xml", limits, budget)
    if container_xml is None:
        return ""
    if not _check_no_dtd_or_entities(container_xml, flags):
        return None
    opf_match = match_bounded(_OPF_ROOTFILE_RE, container_xml.decode("utf-8", errors="replace"))
    if not opf_match:
        return ""
    opf_path = opf_match.group(1)
    opf_dir = opf_path.rsplit("/", 1)[0] if "/" in opf_path else ""
    opf_content = _read_zip_member(zf, opf_path, limits, budget)
    if opf_content is None:
        return ""
    if not _check_no_dtd_or_entities(opf_content, flags):
        return None
    opf_text = opf_content.decode("utf-8", errors="replace")

    # Parse spine order
    spine_items = match_bounded(_SPINE_ITEMREF_RE, opf_text, op="findall")

    # Parse manifest to get href for each id, flagging nav documents to skip.
    manifest: dict[str, str] = {}
    nav_ids: set[str] = set()
    for m in match_bounded(_MANIFEST_ITEM_RE, opf_text, op="finditer"):
        tag = m.group(0)
        id_match = match_bounded(_ID_ATTR_RE, tag)
        href_match = match_bounded(_HREF_ATTR_RE, tag)
        if not id_match or not href_match:
            continue
        manifest[id_match.group(1)] = href_match.group(1)
        if 'properties="nav"' in tag or "properties='nav'" in tag:
            nav_ids.add(id_match.group(1))

    text_parts: list[str] = []
    for item_id in spine_items:
        if item_id in nav_ids:
            # The navigation document is structure, not content: skip it.
            continue
        href = manifest.get(item_id, "")
        if not href.endswith((".xhtml", ".html", ".htm")):
            continue
        item_path = href
        if not item_path.startswith("/"):
            item_path = opf_dir + "/" + href if opf_dir else href
        item_content = _read_zip_member(zf, item_path.lstrip("/"), limits, budget)
        if item_content is None:
            continue
        if not _check_no_dtd_or_entities(item_content, flags):
            return None
        item_text = _strip_tags(item_content)
        text_parts.append(item_text)
    return " ".join(text_parts)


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
        return _zip_frame(content, limits, flags, _docx_read, "docx", "wordprocessingml.document")
    if ctype == "application/vnd.openxmlformats-officedocument.presentationml.presentation":
        return _zip_frame(content, limits, flags, _pptx_read, "pptx", "presentationml.presentation")
    if ctype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        return _zip_frame(content, limits, flags, _xlsx_read, "xlsx", "spreadsheetml.sheet")
    if ctype == "application/epub+zip":
        return _zip_frame(content, limits, flags, _epub_read, "epub", "epub+zip")
    # .doc legacy binary and other unrecognized containers.
    return empty_result("unsupported_container", ["format_refused"])


def _assemble_extraction(
    text: str,
    limits: ExtractLimits,
    flags: list[str],
    truncated: bool,
    container: str,
    fmt: str,
) -> dict:
    """Build the standard extraction result dict."""
    text, truncated = apply_caps(text, limits, flags)

    metadata = {"container": container, "format": fmt}
    quality = "medium" if text.strip() else "low"

    return {
        "text": text,
        "markdown": text,
        "metadata": metadata,
        "links": [],
        "frames": [],
        "forms": [],
        "tables": [],
        "truncated": truncated,
        "found_main": False,
        "quality_flags": flags,
        "_quality": quality,
    }
