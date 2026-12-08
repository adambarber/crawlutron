"""The ``--render`` repair must refuse to drop an index row the document still cites.

``main`` compares the existing index rows to the re-rendered ones and keeps a row when
its symbol survives anywhere in the body, so a row cited only in prose is still cited.
"""

from __future__ import annotations

import pathlib

import pytest

from scripts.gen_ssrf_symbol_index import main
from tests._walk_primitives import read_file_text

#: Two index rows: one cited only in prose, one cited nowhere; a re-render drops both.
PROSE_CITED_INDEX_DOC = (
    "## Symbol index\n\n"
    "```\n"
    "| symbol | file |\n"
    "| --- | --- |\n"
    "| `ghost_symbol` | `ghost.py` |\n"
    "| `stale_symbol` | `stale.py` |\n"
    "```\n\n"
    "The `ghost_symbol` helper is described in prose.\n"
)

#: The same rows with no prose citation: dropping them loses nothing.
_UNCITED_ROW_DOC = PROSE_CITED_INDEX_DOC.replace("The `ghost_symbol` helper is described in prose.\n", "")


def _target(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, text: str) -> pathlib.Path:
    """Write ``text`` as the SSRF document and point the module's default at it."""
    target = tmp_path / "architecture-ssrf.md"
    target.write_text(text, encoding="utf-8")
    monkeypatch.setattr("scripts.gen_ssrf_symbol_index.DOC", target)
    return target


def test_render_refuses_a_row_drop_that_the_document_cites_in_prose(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prose-cited row is still cited: ``--render`` prints the loss and touches nothing."""
    target = _target(tmp_path, monkeypatch, PROSE_CITED_INDEX_DOC)
    signature = target.stat().st_mtime_ns
    assert main(["--render"]) == 1
    assert read_file_text(target) == PROSE_CITED_INDEX_DOC
    assert target.stat().st_mtime_ns == signature, "a refused render rewrote the document"


def test_the_row_drop_refusal_names_the_prose_cited_row_and_nothing_else(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The refusal is a pinned literal naming the cited row only, never the uncited one."""
    _target(tmp_path, monkeypatch, PROSE_CITED_INDEX_DOC)
    assert main(["--render"]) == 1
    assert capsys.readouterr().out.strip() == "render would drop cited index rows: ['ghost_symbol']"


def test_an_uncited_index_row_is_dropped_without_a_refusal(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An uncited row is stale, not lost: the render removes it and reports success."""
    target = _target(tmp_path, monkeypatch, _UNCITED_ROW_DOC)
    assert main(["--render"]) == 0
    written = read_file_text(target)
    assert "| `ghost_symbol` |" not in written, "the stale row survived the render"
    assert "| `stale_symbol` |" not in written, "the stale row survived the render"
