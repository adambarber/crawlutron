"""Neither a retired extraction library nor the deleted value returns to a live surface."""

from __future__ import annotations

import pathlib
import re

import pytest

from crawlutron.models.crawl_extraction_method import CrawlExtractionMethod
from crawlutron.vocabulary.extraction import EXTRACTION_DESCRIPTIONS
from tests.invariants import _doc_source_scans as scans

_BACKTICK = re.compile(r"`[^`\n]*`")
_REMOVED_LIBS = ("markitdown", "markdownify")
_DELETED_METHOD = "trafilatura"
#: The value-only token: matches ``\`dom\``` but never ``html_dom`` or ``dom_text``.
_DOM_TOKEN = re.compile(r"(?<![A-Za-z0-9_])dom(?![A-Za-z0-9_])")
#: Source carries the value as a quoted literal; a ``dom`` parameter is not a revival.
_DOM_LITERAL = re.compile(r"(['\"])dom\1")
#: Docs carry the value backticked; ``html_dom`` in prose is a symbol, not a revival.
_DOM_DOC_VALUE = re.compile(r"`dom`")
#: An advertised roster names the retired value beside its siblings, exactly.
_DOM_ROSTER = re.compile(r"full,\s*document,?\s*(or\s+)?dom\b")


def _removed_from_lock() -> tuple[str, ...]:
    lock = scans.read_doc("uv.lock").lower()
    return tuple(name for name in _REMOVED_LIBS if f'name = "{name}"' in lock)


def _stale_extraction_offenders(text: str, document: str) -> list[str]:
    offenders: list[str] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        prose = _BACKTICK.sub("", raw).lower()
        for name in _REMOVED_LIBS:
            if re.search(rf"\b{name}\b", prose):
                offenders.append(f"{document}:{number}: names removed extraction library {name!r}")
    return offenders


def _description_offenders(descriptions: dict[str, str]) -> list[str]:
    return [
        f"EXTRACTION_DESCRIPTIONS[{key}]: names removed library {name!r}"
        for key, description in descriptions.items()
        for name in _REMOVED_LIBS
        if re.search(rf"\b{name}\b", description, re.I)
    ]


def _production_offenders() -> list[str]:
    """Every derived source file, plus the roots the walk skipped or found empty."""
    files = scans.derived_source_files()
    offenders = scans.scan_hole_offenders(scans.import_roots(), files, "removed-library")
    offenders.extend(
        f"{scans.repo_relative(path)}: names removed extraction library {name!r}"
        for path, text in files.items()
        for name in _REMOVED_LIBS
        if re.search(rf"\b{name}\b", text, re.I)
    )
    return offenders


def _deleted_text_offenders(text: str, document: str) -> list[str]:
    return [
        f"{document}:{number}: revived deleted extraction value {_DELETED_METHOD!r}"
        for number, raw in enumerate(text.splitlines(), start=1)
        if _DELETED_METHOD in raw.lower()
    ]


def _source_text_offenders(texts: dict[str, str]) -> list[str]:
    """Name the deleted value in every labelled source text."""
    return [hit for label, text in texts.items() for hit in _deleted_text_offenders(text, label)]


def _deleted_method_offenders() -> list[str]:
    offenders = [
        f"CrawlExtractionMethod: revived deleted value {method.value!r}"
        for method in CrawlExtractionMethod
        if _DELETED_METHOD in method.value.lower()
    ]
    offenders.extend(
        f"EXTRACTION_DESCRIPTIONS[{key}]: revived deleted value"
        for key, description in EXTRACTION_DESCRIPTIONS.items()
        if _DELETED_METHOD in key.lower() or _DELETED_METHOD in description.lower()
    )
    files = scans.derived_source_files()
    offenders.extend(scans.scan_hole_offenders(scans.import_roots(), files, "deleted-value"))
    sources = {scans.repo_relative(path): text for path, text in files.items()}
    pinned = (scans.NOTICE_SOURCE, *scans.ACTIVE_DOCS)
    sources.update({relative: scans.read_doc(relative) for relative in pinned})
    offenders.extend(_source_text_offenders(sources))
    return offenders


def test_active_docs_name_no_removed_extraction_library():
    failures = [f"{name!r} is back in uv.lock" for name in _removed_from_lock()]
    failures.extend(
        hit
        for relative in scans.ACTIVE_DOCS
        for hit in _stale_extraction_offenders(scans.read_doc(relative), relative)
    )
    assert not failures, "; ".join(failures)


def test_active_docs_gate_bites_a_reintroduced_library_claim():
    planted = "`full` — Unified pipeline (markitdown for documents)."
    offenders = _stale_extraction_offenders(planted, "README.md")
    assert any("names removed extraction library" in hit for hit in offenders), offenders


def test_discovery_descriptions_name_no_removed_extraction_library():
    assert not (failures := _description_offenders(dict(EXTRACTION_DESCRIPTIONS))), "; ".join(failures)


def test_discovery_descriptions_gate_bites_a_planted_claim():
    planted = {**dict(EXTRACTION_DESCRIPTIONS), "full": "markitdown for documents"}
    assert any("names removed library 'markitdown'" in hit for hit in _description_offenders(planted))


def test_extraction_source_names_no_removed_library():
    assert not (failures := _production_offenders()), "; ".join(failures)


def test_removed_library_scan_names_every_derived_member(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    """A member the retired three-file roster never listed must still be named."""
    for root, removed in (
        ("packages/sdk/src/crawlutron_sdk", "markitdown"),
        ("packages/core/src/crawlutron", "markdownify"),
    ):
        scans.imitate_live_sources(tmp_path, root, f'METHOD = "{removed}"\n')
        monkeypatch.setattr(f"{scans.__name__}.REPO_ROOT", tmp_path)
        monkeypatch.setattr(f"{scans.__name__}.import_roots", lambda root=root: (root,))
        expected = f"{root}/module.py: names removed extraction library {removed!r}"
        offenders = _production_offenders()
        assert expected in offenders, f"{root} plant went unnamed: {offenders}"


def test_deleted_extraction_value_is_absent_from_live_surfaces():
    assert not (failures := _deleted_method_offenders()), "; ".join(failures)


def test_deleted_extraction_value_gate_bites_a_documented_value():
    planted = "- `trafilatura` — HTML-only main-text path; documents are not parsed."
    offenders = _deleted_text_offenders(planted, "README.md")
    assert any("revived deleted extraction value" in hit for hit in offenders), offenders


def test_deleted_extraction_value_gate_bites_a_source_value():
    planted = 'EXTRACTION_TRAFILATURA: str = "trafilatura"'
    offenders = _deleted_text_offenders(planted, "packages/core/src/crawlutron/vocabulary/extraction.py")
    assert any("revived deleted extraction value" in hit for hit in offenders), offenders


def test_a_newly_derived_member_is_scanned_for_the_deleted_value(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    """A member the retired literal roster never listed must be read, not skipped."""
    root = "packages/new/src/new_pkg"
    scans.imitate_live_sources(tmp_path, root, f'METHOD = "{_DELETED_METHOD}"\n')
    monkeypatch.setattr(f"{scans.__name__}.REPO_ROOT", tmp_path)
    monkeypatch.setattr(f"{scans.__name__}.import_roots", lambda: (root,))
    offenders = _deleted_method_offenders()
    assert any(f"{root}/module.py:1: revived deleted extraction value" in hit for hit in offenders), offenders


def _dom_offenders(member_values: list[str], descriptions: dict[str, str]) -> list[str]:
    """The retired ``dom`` value, matched exactly so ``html_dom`` stays quiet."""
    offenders = [
        f"CrawlExtractionMethod: revived deleted value {value!r}" for value in member_values if value == "dom"
    ]
    offenders.extend(
        f"EXTRACTION_DESCRIPTIONS[{key}]: revived deleted value" for key in descriptions if key == "dom"
    )
    files = scans.derived_source_files()
    offenders.extend(
        f"{scans.repo_relative(path)}:{number}: revived deleted extraction value 'dom'"
        for path, text in files.items()
        for number, raw in enumerate(text.splitlines(), start=1)
        if _DOM_LITERAL.search(raw) is not None or _DOM_ROSTER.search(raw) is not None
    )
    offenders.extend(
        f"{relative}:{number}: revived deleted extraction value 'dom'"
        for relative in scans.ACTIVE_DOCS
        for number, raw in enumerate(scans.read_doc(relative).splitlines(), start=1)
        if _DOM_DOC_VALUE.search(raw) is not None
    )
    return offenders


def test_the_retired_dom_method_is_absent_from_live_surfaces():
    failures = _dom_offenders(
        [method.value for method in CrawlExtractionMethod], dict(EXTRACTION_DESCRIPTIONS)
    )
    assert not failures, "; ".join(failures)


def test_the_retired_dom_gate_bites_a_restored_member():
    assert _dom_offenders(["full", "dom"], {}), "a restored enum member went unnamed"


def test_the_retired_dom_gate_bites_a_documented_value():
    planted = "- `dom` — DOM-text passthrough without the document or main-text paths."
    assert _DOM_DOC_VALUE.search(planted) is not None, "the planted doc line escaped the token"


def test_the_retired_dom_gate_bites_a_source_literal(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    root = "packages/core/src/crawlutron"
    scans.imitate_live_sources(tmp_path, root, 'EXTRACTION_DOM: str = "dom"\n')
    monkeypatch.setattr(f"{scans.__name__}.REPO_ROOT", tmp_path)
    monkeypatch.setattr(f"{scans.__name__}.import_roots", lambda: (root,))
    offenders = _dom_offenders(["full", "document"], {})
    assert any("revived deleted extraction value 'dom'" in hit for hit in offenders), offenders


def test_the_retired_dom_gate_bites_an_advertised_roster(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    root = "packages/mcp/src/crawlutron_mcp"
    scans.imitate_live_sources(tmp_path, root, 'HINT = "extraction (full, document, dom)"\n')
    monkeypatch.setattr(f"{scans.__name__}.REPO_ROOT", tmp_path)
    monkeypatch.setattr(f"{scans.__name__}.import_roots", lambda: (root,))
    offenders = _dom_offenders(["full", "document"], {})
    assert any("revived deleted extraction value 'dom'" in hit for hit in offenders), offenders


def test_the_retired_dom_token_stays_quiet_on_real_symbols():
    quiet = (
        "from crawlutron_extract.html_dom import build_dom, DOMNode\ndef _match(dom, selectors):\n"
        "    return extract_records(dom, selectors)"
    )
    assert _DOM_LITERAL.search(quiet) is None, "the literal matcher fired on a dom parameter"
    assert _DOM_DOC_VALUE.search(quiet) is None, "the doc matcher fired on html_dom"


def test_scan_hole_gate_distinguishes_a_skipped_root_from_an_empty_one(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    """A root with unread files and one with none must report two different holes."""
    monkeypatch.setattr(f"{scans.__name__}.REPO_ROOT", tmp_path)
    skipped, empty = "packages/new/src/new_pkg", "packages/empty/src/empty_pkg"
    scans.imitate_live_sources(tmp_path, skipped, "VALUE = 1\n")
    assert scans.scan_hole_offenders((skipped,), {}, "deleted-value") == [
        f"{skipped}: ships 1 python file(s) the deleted-value scan never read"
    ]
    assert scans.scan_hole_offenders((empty,), {}, "deleted-value") == [
        f"{empty}: import root ships no python file, so the deleted-value scan is vacuous"
    ]
    monkeypatch.setattr(f"{scans.__name__}.import_roots", lambda: (skipped,))
    monkeypatch.setattr(f"{scans.__name__}.derived_source_files", lambda: {})
    assert any("the deleted-value scan never read" in hit for hit in _deleted_method_offenders())
    assert any("the removed-library scan never read" in hit for hit in _production_offenders())
