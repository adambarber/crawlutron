"""In-memory Office container builders shared by the extraction behavior tests."""

from __future__ import annotations

import io
import struct
import zipfile

from crawlutron_extract import Quality, extract

DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EPUB_TYPE = "application/epub+zip"


def _make_zip(
    content_types,
    rels,
    main_xml,
    extra=None,
    main_path="word/document.xml",
    compress_type=zipfile.ZIP_STORED,
):
    """Build a minimal zip container in memory."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compress_type) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr(main_path, main_xml)
        for name, content in extra or []:
            zf.writestr(name, content)
    return buf.getvalue()


def _content_types_xml(overrides):
    """Build [Content_Types].xml bytes with the given (part, content-type) overrides."""
    parts = [
        b'<?xml version="1.0" encoding="UTF-8"?>',
        b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        b'<Default Extension="xml" ContentType="application/xml"/>',
    ]
    for part, ctype in overrides:
        parts.append(b'<Override PartName="' + part + b'" ContentType="' + ctype + b'"/>')
    parts.append(b"</Types>")
    return b"".join(parts)


def _make_docx(body: bytes | None = None, extra=None, compress_type=zipfile.ZIP_STORED):
    """Build a minimal DOCX in memory; ``body`` replaces the default ``w:body`` content."""
    if body is None:
        body = (
            b"<w:p><w:r><w:t>Hello World</w:t></w:r></w:p>"
            b'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Heading One</w:t></w:r></w:p>'
            b"<w:p><w:r><w:t>Bullet item</w:t></w:r></w:p>"
            b"<w:tbl><w:tr><w:tc><w:t>Cell A1</w:t></w:tc><w:tc><w:t>Cell B1</w:t></w:tc></w:tr></w:tbl>"
        )
    return _make_zip(
        _content_types_xml(
            [
                (
                    b"/word/document.xml",
                    b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
                )
            ]
        ),
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
        b'officeDocument/2006/relationships/document" Target="word/'
        b'document.xml"/>'
        b"</Relationships>",
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b"<w:body>" + body + b"</w:body>"
        b"</w:document>",
        extra=extra,
        compress_type=compress_type,
    )


#: Central-directory offsets: the CRC-32 field, the flag bits and the method field.
_CENTRAL_CRC = 16
_CENTRAL_FLAGS = 8
_CENTRAL_METHOD = 10
_CENTRAL_HEADER_SIZE = 46


def _central_offset(zf: zipfile.ZipFile, name: str) -> int:
    """Byte offset of ``name``'s own central-directory record, matching the reader's last-wins rule."""
    offset = zf.start_dir
    found = None
    for info in zf.infolist():
        if info.filename == name:
            found = offset
        offset += _CENTRAL_HEADER_SIZE + len(info.filename.encode()) + len(info.extra) + len(info.comment)
    if found is None:
        raise KeyError(name)
    return found


def _corrupt_member(payload: bytes, name: str, how: str) -> bytes:
    """Damage one member's bytes: its ``deflate`` block, its data ``blank``, truncated
    ``truncate_half``, header wiped ``zero_header``, the ``crc``, or the ``encrypted`` flag.
    """
    raw, info, central = _member_view(payload, name)
    data = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    size = info.compress_size
    if how == "deflate":
        # Flip the block-header bits: the stream no longer describes the stored member.
        raw[data] ^= 0x06
    elif how == "blank":
        # Erase the whole stored stream: every decoder refuses its own missing header,
        # where a one-byte flip still decodes for lzma (its props survive).
        raw[data : data + size] = b"\x00" * size
    elif how == "truncate_half":
        raw[data + size // 2 : data + size] = b"\x00" * (size - size // 2)
    elif how == "zero_header":
        raw[data : data + 4] = b"\x00\x00\x00\x00"
    elif how == "crc":
        raw[central + _CENTRAL_CRC] ^= 0xFF
    elif how == "encrypted":
        flags = struct.unpack_from("<H", raw, central + _CENTRAL_FLAGS)[0]
        struct.pack_into("<H", raw, central + _CENTRAL_FLAGS, flags | 0x1)
    else:
        raise ValueError(f"unknown member damage: {how}")
    return bytes(raw)


def _corrupt_member_method(payload: bytes, name: str) -> bytes:
    """Rewrite one member's compression method to an unsupported number in both headers."""
    raw, info, central = _member_view(payload, name)
    struct.pack_into("<H", raw, info.header_offset + 8, 99)
    struct.pack_into("<H", raw, central + _CENTRAL_METHOD, 99)
    return bytes(raw)


def _member_view(payload: bytes, name: str) -> tuple[bytearray, zipfile.ZipInfo, int]:
    """Bytearray copy, ZipInfo, and central-directory offset for one member."""
    raw = bytearray(payload)
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        info = zf.getinfo(name)
        central = _central_offset(zf, name)
    return raw, info, central


def _corrupt_local_header_name_utf8(payload: bytes, name: str) -> bytes:
    """Set the local-header UTF-8 flag and invalid name bytes; the central directory stays valid."""
    raw, info, _central = _member_view(payload, name)
    at = info.header_offset
    flags = struct.unpack_from("<H", raw, at + 6)[0]
    struct.pack_into("<H", raw, at + 6, flags | 0x800)
    raw[at + 30] = 0xFF
    return bytes(raw)


def _assert_corrupt_payload(payload: bytes) -> None:
    """Assert one payload refuses as exactly corrupt_container with empty text."""
    result = extract(payload, DOCX_TYPE)
    assert result.quality == Quality.FAILED
    assert result.flags == ["corrupt_container"]
    assert result.text == ""


def _readable_zip_methods() -> tuple[int, ...]:
    """Every compression method this ``zipfile`` can decode, proven by decoding one.

    A writer refusal means this build cannot dispatch the method at all; a method that
    writes and then fails to READ is a shrunken matrix and reds instead of vanishing.
    """
    table = vars(zipfile).get("compressor_names")
    if not isinstance(table, dict) or not table:
        raise AssertionError("zipfile exposes no compressor_names table to derive codecs from")
    readable: list[int] = []
    for method in table:
        try:
            payload = _make_docx(compress_type=method)
        except NotImplementedError:
            continue
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as zf:
                zf.read("word/document.xml")
        except NotImplementedError as refused:
            raise AssertionError(
                f"method {method} writes but cannot be read: the codec matrix shrank"
            ) from refused
        readable.append(method)
    return tuple(readable)


def _make_pptx():
    """Build a minimal PPTX in memory."""
    slide1_xml = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<p:sld xmlns:p="http://schemas.openxmlformats.org/'
        b'presentationml/2006/main" xmlns:a="http://schemas.'
        b'openxmlformats.org/drawingml/2006/main">'
        b"<p:cSld><p:sp><p:txBody><a:t>Slide Title</a:t></p:txBody></p:sp></p:cSld>"
        b"</p:sld>"
    )
    rels = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<Relationships xmlns="http://schemas.openxmlformats.org/'
        b'package/2006/relationships">'
        b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
        b'officeDocument/2006/relationships/slide" Target="slides/'
        b'slide1.xml"/>'
        b"</Relationships>"
    )
    return _make_zip(
        _content_types_xml(
            [
                (
                    b"/ppt/slides/slide1.xml",
                    b"application/vnd.openxmlformats-officedocument.presentationml.slide+xml",
                )
            ]
        ),
        rels,
        slide1_xml,
        main_path="ppt/slides/slide1.xml",
    )


def _make_xlsx(sst_xml: bytes | None = None, sheet_xml: bytes | None = None) -> bytes:
    """Build a minimal XLSX in memory, with optional shared strings/sheet."""
    workbook_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<workbook xmlns="http://schemas.openxmlformats.org/'
        b'spreadsheetml/2006/main">'
        b"<sheets><sheet name='Sheet1' sheetId='1' state='visible'/"
        b"/></sheets>"
        b"</workbook>"
    )
    if sheet_xml is None:
        sheet_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<worksheet xmlns="http://schemas.openxmlformats.org/'
            b'spreadsheetml/2006/main">'
            b"<sheetData>"
            b'<row r="1"><c r="A1"><t>Cell A1</t></c><c r="B1"><t>Cell B1</t>'
            b"</c></row>"
            b'<row r="2"><c r="A2"><t>Cell A2</t></c><c r="B2"><t>Cell B2</t>'
            b"</c></row>"
            b"</sheetData>"
            b"</worksheet>"
        )
    rels = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<Relationships xmlns="http://schemas.openxmlformats.org/'
        b'package/2006/relationships">'
        b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
        b'officeDocument/2006/relationships/worksheet" Target="works/'
        b'heets/sheet1.xml"/>'
        b"</Relationships>"
    )
    overrides = [
        (
            b"/xl/workbook.xml",
            b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        ),
        (
            b"/xl/worksheets/sheet1.xml",
            b"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml",
        ),
    ]
    extra = [("xl/worksheets/sheet1.xml", sheet_xml)]
    if sst_xml is not None:
        overrides.append(
            (
                b"/xl/sharedStrings.xml",
                b"application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml",
            )
        )
        extra.append(("xl/sharedStrings.xml", sst_xml))
    return _make_zip(
        _content_types_xml(overrides),
        rels,
        workbook_xml,
        extra=extra,
        main_path="xl/workbook.xml",
    )


def _make_epub():
    """Build a minimal EPUB in memory."""
    container_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        b'<rootfiles><rootfile full-path="OEBPS/content.opf" '
        b'media-type="application/oebps-package+xml"/></rootfiles>'
        b"</container>"
    )
    opf_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        b"<manifest>"
        b'<item id="chap1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>'
        b"</manifest>"
        b"<spine><itemref idref=" + b'"chap1"' + b"/></spine>"
        b"</package>"
    )
    chapter1_xhtml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<html xmlns="http://www.w3.org/1999/xhtml">'
        b"<body><p>Chapter 1 text</p></body>"
        b"</html>"
    )
    mimetype = b"application/epub+zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", mimetype)
        zf.writestr("META-INF/container.xml", container_xml)
        zf.writestr("OEBPS/content.opf", opf_xml)
        zf.writestr("OEBPS/chapter1.xhtml", chapter1_xhtml)
    return buf.getvalue()


def _bomb_zip(compress_type=zipfile.ZIP_STORED):
    """Build a zip whose single 1 MB entry is highly compressible."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", b"A" * 1_000_000, compress_type=compress_type)
    return buf.getvalue()


def _notes_xml(body: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree>'
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/><p:cNvSpPr>'
        '<a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="body" idx="1"/>'
        "</p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r>"
        f"<a:t>{body}</a:t></a:r></a:p></p:txBody></p:sp>"
        '<p:sp><p:nvSpPr><p:cNvPr id="4" name="Slide Number Placeholder 3"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="sldNum" sz="quarter" idx="10"/></p:nvPr></p:nvSpPr><p:spPr/>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:fld id="{GUID}" type="slidenum">'
        "<a:t>1</a:t></a:fld></a:p></p:txBody></p:sp>"
        "</p:spTree></p:cSld></p:notes>"
    ).encode()


def _pptx_one_slide_with_notes(notes_xml: bytes) -> bytes:
    slide = b"<p:sld><p:cSld><p:sp><a:t>Body</a:t></p:sp></p:cSld></p:sld>"
    return _make_zip(
        _content_types_xml([(b"/ppt/slides/slide1.xml", b"slide+xml")]),
        b"",
        slide,
        extra=[("ppt/notesSlides/notesSlide1.xml", notes_xml)],
        main_path="ppt/slides/slide1.xml",
    )
