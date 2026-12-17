"""Shared sitemap linear scanners match the retired regex semantics exactly."""

from __future__ import annotations

import random

import pytest
import regex

from safe_url.sitemap_tags import (
    collapse_whitespace,
    contains_dtd_or_entity_declaration,
    iter_lastmod_bodies,
    iter_loc_bodies,
    iter_loc_bodies_with_attributes,
    iter_sitemap_close_starts,
    iter_sitemap_open_starts,
)

_LOC = regex.compile(r"(?i)<loc>\s*([^<\s]+)\s*</loc>")
_LASTMOD = regex.compile(r"(?i)<lastmod>([^<]+)</lastmod>")
_XLOC = regex.compile(r"(?is)<loc\b[^<>]*>([^<]*)</loc>")
_OPEN = regex.compile(r"(?i)<sitemap\b[^<>]*>")
_CLOSE = regex.compile(r"(?i)</sitemap\s*>")
_WS = regex.compile(r"\s+")
_DOCTYPE = regex.compile(r"(?i)<!DOCTYPE\s")
_ENTITY = regex.compile(r"(?i)<!ENTITY\s")

CRAFTED = [
    "",
    "<",
    ">",
    "<loc>",
    "<loc></loc>",
    "<loc>   </loc>",
    "<LOC>\n\t http://x.test/a \r\n</LOC>",
    '<loc id="1">http://x.test/a</loc>',
    '<loc data="a>b">http://x.test/q</loc>',
    "<loc>http://x.test/a>b</loc>",
    "<loc><loc>http://x.test/nested</loc></loc>",
    "<loc a='1'>http://x.test/a</loc>",
    "<loc\n>http://x.test/a</loc>",
    "<image:loc>http://x.test/img</image:loc>",
    "<loc:foo>http://x.test/ns</loc>",
    "<urlset><url><loc><![CDATA[http://x.test/c]]></loc></url></urlset>",
    "<urlset><![CDATA[<loc>http://x.test/inside</loc>]]></urlset>",
    "<urlset><!-- <loc>http://x.test/comment</loc> --></urlset>",
    "<loc>http://x.test/p?b=1&amp;c=2</loc>",
    "<loc>\x1chttp://x.test/c0</loc>",
    "<loc>http://x.test/c0\x1c</loc>",
    "<loc>http://x.test/a\x1fb</loc>",
    "<loc>http://x.test/a\u3000b</loc>",
    "<loc>\u00a0http://x.test/nbsp\u00a0</loc>",
    "<loc>http://x.test/a\u2028b</loc>",
    "<url><loc>http://x.test/a</loc><lastmod>2024-06-01</lastmod></url>",
    "<url><loc>http://x.test/a</loc></url>",
    "<url><loc>http://x.test/a</loc><la\u017ftmod>2024-06-01</la\u017ftmod></url>",
    "<lastmod>line1\nline2</lastmod>",
    "<lastmod>   </lastmod>",
    "<lastmod></lastmod>",
    "<lastmod>2024</lastmod><lastmod>2025</lastmod>",
    "<LASTMOD> 2024-06-01 </LASTMOD>",
    "<sitemap><loc>http://x.test/s</loc></sitemap>",
    "<\u017fitemap><loc>http://x.test/s</loc></\u017fitemap>",
    "<s\u0130temap><loc>http://x.test/s</loc></s\u0130temap>",
    "<SITEMAP index='1'><loc>http://x.test/s</loc></SITEMAP >",
    "<sitemapx><loc>http://x.test/s</loc></sitemapx>",
    "<sitemap-foo><loc>http://x.test/s</loc></sitemap-foo>",
    "<sitemap\u0301><loc>http://x.test/s</loc></sitemap>",
    '<sitemap\n index="1"><loc>http://x.test/s</loc></sitemap \n >',
    "<sitemap><loc>http://x.test/s</loc>",
    "<sitemap",
    "<sitemap " + "a" * 200 + "<>",
    '<!ENTITY x "y">',
    "<!DOCTYPE html>",
    "<!doctype\turlset>",
    "<!ENTITY x>",
    "<!ENT\u0131TY x>",
    "<!ENT\u0130TY x>",
    "<s\u0131temap><loc>http://x.test/s</loc></s\u0131temap>",
    "<!ENTITY\u0130>",
    "<!ENTITY>",
    "<!DOCTYPE>",
]


def _assert_parity(text: str) -> None:
    assert list(iter_loc_bodies(text)) == [(m.start(), m.group(1)) for m in _LOC.finditer(text)]
    assert list(iter_lastmod_bodies(text)) == [(m.start(), m.group(1)) for m in _LASTMOD.finditer(text)]
    assert list(iter_loc_bodies_with_attributes(text)) == [
        (m.start(), m.group(1)) for m in _XLOC.finditer(text)
    ]
    assert list(iter_sitemap_open_starts(text)) == [m.start() for m in _OPEN.finditer(text)]
    assert list(iter_sitemap_close_starts(text)) == [m.start() for m in _CLOSE.finditer(text)]
    assert collapse_whitespace(text) == _WS.sub(" ", text)
    assert contains_dtd_or_entity_declaration(text) == bool(_DOCTYPE.search(text) or _ENTITY.search(text))


@pytest.mark.parametrize("text", CRAFTED)
def test_crafted_shapes_match_the_retired_regex_semantics(text):
    """Attributes, quotes, namespace, CDATA, comments, entities, case and whitespace."""
    _assert_parity(text)


def test_crafted_corpus_is_non_vacuous():
    """The corpus includes matches for every scanner, not only empty outcomes."""
    assert any(iter_loc_bodies(text) for text in CRAFTED)
    assert any(iter_lastmod_bodies(text) for text in CRAFTED)
    assert any(iter_loc_bodies_with_attributes(text) for text in CRAFTED)
    assert any(iter_sitemap_open_starts(text) for text in CRAFTED)
    assert any(iter_sitemap_close_starts(text) for text in CRAFTED)
    assert any(contains_dtd_or_entity_declaration(text) for text in CRAFTED)


def test_deterministic_fuzz_matches_the_retired_regex_semantics():
    """Seeded fuzz over tag-shaped fragments plus tricky Unicode keeps exact parity."""
    rng = random.Random(1871)
    alphabet = [
        "<loc>",
        "</loc>",
        "<LOC>",
        "<lastmod>",
        "</lastmod>",
        "<lastmod>",
        "<sitemap>",
        "</sitemap>",
        "</sitemap \n>",
        "<sitemapx>",
        "<loc a='1'>",
        "</loc>",
        "<",
        ">",
        " ",
        "\n",
        "\t",
        "\x1c",
        "\x1f",
        "\u00a0",
        "\u3000",
        "\u017f",
        "\u0130",
        "\u0301",
        "http://x.test/a",
        "&amp;",
        "<!--",
        "-->",
        "<![CDATA[",
        "]]>",
        "!DOCTYPE ",
        "!ENTITY ",
    ]
    for _ in range(4000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 18)))
        _assert_parity(text)
