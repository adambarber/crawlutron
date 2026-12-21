"""Extract-package rows of the public-surface owner ratchet, split at the 500-line ceiling."""

from __future__ import annotations

EXTRACT_OWNER_RATCHET = {
    # #1137: crawlutron-extract leaf package, stdlib-only, __all__-declared; #1940:
    # cap_attr is the one attr capper; #1671 depth_exceeded; #2423 RAISED (8,6): CappedText shared sink.
    "packages/extract/src/crawlutron_extract/limits.py": (8, 6),
    "packages/extract/src/crawlutron_extract/models.py": (2, 0),
    "packages/extract/src/crawlutron_extract/office.py": (1, 1),
    # #2385: bounded EOCD/Zip64 preflight (open_zip) and shared ZIP_INPUT_DAMAGE family.
    "packages/extract/src/crawlutron_extract/office_zip.py": (2, 1),
    # #2093: notes_member_name resolves a slide's notes part through its OPC relationship.
    "packages/extract/src/crawlutron_extract/office_notes.py": (1, 1),
    "packages/extract/src/crawlutron_extract/deadline.py": (4, 2),
    "packages/extract/src/crawlutron_extract/office_frame.py": (2, 2),
    # #2419: is_html_content_type is the one HTML content-type predicate shared by
    # extraction dispatch and metadata carrying.
    "packages/extract/src/crawlutron_extract/_extract.py": (3, 2),
    "packages/extract/src/crawlutron_extract/charset.py": (1, 1),
    # #2223: one `Selectors` carrier, both selection doors, the flag names and the
    # ``;`` conflict marker; the pair is one contract, so callers hand it over as a value.
    "packages/extract/src/crawlutron_extract/selection.py": (9, 2),
    # #2223: the per-format builders stayed private; ``html_extraction`` is the name the
    # selection door shares, so it is the only public surface here.
    "packages/extract/src/crawlutron_extract/formats.py": (7, 7),
    # #1697: css_select.py and xpath_select.py consume these tokenizer helpers
    # across a module boundary, so they are public doors named in __all__.
    "packages/extract/src/crawlutron_extract/_select_common.py": (11, 11),
    # #1671: the refusal fold split off html_pass at the 500-line ceiling; RefusedFrames
    # is the one public door, constructed once by the streaming pass.
    "packages/extract/src/crawlutron_extract/html_refused.py": (1, 1),
    # #2223: ``is_boilerplate`` is the one shared chrome predicate, so the delivered text
    # pass and a caller's selection cannot disagree about what is chrome.
    "packages/extract/src/crawlutron_extract/html_pass.py": (2, 2),
    "packages/extract/src/crawlutron_extract/html_meta.py": (1, 1),
    # #1948: the collector; the secret-control predicate now lives in html_dom
    # and is re-exported here, so it is not this module's surface.
    "packages/extract/src/crawlutron_extract/html_forms_frames.py": (1, 1),
    # #1137: html_diagnostics is the bounded diagnostics door.
    "packages/extract/src/crawlutron_extract/html_diagnostics.py": (1, 1),
    # #1137: shared attr-dict normaliser and URL resolver used by both discovery parsers.
    "packages/extract/src/crawlutron_extract/_html_common.py": (5, 5),
    # #1137: LinkRecord + extract_discovered_links, the bounded link door.
    "packages/extract/src/crawlutron_extract/links.py": (2, 1),
    # #1137: extract_js_endpoints, the bounded JS-endpoint door.
    "packages/extract/src/crawlutron_extract/js_endpoints.py": (1, 1),
    # #1137: extract_sitemap_locs, the bounded sitemap door.
    "packages/extract/src/crawlutron_extract/sitemap.py": (1, 1),
    # #1137: detect_pagination is the bounded next-page door.
    "packages/extract/src/crawlutron_extract/pagination.py": (1, 1),
    "packages/extract/src/crawlutron_extract/text_format.py": (2, 1),
    "packages/extract/src/crawlutron_extract/pdf_pass.py": (1, 1),
    # #920/#1670: the bounded inflate door (PdfInflatedRefused + inflate_bounded);
    # ZLIB_DAMAGE_ERRORS lends the codec's damage types so office never imports zlib.
    "packages/extract/src/crawlutron_extract/pdf_inflate.py": (3, 1),
}
