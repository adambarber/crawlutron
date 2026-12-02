"""Every symbol architecture-ssrf.md attributes to a file must exist there.

The doc cited `build_pinned_request`, `RedirectChain` and `_CREDENTIAL_HEADERS`
long after they were deleted.
"""

from __future__ import annotations

import pathlib

import pytest

from scripts.gen_ssrf_symbol_index import DOC, defects, index_block, render_index
from tests._walk_primitives import discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT

_SYMBOLS = ("build_pinned_request", "RedirectChain", "_CREDENTIAL_HEADERS")


def _document() -> str:
    """The live doc text."""
    return read_file_text(DOC)


def test_every_cited_symbol_exists_in_the_file_it_names() -> None:
    """The gate reds on a citation of a symbol the named module no longer defines."""
    offenders = defects(_document())
    assert not offenders, "architecture-ssrf.md cites symbols that no longer exist:\n" + "\n".join(offenders)


def test_the_symbol_index_block_matches_the_citations() -> None:
    """The index is regenerated from the doc's own attributions, never hand-kept."""
    assert index_block(_document()) == render_index(_document()), (
        "the symbol index drifted from the doc's citations; run "
        "`.venv/bin/python -m scripts.gen_ssrf_symbol_index` style regeneration"
    )


def test_the_index_is_not_empty() -> None:
    """A doc with no attributions would pass vacuously; the index must carry rows."""
    rows = index_block(_document()).splitlines()
    assert len(rows) > 10, f"the symbol index has {len(rows)} row(s); re-ground it in the doc"


def test_a_stale_citation_is_flagged(tmp_path: pathlib.Path) -> None:
    """The bite: a symbol the named file does not define is reported by name."""
    document = "`build_pinned_request` (`pinned_transport.py:54`)\n"
    offenders = defects(document)
    assert any("build_pinned_request" in offender for offender in offenders)


def test_a_current_citation_is_spared() -> None:
    """The clean half: a real symbol at its real file must not fire."""
    document = "`resolve_and_pin_host` (`pinned_dns.py:186`)\n"
    assert defects(document) == []


@pytest.mark.parametrize("symbol", _SYMBOLS)
def test_the_retired_symbols_are_gone_from_the_tree(symbol: str) -> None:
    """Pin the cleanup: these three names only existed in the stale doc."""
    hits = [
        path
        for path, text in discovered_files(REPO_ROOT / "packages", "*.py", include_content=True).items()
        if symbol in text
    ]
    assert not hits, f"{symbol} reappeared in {hits}"
