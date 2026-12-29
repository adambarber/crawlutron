"""Office notes relationship scan: linear semantics, no bounded regex."""

from __future__ import annotations

import crawlutron_extract.office_notes as office_notes
from tests._assertions import install_bounded_door_guard


def _rels(*relationships: str) -> bytes:
    body = "".join(relationships)
    return f"<Relationships>{body}</Relationships>".encode()


def _rel(type_attr: str, target: str, *, extra: str = "") -> str:
    return f'<Relationship{extra} Type="{type_attr}" Target="{target}"/>'


def _notes_name(rels: bytes | None, *, slide: str = "ppt/slides/slide1.xml") -> str | None:
    read = {"ppt/slides/_rels/slide1.xml.rels": rels}.get
    return office_notes.notes_member_name(slide, read, [])


def test_notes_member_name_never_reaches_the_bounded_regex_door(monkeypatch):
    """The scan is linear; a reintroduced bounded-regex scan would trip the guard."""
    calls = install_bounded_door_guard(monkeypatch)
    rels = _rels(
        _rel("http://x/other", "../other/thing.xml"),
        _rel("http://x/notesSlide", "../notesSlides/notesSlide1.xml"),
        _rel("http://x/notesSlide", "../notesSlides/notesSlide2.xml"),
    )
    assert _notes_name(rels) == "ppt/notesSlides/notesSlide1.xml"
    assert calls == [], f"bounded regex door was called: {calls}"


def test_notes_member_name_source_has_no_bounded_regex_names():
    """Mutant guard: reintroducing compile_bounded/match_bounded fails this row."""
    import inspect

    source = inspect.getsource(office_notes)
    for name in ("compile_bounded", "match_bounded", "safe_regex"):
        assert name not in source, f"{name} reintroduced in office_notes"


def test_notes_rel_type_and_target_attrs_match_existing_behavior():
    rels = _rels(
        _rel(
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide",
            "../notesSlides/notesSlide2.xml",
        )
    )
    assert _notes_name(rels, slide="ppt/slides/slide2.xml") == "ppt/notesSlides/notesSlide2.xml"


def test_notes_member_name_accepts_attribute_order_and_spacing():
    rels = (
        b"<Relationships>"
        b'<Relationship   Target="../notesSlides/notesSlide1.xml"   '
        b'Type="http://x/notesSlide"  />'
        b"</Relationships>"
    )
    assert _notes_name(rels) == "ppt/notesSlides/notesSlide1.xml"


def test_notes_member_name_ignores_non_notes_and_non_relationship_shapes():
    rels = _rels(
        '<RelationshipX Type="http://x/notesSlide" Target="../notesSlides/notesSlideX.xml"/>',
        _rel("http://x/slide", "../slides/slide2.xml"),
        '<Relationship Type="http://x/notesSlide"/>',
        _rel("http://x/notesSlide", "../notesSlides/notesSlide1.xml"),
    )
    # RelationshipX must not match (word boundary). Missing Target should not block real one.
    assert _notes_name(rels) == "ppt/notesSlides/notesSlide1.xml"


def test_notes_member_name_ignores_notes_type_without_slash_suffix_match():
    rels = _rels(
        _rel("http://x/notesSlideExtra", "../notesSlides/notesSlideBad.xml"),
        _rel("http://x/notesSlide", "../notesSlides/notesSlideGood.xml"),
    )
    assert _notes_name(rels) == "ppt/notesSlides/notesSlideGood.xml"


def test_notes_member_name_returns_none_when_no_notes_relation():
    rels = _rels(_rel("http://x/slide", "../slides/slide2.xml"))
    assert _notes_name(rels) is None


def test_notes_member_name_large_input_scans_linearly_without_bounded_regex(monkeypatch):
    calls = install_bounded_door_guard(monkeypatch)
    noise = _rel("http://x/slide", "../slides/slide9.xml") * 5000
    rels = _rels(noise, _rel("http://x/notesSlide", "../notesSlides/notesSlide1.xml"))
    assert _notes_name(rels) == "ppt/notesSlides/notesSlide1.xml"
    assert calls == [], f"bounded regex door was called: {calls}"
