"""URL-valued attributes are caller-visible carriers, so a secret pair masks at extraction (#1948)."""

from __future__ import annotations

import json

import pytest

from crawlutron_extract import extract
from crawlutron_extract.links import extract_discovered_links
from crawlutron_extract.models import Extraction


def _carriers(result: Extraction) -> dict[str, str]:
    """Every caller-visible carrier, rendered as text so one sweep proves absence."""
    return {
        "text": result.text,
        "markdown": result.markdown,
        "links": json.dumps([str(link) for link in result.links]),
        "frames": json.dumps(result.frames),
        "forms": json.dumps(result.forms),
        "tables": json.dumps(result.tables),
        "records": json.dumps(result.records, default=str),
    }


def _assert_no_token(result: Extraction) -> None:
    for carrier, rendered in _carriers(result).items():
        assert "TOK" not in rendered, f"{carrier} leaked the token: {rendered}"


def test_anchor_href_secret_never_reaches_a_carrier():
    """An <a href> credential is masked in both the markdown and the links list (#1948)."""
    result = extract(b'<a href="https://e.test/x?token=TOK">link</a>', "text/html")
    _assert_no_token(result)
    assert result.markdown == "[link](https://e.test/x?[REDACTED])"
    assert result.links == [] and result.links_refused == 1


def test_image_source_secret_never_reaches_markdown():
    """An <img> src credential is masked where the image is rendered (#1948)."""
    result = extract(b'<img src="https://e.test/i.png?token=TOK" alt="i">', "text/html")
    _assert_no_token(result)
    assert result.markdown == "![i](https://e.test/i.png?[REDACTED])"


def test_two_distinct_same_origin_secret_links_stay_distinct():
    """Kills mutant: whole-token collapse dropping the second same-origin link."""
    html = b'<a href="https://e.test/x?token=TOK">x</a><a href="https://e.test/y?token=TOK2">y</a>'
    result = extract(html, "text/html", url="https://e.test/")
    assert result.links == []
    assert result.markdown == ("[x](https://e.test/x?[REDACTED])[y](https://e.test/y?[REDACTED])")
    records, refused = extract_discovered_links(html, "https://e.test/")
    assert refused == 2
    assert records == []


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("https://e.test/p?next=token=SECRET", "[l](https://e.test/p?[REDACTED])"),
        ("https://e.test/next=token=SECRET", "[l](https://e.test/[REDACTED])"),
        ("https://host/u:a;b@evil.example/x", "[l](https://host/[REDACTED])"),
        ("https://e.test/p#u:a;b@evil=1", "[l](https://e.test/p#[REDACTED])"),
        ("https://e.test/p#next=token=SECRET", "[l](https://e.test/p#[REDACTED])"),
    ],
)
def test_markdown_masks_nested_pairs_and_separator_userinfo(href: str, expected: str):
    """Kills mutant: markdown link carrier bypassing one candidate/userinfo rule."""
    result = extract(f'<a href="{href}">l</a>'.encode(), "text/html")
    assert result.markdown == expected
    assert "SECRET" not in result.markdown and "evil" not in result.markdown


def test_normalized_url_with_nbsp_path_masks_marker_and_refuses_the_link():
    """Kills mutant: an unparseable NBSP href surviving into a link carrier."""
    result = extract(b'<a href="https://e.test/path\xc2\xa0x">l</a>', "text/html", url="https://e.test/")
    assert result.markdown == "[l]([REDACTED])"
    assert result.links == []
    assert result.links_refused == 1


@pytest.mark.parametrize(
    ("url", "expected_markdown", "expected_metadata"),
    [
        (
            "https://host;next=token=CANARY7/x",
            "[l](https://[REDACTED]/x)",
            "https://[REDACTED]/x",
        ),
        (
            "https://next=token=CANARY7.example/x",
            "[l](https://[REDACTED]/x)",
            "https://[REDACTED]/x",
        ),
        ("https://host/u:CANARY7?@evil.example/x", "[l]([REDACTED])", "<unparseable-url>"),
        ("https://host/u:CANARY7#@evil.example/x", "[l]([REDACTED])", "<unparseable-url>"),
        ("https://u%3ACANARY7?v%40evil.example/x", "[l]([REDACTED])", "<unparseable-url>"),
        ("https://host?u:CANARY7#@evil.example", "[l]([REDACTED])", "<unparseable-url>"),
    ],
)
def test_authority_pair_and_cross_component_shapes_reach_no_extraction_carrier(
    url: str, expected_markdown: str, expected_metadata: str
):
    """Kills mutant: carrier path leaking nested/cross-component secrets or guessing metadata."""
    html = (
        f'<a href="{url}">l</a>'
        f'<iframe src="{url}"></iframe>'
        f'<form action="{url}"></form>'
        f'<meta property="og:url" content="{url}">'
        f'<meta property="og:image" content="{url}">'
    ).encode()
    result = extract(html, "text/html", url="https://doc.example/page")
    masked_url = expected_markdown[4:-1]
    assert result.markdown == expected_markdown
    assert result.links == []
    assert result.links_refused == 1
    assert result.frames == [{"src": masked_url, "name": "", "sandbox": ""}]
    assert result.forms == [{"action": masked_url, "method": "GET", "fields": []}]
    assert "CANARY7" not in json.dumps(_carriers(result))
    assert result.metadata["og_url"] == expected_metadata
    assert result.metadata["og_image"] == result.metadata["og_url"]


def test_a_srcset_only_secret_reaches_no_carrier():
    """srcset is read by no carrier today; this pins that a later one masks it (#1948)."""
    html = b'<img srcset="https://e.test/j.png?token=TOK 1x" alt="i">'
    for carrier, rendered in _carriers(extract(html, "text/html")).items():
        assert "TOK" not in rendered, f"{carrier} leaked the token: {rendered}"


def test_form_action_secret_never_reaches_a_carrier():
    """The form action takes the same door as every other URL attribute (#1948)."""
    html = b'<form action="https://e.test/go?token=TOK"><input name="q" value="v"></form>'
    result = extract(html, "text/html")
    for carrier, rendered in _carriers(result).items():
        assert "TOK" not in rendered, f"{carrier} leaked the token: {rendered}"
    assert result.forms[0]["action"] == "https://e.test/go?[REDACTED]"


def test_a_benign_query_keeps_its_value_in_both_url_carriers():
    """Quiet row: zipcode is caller-visible data, so the markdown and links keep it (#1948)."""
    result = extract(b'<a href="https://e.test/x?zipcode=90210">link</a>', "text/html")
    assert result.markdown == "[link](https://e.test/x?zipcode=90210)"
    assert str(result.links[0]) == "https://e.test/x?zipcode=90210"
    assert "REDACTED" not in json.dumps(_carriers(result))


def test_a_relative_href_renders_verbatim_in_markdown():
    """Most hrefs carry no scheme, so the door must pass them rather than give up (#1948)."""
    for html, expected in (
        (b'<a href="/about">l</a>', "[l](/about)"),
        (b'<a name="top">Jump</a>', "Jump"),
        (b"<img alt=x>", "![x]()"),
    ):
        assert extract(html, "text/html").markdown == expected, html


def test_a_relative_url_secret_masks_in_markdown():
    """A schemeless href still carries pairs, so the free-text door masks them (#1948)."""
    result = extract(b'<a href="/x?token=TOK">l</a>', "text/html")
    assert result.markdown == "[l](/x?[REDACTED])"
    assert "TOK" not in json.dumps(_carriers(result))


def test_a_relative_fragment_secret_masks_in_markdown():
    """A fragment carries pairs too; `#token=` has no `?`, yet it is a pair (#1948)."""
    result = extract(b'<a href="/x#token=TOK">l</a>', "text/html")
    assert result.markdown == "[l](/x#[REDACTED])"
    assert "TOK" not in json.dumps(_carriers(result))


def test_protocol_relative_userinfo_never_reaches_markdown():
    """`//user:pass@host` has no scheme, so the free-text door must open a span on it (#1948)."""
    for html, expected in (
        (b'<a href="//u:p@h/x">l</a>', "[l](//[REDACTED]@h/x)"),
        (b'<a href=" //u:p@h/x">l</a>', "[l]([REDACTED])"),
        (b'<img src="//u:p@h/i.png" alt="i">', "![i](//[REDACTED]@h/i.png)"),
    ):
        result = extract(html, "text/html")
        assert result.markdown == expected, html
        assert "u:p" not in json.dumps(_carriers(result)), html


def test_a_control_character_inside_userinfo_cannot_skip_the_mask():
    """Encoding runs BEFORE masking: an encoded control no longer ends a span with no ``@`` (#1948)."""
    for html, expected in (
        (b'<a href="//u:\npass@h/x">l</a>', "[l](//[REDACTED]@h/x)"),
        (b'<a href="//u:pass\t@h/x">l</a>', "[l](//[REDACTED]@h/x)"),
        (b'<a href="https://u:\npass@h/x">l</a>', "[l](https://[REDACTED]@h/x)"),
    ):
        result = extract(html, "text/html")
        assert result.markdown == expected, html
        assert "pass" not in json.dumps(_carriers(result)), html


def test_a_slash_run_before_userinfo_still_masks():
    """``////u:p@h/x`` parses to an empty netloc, so the span must start past the run (#1948)."""
    result = extract(b'<a href="////u:p@h/x">l</a>', "text/html")
    assert result.markdown == "[l]([REDACTED])", result.markdown
    assert "u:p" not in json.dumps(_carriers(result))


def test_an_alt_control_character_cannot_break_the_markdown_line():
    """Alt text is free text too, so an embedded newline is encoded, not emitted (#1948)."""
    result = extract(b'<img alt="a\nb" src="/i.png">', "text/html")
    assert result.markdown == "![a%0Ab](/i.png)", result.markdown


def test_a_control_character_cannot_break_the_markdown_line():
    """An attribute newline must not forge a second markdown line (#1948)."""
    result = extract(b'<a href="/x\ny">l</a>', "text/html")
    assert result.markdown == "[l](/x%0Ay)", result.markdown
