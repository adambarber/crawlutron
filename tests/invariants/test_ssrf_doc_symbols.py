"""Every symbol architecture-ssrf.md attributes to a file must exist there at its cited line.

The doc cited `build_pinned_request`, `RedirectChain` and `_CREDENTIAL_HEADERS`
long after they were deleted, and cited live symbols at dead line numbers.
"""

from __future__ import annotations

import inspect
import io
import pathlib
import sys

import pytest

from scripts.doc_blocks import bounds_or_problem, fenced_body, replace_fenced_body
from scripts.gen_ssrf_symbol_index import (
    DOC,
    citation_documents,
    citations,
    defects,
    index_block,
    main,
    render_index,
    render_into,
)
from tests._walk_primitives import discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT

_SYMBOLS = ("build_pinned_request", "RedirectChain", "_CREDENTIAL_HEADERS")
_MIDDLEWARE = "packages/rest/src/crawlutron_rest/api/middleware.py"

#: Citation spans in docs/architecture-ssrf.md at the remediation commit; the
#: gate never lets the doc's citation set shrink below it (24/33 vanished green before #1702).
_SSRF_CITATION_FLOOR = 33


def _document() -> str:
    """The live doc text."""
    return read_file_text(DOC)


def test_every_cited_symbol_exists_in_the_file_it_names() -> None:
    """The gate reds on a citation of a symbol the named module no longer defines,
    on an attribution it cannot resolve, and on a cited line the symbol is not at."""
    offenders = defects(_document())
    assert not offenders, "architecture-ssrf.md cites symbols that no longer exist:\n" + "\n".join(offenders)


def test_the_symbol_index_block_matches_the_citations() -> None:
    """The index is regenerated from the doc's own attributions, never hand-kept."""
    assert index_block(_document()) == render_index(_document()), (
        "the symbol index drifted from the doc's citations; run "
        "`.venv/bin/python -m scripts.gen_ssrf_symbol_index --render` to repair it"
    )


def test_the_index_is_not_empty() -> None:
    """The citation count must not fall below the remediation-commit floor;
    a shrinking attribution set reds the gate, never a hand-kept row threshold."""
    count = len(citations(_document()))
    assert count >= _SSRF_CITATION_FLOOR, (
        f"docs/architecture-ssrf.md has {count} citation span(s); "
        f"the floor is {_SSRF_CITATION_FLOOR}; re-ground it in the doc"
    )


def test_an_ambiguous_basename_is_a_defect() -> None:
    """Two files share `credentials.py`; a bare basename must name both, never be skipped."""
    offenders = defects("`apply_credentials` (`credentials.py:49`)\n")
    assert any("ambiguous" in offender and "credentials.py" in offender for offender in offenders), offenders


def test_a_missing_file_citation_is_a_defect() -> None:
    """A path no tracked file carries cannot be silently dropped from the index."""
    offenders = defects("`classify` (`no_such_module.py:134`)\n")
    assert any("no_such_module.py" in offender for offender in offenders), offenders


def _middleware_span(symbol: str) -> tuple[int, int]:
    """The live def span of one middleware symbol, so no citation literal goes stale."""
    from crawlutron_rest.api import middleware

    lines, start = inspect.getsourcelines(getattr(middleware, symbol))
    return start, start + len(lines) - 1


def test_a_dead_line_number_is_a_defect() -> None:
    """A span that misses the live def fires, naming the symbol and its true line."""
    start, _end = _middleware_span("reject_hostile_origin")
    offenders = defects(f"`reject_hostile_origin` (`{_MIDDLEWARE}:{start + 1000}-{start + 1010}`)\n")
    assert any("reject_hostile_origin" in offender and str(start) in offender for offender in offenders), (
        offenders
    )


def test_a_correct_line_number_is_spared() -> None:
    """The clean half: a symbol cited at its live def span must not fire."""
    start, end = _middleware_span("reject_hostile_origin")
    assert defects(f"`reject_hostile_origin` (`{_MIDDLEWARE}:{start}-{end}`)\n") == []


def test_a_prose_span_past_the_file_end_is_a_defect() -> None:
    """An unpaired path citation is gated too: a line span beyond the file reds."""
    offenders = defects(f"The guard (`{_MIDDLEWARE}:9000-9010`) refuses.\n")
    assert any("9010" in offender for offender in offenders), offenders


def test_a_prose_connector_citation_is_a_defect() -> None:
    """The one accepted form is `symbol` (`path:line`); a prose connector must red."""
    offenders = defects(f"`reject_hostile_origin` in `{_MIDDLEWARE}:54`\n")
    assert any("citation form" in offender for offender in offenders), offenders


def test_a_path_first_citation_is_a_defect() -> None:
    """The reversed order is the drift shape this gate exists to delete, not to read."""
    offenders = defects(f"(`{_MIDDLEWARE}:54` `reject_hostile_origin`)\n")
    assert any("citation form" in offender for offender in offenders), offenders


@pytest.mark.parametrize(
    "document",
    (
        f"`reject_hostile_origin` (`{_MIDDLEWARE}`)\n",
        f"`reject_hostile_origin`(`{_MIDDLEWARE}:54`)\n",
        f"`reject_hostile_origin` (`{_MIDDLEWARE}`):54\n",
        f"reject_hostile_origin (`{_MIDDLEWARE}:54-73`)\n",
    ),
)
def test_an_escape_shaped_attribution_is_a_defect(document: str) -> None:
    """A wrong-space, post-paren line, missing line, or unbackticked symbol must red."""
    assert any("citation form" in offender for offender in defects(document)), defects(document)


@pytest.mark.parametrize("symbol", ("apply_credentials", "origin_allowed", "origin_of"))
def test_each_formerly_skipped_attribution_is_in_the_index(symbol: str) -> None:
    """The three attributions the basename map dropped (two ambiguous, one misformed)
    are index rows, so no attribution can vanish without a defect."""
    block = index_block(_document())
    assert block is not None
    assert f"| `{symbol}` |" in block, symbol


def test_compare_mode_reports_a_stale_symbol_index_with_status_one(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A mangled index row with valid citations is drift (status 1), never a match."""
    stale = _document().replace("| `classify` |", "| `classifx` |", 1)
    target = tmp_path / "architecture-ssrf.md"
    target.write_text(stale, encoding="utf-8")
    monkeypatch.setattr("scripts.gen_ssrf_symbol_index.DOC", target)
    assert main([]) == 1
    assert "symbol index does not resolve against the live tree" in capsys.readouterr().out


def test_render_into_rewrites_a_stale_index() -> None:
    """The advertised repair path repairs: a mangled row is regenerated, not kept."""
    stale = _document().replace("| `classify` |", "| `classifx` |")
    repaired = render_into(stale)
    assert repaired is not None
    block = index_block(repaired)
    assert block is not None
    assert block == render_index(stale)
    assert "| `classify` |" in block


def test_the_render_mode_writes_the_document(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``--render`` rewrites the doc in place, so the gate's repair hint is honest."""
    target = tmp_path / "architecture-ssrf.md"
    target.write_text(_document().replace("| `classify` |", "| `classifx` |"), encoding="utf-8")
    monkeypatch.setattr("scripts.gen_ssrf_symbol_index.DOC", target)
    assert main(["--render"]) == 0
    assert index_block(read_file_text(target)) == index_block(_document())
    assert main([]) == 0


@pytest.mark.parametrize(
    ("symbol", "location"),
    (
        ("RedirectWalker", "packages/core/src/crawlutron/transport/redirect_walker.py"),
        ("classify", "packages/safe-url/src/safe_url/address_class.py"),
    ),
)
def test_an_unbackticked_identifier_with_a_line_is_a_defect(symbol: str, location: str) -> None:
    """An unbackticked symbol with a line is an attribution, including no-underscore names."""
    assert any("citation form" in offender for offender in defects(f"{symbol} (`{location}:54`)\n"))


def test_an_unbackticked_retired_symbol_is_a_defect() -> None:
    """A retired underscored symbol without a definition or index row still reds."""
    offenders = defects("build_pinned_request (`pinned_transport.py:54`)\n")
    assert any("citation form" in offender for offender in offenders), offenders


@pytest.mark.parametrize(
    "document",
    (
        "`build_pinned_request`(`pinned_transport.py:54`)\n",
        "`build_pinned_request` (`pinned_transport.py`):54\n",
        "**`build_pinned_request`** (`pinned_transport.py:54`)\n",
        "`pinned_transport.py:54` `build_pinned_request`\n",
    ),
)
def test_a_backticked_escape_shape_is_a_defect(document: str) -> None:
    """Any backticked symbol/path pair outside the exact accepted form reds."""
    assert any("citation form" in offender for offender in defects(document)), defects(document)


@pytest.mark.parametrize(
    "document",
    (
        "`packages/core/src/crawlutron/transport/pinned_dns.py:187` build_pinned_request\n",
        "`build_pinned_request` (packages/core/src/crawlutron/transport/pinned_dns.py:187)\n",
    ),
)
def test_a_line_bearing_path_with_a_bare_token_is_a_defect(document: str) -> None:
    """A bare path beside a symbol is an attribution in either order, not a loophole."""
    assert any("citation form" in offender for offender in defects(document)), defects(document)


@pytest.mark.parametrize(
    "document",
    (
        "`packages/core/src/crawlutron/transport/pinned_dns.py:187` RedirectChain\n",
        "RedirectChain (packages/core/src/crawlutron/transport/pinned_dns.py:187)\n",
        "RedirectWalker (packages/core/src/crawlutron/transport/pinned_dns.py:187)\n",
    ),
)
def test_a_camel_case_symbol_beside_a_path_is_a_defect(document: str) -> None:
    """A bare CamelCase token is symbol-like, including a retired RedirectChain."""
    offenders = defects(document)
    assert any("citation form" in offender for offender in offenders), offenders


def test_lowercase_prose_is_not_an_attribution() -> None:
    """Lowercase prose beside a path is not a symbol citation."""
    assert defects("resolver fault (`packages/core/src/crawlutron/transport/pinned_dns.py:200-203`)\n") == []


def test_a_missing_index_fence_is_a_defect_not_a_crash(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A header without its fence is reported as a document defect, main([]) returns 1."""
    offenders = defects("## Symbol index\n")
    assert offenders, "defects must report the missing fence"
    assert any(DOC.name in offender for offender in offenders), (
        f"defects must name {DOC.name}; got {offenders}"
    )
    target = tmp_path / "architecture-ssrf.md"
    target.write_text("## Symbol index\n", encoding="utf-8")
    monkeypatch.setattr("scripts.gen_ssrf_symbol_index.DOC", target)
    rc = main([])
    assert rc == 1, f"main([]) must return 1 when fence is missing, got {rc}"


def test_main_render_refuses_headerless_valid_doc(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``main(["--render"])`` on a headerless-but-valid doc returns a named defect, not a traceback."""
    target = tmp_path / "architecture-ssrf.md"
    target.write_text("some valid doc with no symbol index header\n", encoding="utf-8")
    monkeypatch.setattr("scripts.gen_ssrf_symbol_index.DOC", target)
    captured = io.StringIO()
    old, sys.stdout = captured, captured
    try:
        rc = main(["--render"])
        output = captured.getvalue()
    finally:
        sys.stdout = old
    assert rc == 1, f"main(['--render']) must return 1 when header is missing, got {rc}"
    assert "Traceback" not in output
    assert any(DOC.name in offender for offender in output.splitlines())


def test_line_less_prose_is_not_an_attribution() -> None:
    """A bare identifier beside a path without a line is prose, not an attribution."""
    assert defects(f"Python (`{_MIDDLEWARE}`)\n") == []


def test_render_refuses_to_drop_a_cited_row(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """--render must not turn a dropped index row into a green repaired document."""
    target = tmp_path / "architecture-ssrf.md"
    target.write_text(_document(), encoding="utf-8")
    monkeypatch.setattr("scripts.gen_ssrf_symbol_index.DOC", target)
    monkeypatch.setattr(
        "scripts.gen_ssrf_symbol_index.render_index", lambda document: "| symbol | file |\n| --- | --- |\n"
    )
    assert main(["--render"]) == 1
    assert read_file_text(target) == _document()


def test_render_refuses_a_real_document_with_an_escape_shape(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real doc with an escape shape cannot be laundered into a clean render."""
    target = tmp_path / "architecture-ssrf.md"
    target.write_text(
        "RedirectChain (packages/core/src/crawlutron/transport/pinned_dns.py:187)\n\n"
        "## Symbol index\n```\n| `RedirectChain` | `pinned_dns.py` |\n```\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("scripts.gen_ssrf_symbol_index.DOC", target)
    assert main(["--render"]) == 1
    assert "| `RedirectChain` |" in read_file_text(target)


def test_render_refuses_to_repair_a_document_with_defects(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--render must not report success while leaving a doc that still reds."""
    target = tmp_path / "architecture-ssrf.md"
    target.write_text(f"`reject_hostile_origin` (`{_MIDDLEWARE}`)\n", encoding="utf-8")
    monkeypatch.setattr("scripts.gen_ssrf_symbol_index.DOC", target)
    assert main(["--render"]) == 1
    assert read_file_text(target) == f"`reject_hostile_origin` (`{_MIDDLEWARE}`)\n"


def test_the_rendered_index_marks_an_unresolved_attribution_loudly() -> None:
    """An ambiguous citation becomes a visible unresolved row, never a silent omission."""
    assert "**unresolved: credentials.py**" in render_index("`apply_credentials` (`credentials.py:49`)\n")


def test_a_stale_citation_is_flagged() -> None:
    """The bite: a symbol the named file does not define is reported by name."""
    document = "`build_pinned_request` (`pinned_transport.py:54`)\n"
    offenders = defects(document)
    assert any("build_pinned_request" in offender for offender in offenders)


def _live_line(symbol: str) -> int:
    """The line the live file really defines ``symbol`` on: a spared citation must be
    current, and a pinned number goes stale on the next edit above it."""
    source = read_file_text(REPO_ROOT / "packages/core/src/crawlutron/transport/pinned_dns.py")
    for number, line in enumerate(source.splitlines(), start=1):
        if line.startswith(f"def {symbol}("):
            return number
    raise AssertionError(f"pinned_dns.py defines no {symbol}")


def test_a_current_citation_is_spared() -> None:
    """A real symbol at its real file must not fire."""
    line = _live_line("resolve_and_pin_host")
    document = f"`resolve_and_pin_host` (`packages/core/src/crawlutron/transport/pinned_dns.py:{line}`)\n"
    assert defects(document) == []
    stale = f"`resolve_and_pin_host` (`packages/core/src/crawlutron/transport/pinned_dns.py:{line + 40}`)\n"
    assert defects(stale), "a citation 40 lines off the definition must still fire"


def test_gate_document_set_is_derived_from_live_documents() -> None:
    """Gate document set derived from _live_documents, not hand-listed."""
    docs = citation_documents()
    assert "docs/architecture-ssrf.md" in docs
    assert "docs/architecture-governance.md" in docs
    assert "docs/design/admission-library-v2.md" in docs
    from tests._workflow_documents import _live_documents

    live = _live_documents()
    assert all(doc in live for doc in docs)


def test_all_citation_documents_that_parse_are_clean() -> None:
    """Every citation document must be clean: no per-document special case and
    no document is required to stay defective."""
    for doc in citation_documents():
        off = defects(read_file_text(REPO_ROOT / doc))
        assert not off, f"citation doc {doc} must be clean: {off}"


def test_a_nonexistent_symbol_citation_in_a_live_document_reds(
    tmp_path: pathlib.Path,
) -> None:
    """Red-first: a live document citing a nonexistent symbol is named by the
    gate; the decoy lives only in tmp_path and is removed after the test."""
    target = tmp_path / "architecture-ssrf.md"
    target.write_text(
        read_file_text(REPO_ROOT / "docs/architecture-ssrf.md")
        + "`nonexistent_symbol_xyz` (`packages/core/src/crawlutron/transport/pinned_dns.py:999`)\n",
        encoding="utf-8",
    )
    offenders = defects(read_file_text(target))
    assert any("nonexistent_symbol_xyz" in offender for offender in offenders), offenders


@pytest.mark.parametrize("symbol", _SYMBOLS)
def test_the_retired_symbols_are_gone_from_the_tree(symbol: str) -> None:
    """Pin the cleanup: these three names only existed in the stale doc."""
    hits = [
        path
        for path, text in discovered_files(REPO_ROOT / "packages", "*.py", include_content=True).items()
        if symbol in text
    ]
    assert not hits, f"{symbol} reappeared in {hits}"


_HEADER = "## Symbol index"
_FENCE = "```"
_BLOCK = f"{_HEADER}\n\n{_FENCE}\n| row |\n{_FENCE}\n\ntrailing prose\n"
_BROKEN = (
    "no header at all\n",
    f"{_HEADER}\n\n{_FENCE}\n| row |\n",
    f"{_FENCE}\n| row |\n{_FENCE}\n{_HEADER}\n",
)


def test_the_bounds_door_returns_the_block_span_and_no_problem() -> None:
    """The one bounds computation both scripts share names the body span."""
    opening = _BLOCK.index(_FENCE) + len(_FENCE)
    closing = _BLOCK.index(_FENCE, opening)
    assert bounds_or_problem(_BLOCK, _HEADER, _FENCE) == ((opening, closing), None)


@pytest.mark.parametrize("document", _BROKEN)
def test_every_broken_document_returns_a_named_problem(document: str) -> None:
    """The bounds door never raises, and names the fault it found."""
    bounds, problem = bounds_or_problem(document, _HEADER, _FENCE)
    assert bounds is None and problem, (bounds, problem)


@pytest.mark.parametrize("document", _BROKEN)
def test_the_body_and_replace_doors_return_none_on_a_broken_document(document: str) -> None:
    """A caller with no block to edit gets ``None``; it never sees a ``ValueError``."""
    assert fenced_body(document, _HEADER, _FENCE) is None
    assert replace_fenced_body(document, _HEADER, _FENCE, "| new |") is None


def test_the_body_door_excludes_the_fence_lines() -> None:
    """The extracted body is the block's content, not the fence delimiters."""
    assert fenced_body(_BLOCK, _HEADER, _FENCE) == "| row |"


def test_the_replace_door_keeps_every_line_outside_the_block() -> None:
    """Replacement touches the block's body only; the header and prose survive."""
    replaced = replace_fenced_body(_BLOCK, _HEADER, _FENCE, "| new |")
    assert replaced == f"{_HEADER}\n\n{_FENCE}\n| new |\n{_FENCE}\n\ntrailing prose\n"


_CITATION_FLOORS: dict[str, int] = {
    "docs/design/admission-library-v2.md": 16,
    "docs/architecture-ssrf.md": 33,
    "docs/architecture-governance.md": 5,
}


def test_citation_floor_table_covers_exactly_citation_documents() -> None:
    """Pinned floors cover exactly citation_documents(); no doc escapes."""
    docs = citation_documents()
    assert set(_CITATION_FLOORS) == set(docs), f"floors {set(_CITATION_FLOORS)} != docs {set(docs)}"


def _below_floor(doc: str, text: str) -> int:
    """How many attributions short of the doc's pinned floor the text stands."""
    return _CITATION_FLOORS[doc] - len(citations(text))


def test_citation_document_floor_is_pinned_count() -> None:
    """Every doc keeps at least its pinned restored count; floor never moves."""
    for doc in citation_documents():
        assert _below_floor(doc, read_file_text(REPO_ROOT / doc)) <= 0, (
            f"{doc} is below its pinned floor of {_CITATION_FLOORS[doc]}"
        )


def _strip_attributions(text: str, wanted: int) -> str:
    """The text with its first ``wanted`` attributions rewritten as bare symbols."""
    kept = text
    for symbol, location, span in citations(text):
        if wanted == 0:
            break
        written = str(span[0]) if len(span) == 1 else f"{span[0]}-{span[-1]}"
        form = f"`{symbol}` (`{location}:{written}`)"
        if form not in kept:
            continue
        kept = kept.replace(form, symbol, 1)
        wanted -= 1
    assert wanted == 0, f"only stripped part of the evidence: {wanted} attribution(s) survived"
    return kept


def test_citation_floor_fires_on_partial_loss() -> None:
    """Removal down to one below the pinned floor is the loss the floor must catch.

    The floor bounds loss, never growth: an extra attribution is not a regression.
    """
    doc = "docs/design/admission-library-v2.md"
    restored = read_file_text(REPO_ROOT / doc)
    base = len(citations(restored))
    assert base >= _CITATION_FLOORS[doc], "restored document must be at or above its floor"
    stripped = _strip_attributions(restored, base - _CITATION_FLOORS[doc] + 1)
    assert _below_floor(doc, stripped) == 1, "partial loss must fall one below the floor"


def test_content_pin_matches_live_recursive_line() -> None:
    """Every pinned recursive.py line must still contain its pinned content."""
    from scripts.gen_ssrf_symbol_index import _CONTENT_PINS

    for (relative, line), pin in _CONTENT_PINS.items():
        path = REPO_ROOT / relative
        actual = read_file_text(path).splitlines()[line - 1]
        assert pin in actual, f"{relative}:{line} is {actual!r}, expected to contain {pin!r}"
