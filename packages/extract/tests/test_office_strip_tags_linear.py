"""S4a (#2408): _strip_tags uses a deterministic linear scanner, no regex/timeout contract."""

from __future__ import annotations

import crawlutron_extract.office as office


def test_strip_tags_does_not_use_bounded_regex_timeout_contract(monkeypatch):
    """Mutant: reintroduce regex sub(timeout=...) contract => would call bounded regex."""
    assert not hasattr(office, "DEFAULT_MATCH_TIMEOUT_SECONDS")
    for name in ("_XML_DECL_RE", "_PI_RE", "_COMMENT_RE", "_TAG_RE"):
        assert not hasattr(office, name)
    calls: list[object] = []

    def boom(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("bounded regex called")

    monkeypatch.setattr(office, "match_bounded", boom)
    monkeypatch.setattr(office, "compile_bounded", boom)
    assert office._strip_tags(b"<p>ok</p>") == "ok"
    assert calls == []


def test_strip_tags_parity_xml_decl_pi_comment_tag_and_entities():
    sample = (
        b"<?xml version=\"1.0\" encoding=\"utf-8\"?>"
        b"<?pi data?><p>Hello &amp; <b>world</b></p><!-- note -->"
    )
    assert office._strip_tags(sample) == "Hello &amp; world"


def test_strip_tags_parity_nestedish_angle_brackets_inside_pi_and_comment():
    # PI allows '<' when not followed by '?'; comment allows '<' when not followed by '!'.
    sample = b"<?pi a <2003 ?>A<!-- b <2004 -->B"
    assert office._strip_tags(sample) == "A B"


def test_strip_tags_parity_malformed_unclosed_constructs_preserved_as_text():
    # Unterminated constructs: no match => left as-is, then whitespace collapsed.
    assert office._strip_tags(b"<!-- no end") == "<!-- no end"
    assert office._strip_tags(b"<?pi no end") == "<?pi no end"
    assert office._strip_tags(b"<tag no end") == "<tag no end"


def test_strip_tags_parity_malformed_nested_comment_leaves_outer_shell():
    # Nested comment opener breaks outer comment; inner well-formed comment is stripped.
    sample = b"<!-- a <!-- b -->hello"
    assert office._strip_tags(sample) == "<!-- a hello"


def test_strip_tags_parity_whitespace_collapse_and_text_preserved():
    sample = b"  <p>  hello \n\t world &lt;ok&gt;  </p>  "
    assert office._strip_tags(sample) == "hello world &lt;ok&gt;"


def test_strip_tags_deadline_hit_returns_empty():
    calls: list[int] = []

    def hit() -> bool:
        calls.append(1)
        return True

    assert office._strip_tags(b"<p>hello</p>", hit) == ""
    assert len(calls) >= 1


def test_strip_tags_large_input_linear_no_timeout():
    # Large input exercises linear scan; no wall-clock timeout contract exists.
    payload = (b"<p>hello</p>" * 20000) + b"<!-- c -->" + (b"<?pi x?>" * 1000)
    out = office._strip_tags(payload)
    assert out == " ".join(["hello"] * 20000)
