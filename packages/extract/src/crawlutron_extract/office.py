"""Office container extraction (DOCX, PPTX, XLSX, EPUB) via zip+XML.

Regex-based XML parsing; DTD/DOCTYPE refused; outputs bounded by limits.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable

from crawlutron_extract.limits import ExtractLimits, _apply_caps, _empty_result
from safe_url.safe_regex import (
    DEFAULT_MATCH_TIMEOUT_SECONDS,
    compile_bounded,
    match_bounded,
)

__all__ = ["extract_office"]

#: DOCTYPE must be refused: never expand external entities (XML bomb).
_DOCTYPE_RE = compile_bounded(r"(?i)<!DOCTYPE\s")

#: XML entity declarations must be refused.
_ENTITY_DECL_RE = compile_bounded(r"(?i)<!ENTITY\s")

#: WordprocessingML text elements.
_WT_TEXT_RE = compile_bounded(r"<w:t[^>]*>([^<]*)</w:t>")
_WT_PARA_RE = compile_bounded(r"(?s)<w:p[^>]*>.*?</w:p>")
_WT_PSTYLE_RE = compile_bounded(r'<w:pStyle w:val="([^"]+)"')
_WT_TBL_RE = compile_bounded(r"(?s)<w:tbl[^>]*>.*?</w:tbl>")
_WT_TR_RE = compile_bounded(r"(?s)<w:tr[^>]*>.*?</w:tr>")
_WT_TC_RE = compile_bounded(r"(?s)<w:tc[^>]*>.*?</w:tc>")

#: DrawingML text elements.
_DRAWING_TEXT_RE = compile_bounded(r"<a:t[^>]*>([^<]*)</a:t>")

#: SpreadsheetML inline strings and shared strings.
_SST_TEXT_RE = compile_bounded(r"<t[^>]*>([^<]*)</t>")
_SI_TEXT_RE = compile_bounded(r"(?s)<si[^>]*>(.*?)</si>")

#: SpreadsheetML cells: the t attribute decides what <v> means.
_CELL_RE = compile_bounded(r"(?s)<c\b([^>]*)>(.*?)</c>")
_CELL_TYPE_RE = compile_bounded(r'\bt="([^"]*)"')
_CELL_TEXT_RE = compile_bounded(r"<t[^>]*>([^<]*)</t>")

#: XHTML text extraction (for EPUB).
_XHTML_TEXT_RE = compile_bounded(r">([^<]*)<")

#: EPUB container OPF rootfile path.
_OPF_ROOTFILE_RE = compile_bounded(r'rootfile[^>]+full-path="([^"]+)"')
#: EPUB spine itemref idrefs.
_SPINE_ITEMREF_RE = compile_bounded(r'<itemref[^>]+idref="([^"]+)"')
#: EPUB manifest item tags.
_MANIFEST_ITEM_RE = compile_bounded(r"<item\b[^>]*/?>")
#: Manifest id and href attributes.
_ID_ATTR_RE = compile_bounded(r'id="([^"]+)"')
_HREF_ATTR_RE = compile_bounded(r'href="([^"]+)"')
#: XLSX cell <v> values.
_XLSX_V_RE = compile_bounded(r"<v>([^<]*)</v>")

#: XML declaration / PI / comment / tag stripping patterns.
_XML_DECL_RE = compile_bounded(r"<\?xml[^>]*\?>")
_PI_RE = compile_bounded(r"<\?[^>]*\?>")
_COMMENT_RE = compile_bounded(r"<!--[^>]*-->")
_TAG_RE = compile_bounded(r"<[^>]*>")


def _open_zip(content: bytes) -> zipfile.ZipFile | None:
    """Open a zip file from bytes, returning None if corrupt."""
    try:
        return zipfile.ZipFile(io.BytesIO(content))
    except (zipfile.BadZipFile, OSError):
        return None


#: Raised internally when a zip member breaches a per-member or cumulative cap;
#: _zip_frame converts it to a refused container result with a named flag.
class _ZipMemberRefused(Exception):
    """Internal signal: a zip member exceeded its size cap."""


def _read_zip_member(
    zf: zipfile.ZipFile, name: str, limits: ExtractLimits, budget: dict[str, int]
) -> bytes | None:
    """Read a zip member under per-member/cumulative inflated caps; refuse."""
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > limits.max_zip_member_bytes:
        raise _ZipMemberRefused("zip_member_exceeds_member_cap")
    with zf.open(info) as fh:
        inflated = fh.read(limits.max_zip_member_bytes + 1)
    budget["used"] += len(inflated)
    if budget["used"] > limits.max_zip_inflated_bytes:
        raise _ZipMemberRefused("zip_inflated_exceeds_cumulative_cap")
    return inflated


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
    """Strip XML declaration, processing instructions, comments, tags; collapse whitespace."""
    text = xml_content.decode("utf-8", errors="replace")
    text = _XML_DECL_RE.sub(" ", text, count=1, timeout=DEFAULT_MATCH_TIMEOUT_SECONDS)
    text = _PI_RE.sub(" ", text, count=1, timeout=DEFAULT_MATCH_TIMEOUT_SECONDS)
    text = _COMMENT_RE.sub(" ", text, count=1, timeout=DEFAULT_MATCH_TIMEOUT_SECONDS)
    text = _TAG_RE.sub(" ", text, count=1, timeout=DEFAULT_MATCH_TIMEOUT_SECONDS)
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
    ratio-bomb refusal, per-member cap, cumulative inflated-byte budget.
    """
    zf = _open_zip(content)
    if zf is None:
        return _empty_result("corrupt_container", ["corrupt_container"])

    names = zf.namelist()
    # Entry-count cap
    if len(names) > limits.max_zip_entries:
        return _empty_result("corrupt_container", ["zip_bomb_refused"])
    # Duplicate-entry detection: last entry wins (zipfile default behavior)
    seen: set[str] = set()
    for name in names:
        if name in seen:
            flags.append("zip_duplicate_entry")
        seen.add(name)
        # Path-traversal refusal
        if ".." in name.split("/"):
            return _empty_result("corrupt_container", ["zip_traversal_refused"])
    # Ratio-bomb guard: compressed size vs uncompressed size
    try:
        total_compressed = sum(zf.getinfo(name).compress_size for name in names)
        total_uncompressed = sum(zf.getinfo(name).file_size for name in names)
        if total_compressed > 0 and total_uncompressed / total_compressed > limits.max_zip_ratio:
            return _empty_result("corrupt_container", ["zip_bomb_refused"])
    except Exception:
        flags.append("zip_ratio_unknown")
    budget: dict[str, int] = {"used": 0}
    try:
        text = read_members(zf, flags, limits, budget)
    except _ZipMemberRefused as refusal:
        return _empty_result("corrupt_container", [str(refusal)])
    if text is None:
        return _empty_result("xml_dtd_refused", ["xml_dtd_refused"])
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
    table_spans = [
        (match.start(), match.end()) for match in match_bounded(_WT_TBL_RE, xml_str, op="finditer")
    ]
    parts: list[str] = []
    for para_match in match_bounded(_WT_PARA_RE, xml_str, op="finditer"):
        if any(start <= para_match.start() < end for start, end in table_spans):
            continue
        para_xml = para_match.group(0)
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
    for tbl_match in match_bounded(_WT_TBL_RE, xml_str, op="finditer"):
        tbl_xml = tbl_match.group(0)
        table_rows: list[str] = []
        for tr_match in match_bounded(_WT_TR_RE, tbl_xml, op="finditer"):
            tr_xml = tr_match.group(0)
            cell_texts: list[str] = []
            for tc_match in match_bounded(_WT_TC_RE, tr_xml, op="finditer"):
                tc_xml = tc_match.group(0)
                tc_texts = match_bounded(_WT_TEXT_RE, tc_xml, op="findall")
                cell_texts.append(" ".join(tc_texts))
            if cell_texts:
                table_rows.append(" | ".join(cell_texts))
        if table_rows:
            parts.append("[Table] " + " || ".join(table_rows))
    return "\n".join(parts)


def _pptx_read(zf: zipfile.ZipFile, flags: list[str], limits: ExtractLimits, budget: dict[str, int]):
    """Extract text from every slide, with slide boundaries and speaker notes."""
    text_parts: list[str] = []
    slide_num = 0
    for name in zf.namelist():
        if name.startswith("ppt/slides/slide") and name.endswith(".xml"):
            slide_xml = _read_zip_member(zf, name, limits, budget)
            if slide_xml is None:
                continue
            if not _check_no_dtd_or_entities(slide_xml, flags):
                return None
            slide_text = slide_xml.decode("utf-8", errors="replace")
            parts = match_bounded(_DRAWING_TEXT_RE, slide_text, op="findall")
            slide_text_content = " ".join(parts)
            if slide_text_content:
                slide_num += 1
                text_parts.append(f"[Slide {slide_num}]")
                text_parts.append(slide_text_content)
            # Speaker notes
            notes_name = name.replace("/slides/slide", "/slides/notesSlide").replace(".xml", "-notes.xml")
            notes_xml = _read_zip_member(zf, notes_name, limits, budget)
            if notes_xml:
                if not _check_no_dtd_or_entities(notes_xml, flags):
                    return None
                notes_text = _strip_tags(notes_xml)
                if notes_text.strip():
                    text_parts.append("[Notes] " + notes_text.strip())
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

    for name in zf.namelist():
        if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
            sheet_xml = _read_zip_member(zf, name, limits, budget)
            if sheet_xml is None:
                continue
            if not _check_no_dtd_or_entities(sheet_xml, flags):
                return None
            sheet_text = sheet_xml.decode("utf-8", errors="replace")
            cell_values: list[str] = []
            for attrs, body in match_bounded(_CELL_RE, sheet_text, op="findall"):
                match = match_bounded(_CELL_TYPE_RE, attrs)
                cell_type = match.group(1) if match else ""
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
    """Extract text from office containers (DOCX/PPTX/XLSX/EPUB). Never raises.

    Returns a dict with text, markdown, metadata, links, frames, forms,
    tables, truncated, found_main, quality_flags, _quality.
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
    return _empty_result("unsupported_container", ["format_refused"])


def _assemble_extraction(
    text: str,
    limits: ExtractLimits,
    flags: list[str],
    truncated: bool,
    container: str,
    fmt: str,
) -> dict:
    """Build the standard extraction result dict."""
    text, truncated = _apply_caps(text, limits, flags)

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
