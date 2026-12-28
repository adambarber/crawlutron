"""Shared sitemap linear scanners match the retired regex semantics exactly."""

from __future__ import annotations

import random
import unicodedata

import pytest
import regex

from safe_url.sitemap_tags import (
    _WHITESPACE,
    _char_matches,
    _is_word_char,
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


@pytest.mark.slow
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


_ALL_CODEPOINTS = "".join(chr(cp) for cp in range(0x110000) if not 0xD800 <= cp <= 0xDFFF)

#: Python 3.12 unicodedata 15.0 leaves these 22,614 newer-Unicode word codepoints Cn
#: while regex 2026.12.2 counts them as word chars (sample U+0558); pinned so it cannot grow.
_WORD_CLASS_DIVERGENCE_RANGES = (
    (0x0558, 0x0558),
    (0x058B, 0x058C),
    (0x05C8, 0x05C9),
    (0x088F, 0x088F),
    (0x0897, 0x0897),
    (0x0B53, 0x0B54),
    (0x0C5C, 0x0C5C),
    (0x0CDC, 0x0CDC),
    (0x1ACF, 0x1AF0),
    (0x1C89, 0x1C8A),
    (0x208F, 0x208F),
    (0x209D, 0x209F),
    (0xA7CB, 0xA7CF),
    (0xA7D2, 0xA7D2),
    (0xA7D4, 0xA7D4),
    (0xA7DA, 0xA7DD),
    (0xA7E2, 0xA7E2),
    (0xA7F1, 0xA7F1),
    (0xAB6C, 0xAB6D),
    (0x105C0, 0x105F3),
    (0x107BB, 0x107BF),
    (0x10940, 0x10959),
    (0x10D40, 0x10D65),
    (0x10D69, 0x10D6D),
    (0x10D6F, 0x10D85),
    (0x10EC2, 0x10EC7),
    (0x10ECB, 0x10ECF),
    (0x10ED9, 0x10EEE),
    (0x10EF0, 0x10EFC),
    (0x11380, 0x11389),
    (0x1138B, 0x1138B),
    (0x1138E, 0x1138E),
    (0x11390, 0x113B5),
    (0x113B7, 0x113C0),
    (0x113C2, 0x113C2),
    (0x113C5, 0x113C5),
    (0x113C7, 0x113CA),
    (0x113CC, 0x113D3),
    (0x113E1, 0x113E2),
    (0x116D0, 0x116E3),
    (0x11B0A, 0x11B0A),
    (0x11B60, 0x11B67),
    (0x11BC0, 0x11BE0),
    (0x11BF0, 0x11BF9),
    (0x11DB0, 0x11DDB),
    (0x11DE0, 0x11DE9),
    (0x11DF0, 0x11DF1),
    (0x11F5A, 0x11F5A),
    (0x1246F, 0x1246F),
    (0x12475, 0x1247F),
    (0x12550, 0x12686),
    (0x13460, 0x143FA),
    (0x16100, 0x16139),
    (0x16D40, 0x16D6C),
    (0x16D70, 0x16D79),
    (0x16EA0, 0x16EB8),
    (0x16EBB, 0x16ED3),
    (0x16FF2, 0x16FF6),
    (0x187F8, 0x187FF),
    (0x18CD6, 0x18CDA),
    (0x18CFF, 0x18CFF),
    (0x18D09, 0x18D20),
    (0x18D80, 0x18DF2),
    (0x18E00, 0x19191),
    (0x191A0, 0x191D2),
    (0x1B123, 0x1B128),
    (0x1B168, 0x1B168),
    (0x1CCF0, 0x1CCF9),
    (0x1D127, 0x1D128),
    (0x1D250, 0x1D252),
    (0x1D25B, 0x1D25C),
    (0x1D25F, 0x1D25F),
    (0x1D280, 0x1D281),
    (0x1D6A6, 0x1D6A6),
    (0x1DF1F, 0x1DF24),
    (0x1DF2B, 0x1DF81),
    (0x1DF90, 0x1DF96),
    (0x1DFCD, 0x1DFFF),
    (0x1E5D0, 0x1E5FA),
    (0x1E6C0, 0x1E6DE),
    (0x1E6E0, 0x1E6F5),
    (0x1E6FE, 0x1E6FF),
    (0x2B73A, 0x2B73F),
    (0x2B81E, 0x2B81E),
    (0x2CEA2, 0x2CEAD),
    (0x2EBF0, 0x2EE5D),
    (0x323B0, 0x33479),
    (0x3D000, 0x3FC3F),
)


def _pinned_word_class_divergence() -> frozenset[int]:
    return frozenset(cp for start, end in _WORD_CLASS_DIVERGENCE_RANGES for cp in range(start, end + 1))


@pytest.mark.slow
def test_word_class_divergence_is_pinned_to_python_15_cn_codepoints():
    """Python 15.0 Cn codepoints (22,614, e.g. U+0558) differ from regex \\w; pinned exactly.

    Documented deliberate divergence: <loc U+0558> matches here while retired regex says no.
    """
    regex_word = {ord(m.group(0)) for m in regex.compile(r"\w").finditer(_ALL_CODEPOINTS)}
    ours = {cp for cp in range(0x110000) if not 0xD800 <= cp <= 0xDFFF and _is_word_char(chr(cp))}
    missing = regex_word - ours
    assert ours - regex_word == set()
    assert missing == _pinned_word_class_divergence()
    assert len(missing) == 22_614
    assert 0x0558 in missing
    assert all(unicodedata.category(chr(cp)) == "Cn" for cp in missing)
    body = "<loc\u0558>http://a.b/x</loc>"
    assert list(_XLOC.finditer(body)) == []
    assert list(iter_loc_bodies_with_attributes(body)) == [(0, "http://a.b/x")]
    assert list(_OPEN.finditer("<sitemap\u0558>")) == []
    assert list(iter_sitemap_open_starts("<sitemap\u0558>")) == [0]


@pytest.mark.slow
def test_whitespace_class_is_exactly_the_25_regex_space_codepoints():
    """The explicit whitespace set is regex's 25 code points; C0 separators 0x1c-0x1f stay out."""
    regex_space = {m.group(0) for m in regex.compile(r"\s").finditer(_ALL_CODEPOINTS)}
    assert _WHITESPACE == frozenset(regex_space)
    assert len(regex_space) == 25
    assert all(chr(cp) not in regex_space for cp in range(0x1C, 0x20))


@pytest.mark.slow
def test_casefold_equivalence_matches_regex_for_every_tag_letter():
    """Casefold matching agrees with regex (?i) for every tag letter across all codepoints."""
    pattern_chars = "sloctamdurpiexnI"
    allowed_folds = set(pattern_chars.lower())
    pool = set("\u0130\u0131\u017f") | {ch for ch in _ALL_CODEPOINTS if ch.casefold() in allowed_folds}
    for pattern_char in pattern_chars:
        ours = {ch for ch in pool if _char_matches(pattern_char, ch)}
        theirs = {m.group(0) for m in regex.compile(f"(?i){pattern_char}").finditer(_ALL_CODEPOINTS)}
        assert ours == theirs, pattern_char
