"""EPUB manifest/spine/rootfile scans use linear scanners (no bounded regex) (#2408)."""

from __future__ import annotations

import io
import zipfile

from crawlutron_extract import Quality, extract
from tests._office_container_harnesses import EPUB_TYPE, _make_epub

_TARGET_PATTERNS = {
    r'(?:<\w+:)?rootfile[^<>]{0,512}full-path="([^"]+)"',
    r'<itemref[^<>]+idref="([^"]+)"',
    r"<item\b[^<>]*/?>",
    r'id="([^"]+)"',
    r'href="([^"]+)"',
}


def _install_epub_door_guard(monkeypatch):
    """Record bounded-regex calls for the EPUB manifest/spine/rootfile patterns."""
    import crawlutron_extract.office as office

    calls: list[tuple[str, str]] = []
    real = office.match_bounded

    def guarded(compiled, *args, **kwargs):
        pattern = getattr(compiled, "pattern", None)
        op = kwargs.get("op", "search")
        if pattern in _TARGET_PATTERNS:
            calls.append((op, pattern))
        return real(compiled, *args, **kwargs)

    monkeypatch.setattr(office, "match_bounded", guarded)
    return calls


def test_epub_manifest_spine_rootfile_never_reaches_bounded_regex_door(monkeypatch):
    """EPUB parse stays linear when bounded door would refuse these static scans.

    Named mutant: reintroducing compile_bounded/match_bounded for rootfile,
    spine itemref, manifest item, id or href scans is caught.
    """
    calls = _install_epub_door_guard(monkeypatch)
    epub = _make_epub()
    result = extract(epub, EPUB_TYPE)
    assert result.quality == Quality.MEDIUM
    assert "Chapter 1 text" in result.text
    assert calls == [], f"bounded regex door used for epub manifest/spine scans: {calls}"


def test_epub_manifest_spine_rootfile_parity(monkeypatch):
    """Linear scanners preserve rootfile/itemref/manifest id+href semantics."""
    calls = _install_epub_door_guard(monkeypatch)
    # Namespaced rootfile, multiple spine items, quoted attrs, nav skipped.
    nav_xml = b'<?xml version="1.0"?><html><body><nav>NAV</nav></body></html>'
    c1 = b'<?xml version="1.0"?><html><body><p>First chapter</p></body></html>'
    c2 = b'<?xml version="1.0"?><html><body><p>Second chapter</p></body></html>'
    opf = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<opf:package xmlns:opf="http://www.idpf.org/2007/opf" version="2.0">'
        b"<manifest>"
        b'<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        b'<item id="c2" href="chapter2.xhtml" media-type="application/xhtml+xml"/>'
        b'<item id="c1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>'
        b"</manifest>"
        b"<spine>"
        b'<itemref idref="c1"/>'
        b'<itemref idref="nav"/>'
        b'<itemref idref="c2"/>'
        b"</spine>"
        b"</opf:package>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            b'<?xml version="1.0"?><container version="1.0" '
            b'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            b"<rootfiles>"
            b'<opf:rootfile full-path="OEBPS/content.opf" '
            b'media-type="application/oebps-package+xml"/>'
            b"</rootfiles></container>",
        )
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/chapter1.xhtml", c1)
        zf.writestr("OEBPS/chapter2.xhtml", c2)
        zf.writestr("OEBPS/nav.xhtml", nav_xml)
    result = extract(buf.getvalue(), EPUB_TYPE)
    assert result.quality == Quality.MEDIUM
    assert result.text.index("First chapter") < result.text.index("Second chapter")
    assert "NAV" not in result.text
    assert calls == [], f"bounded regex door used for epub manifest/spine scans: {calls}"


def test_epub_manifest_spine_rootfile_no_false_positives():
    """Malformed/missing attrs do not produce spurious matches."""
    # rootfile without full-path => no opf read
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            b'<?xml version="1.0"?><container version="1.0" '
            b'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            b'<rootfiles><rootfile media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
    result = extract(buf.getvalue(), EPUB_TYPE)
    assert result.quality == Quality.LOW
    assert result.text == ""

    # itemref without idref is ignored; item missing href/id is ignored.
    opf = (
        b'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        b"<manifest>"
        b'<item id="c1" media-type="application/xhtml+xml"/>'  # missing href
        b'<item href="chapter1.xhtml" media-type="application/xhtml+xml"/>'  # missing id
        b'<item id="c1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>'
        b"</manifest>"
        b"<spine><itemref/><itemref idref=\"c1\"/></spine>"
        b"</package>"
    )
    c1 = b'<?xml version="1.0"?><html><body><p>Only chapter</p></body></html>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            b'<?xml version="1.0"?><container version="1.0" '
            b'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            b'<rootfiles><rootfile full-path="content.opf" '
            b'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr("content.opf", opf)
        zf.writestr("chapter1.xhtml", c1)
    result = extract(buf.getvalue(), EPUB_TYPE)
    assert result.quality == Quality.MEDIUM
    assert result.text == "Only chapter"


def test_epub_manifest_spine_rootfile_large_input_no_timeout(monkeypatch):
    """Large manifest/spine stays linear (no bounded-regex timeout path).

    Named mutant: reintroducing regex scans on these static patterns would
    route this large input through the bounded-regex door.
    """
    calls = _install_epub_door_guard(monkeypatch)
    items = "".join(
        f'<item id="c{i}" href="chapter{i}.xhtml" media-type="application/xhtml+xml"/>'
        for i in range(2000)
    )
    refs = "".join(f'<itemref idref="c{i}"/>' for i in range(2000))
    opf = (
        '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
        f"<manifest>{items}</manifest><spine>{refs}</spine></package>"
    ).encode()
    chapter = b'<?xml version="1.0"?><html><body><p>ok</p></body></html>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            b'<?xml version="1.0"?><container version="1.0" '
            b'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            b'<rootfiles><rootfile full-path="content.opf" '
            b'media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr("content.opf", opf)
        for i in range(2000):
            zf.writestr(f"chapter{i}.xhtml", chapter)
    result = extract(buf.getvalue(), EPUB_TYPE)
    assert result.quality == Quality.MEDIUM
    assert "ok" in result.text
    assert calls == [], f"bounded regex door used for epub manifest/spine scans: {calls}"


def test_epub_itemref_unclosed_tag_recovers_idref():
    """Regression #2408 P1: truncated/unclosed itemref must still yield idref."""
    from crawlutron_extract.office import _findall_itemref_idrefs

    # Scenario A: no closing '>' (EOF/truncated)
    assert _findall_itemref_idrefs('<spine><itemref idref="ch1" linear="no"') == ["ch1"]


def test_epub_itemref_malformed_before_next_tag_recovers_idrefs():
    """Regression #2408 P1: '<' before '>' must not drop prior valid idref."""
    from crawlutron_extract.office import _findall_itemref_idrefs

    # Scenario B: malformed first tag, second valid
    assert _findall_itemref_idrefs('<itemref idref="ch1" <itemref idref="ch2">') == ["ch1", "ch2"]
