"""The placement gate: one ledger row per tracked markdown document, or a red naming the path.

Every row here plants a real document in a real scratch repository, because the gate's input
is the git index and a monkeypatched listing would prove nothing about the door it uses.
"""

from __future__ import annotations

import pathlib

import pytest

from scripts.site import placement
from tests.chokepoint_paths import REPO_ROOT
from tests.release._scratch_repo import stand_up, write

LEDGER_HEADER = "# The documentation retirement ledger.\n"


def ledger(root: pathlib.Path, *rows: tuple[str, str]) -> pathlib.Path:
    """Write a ledger with one ``[[document]]`` row per ``(path, status)`` pair."""
    body = "\n".join(f'[[document]]\npath = "{path}"\nstatus = "{status}"\n' for path, status in rows)
    path = root / placement.LEDGER
    write(path, LEDGER_HEADER + body)
    return path


@pytest.fixture
def scratch(tmp_path: pathlib.Path) -> pathlib.Path:
    """A committed scratch repository whose ledger classifies one published document."""
    stand_up(tmp_path)
    write(tmp_path / "README.md", "# A scratch repository\n")
    ledger(tmp_path, ("README.md", "published"))
    return tmp_path


def test_the_live_tree_has_one_row_for_every_document() -> None:
    """The control row: the real tree is classified, so the refusals below are real refusals."""
    assert placement.placement_offenders(REPO_ROOT) == []


def test_a_new_document_without_a_row_is_unclassified(scratch: pathlib.Path) -> None:
    """A document nobody classified is named, with its path, as unclassified."""
    write(scratch / "docs/notes.md", "# Notes\n")
    stand_up(scratch)
    offenders = placement.placement_offenders(scratch)
    assert any("docs/notes.md" in line and placement.UNCLASSIFIED in line for line in offenders), offenders


def test_a_row_whose_document_is_gone_is_a_red(scratch: pathlib.Path) -> None:
    """A ledger row outliving its document would classify a file a reader cannot open."""
    ledger(scratch, ("README.md", "published"), ("docs/vanished.md", "internal"))
    stand_up(scratch)
    offenders = placement.placement_offenders(scratch)
    assert any("docs/vanished.md" in line and placement.DRIFT_VERDICT in line for line in offenders), (
        offenders
    )


def test_the_build_output_root_is_never_classified(scratch: pathlib.Path) -> None:
    """``docs/site/`` is rendered output, so a page there needs no ledger row."""
    write(scratch / "docs/site/index.md", "# Rendered\n")
    stand_up(scratch)
    assert placement.placement_offenders(scratch) == []


def test_a_document_cannot_be_classified_twice(scratch: pathlib.Path) -> None:
    """Two rows for one document is a contradiction the gate names rather than tolerates."""
    ledger(scratch, ("README.md", "published"), ("README.md", "internal"))
    stand_up(scratch)
    offenders = placement.placement_offenders(scratch)
    assert any(placement.DUPLICATE_ROW in line for line in offenders), offenders


def test_a_row_with_an_unknown_status_is_refused(scratch: pathlib.Path) -> None:
    """A status outside the vocabulary cannot be read as either published or internal."""
    ledger(scratch, ("README.md", "maybe"))
    stand_up(scratch)
    with pytest.raises(placement.LedgerRefusal) as refused:
        placement.placement_offenders(scratch)
    assert refused.value.verdict == placement.UNKNOWN_STATUS


def test_a_row_with_an_unknown_key_is_refused(scratch: pathlib.Path) -> None:
    """A misspelled ledger key would silently classify nothing, so it is refused."""
    write(
        scratch / placement.LEDGER,
        LEDGER_HEADER + '[[document]]\npath = "README.md"\nstatus = "published"\nowener = "typo"\n',
    )
    stand_up(scratch)
    with pytest.raises(placement.LedgerRefusal) as refused:
        placement.placement_offenders(scratch)
    assert refused.value.verdict == placement.UNKNOWN_FIELD


def test_an_empty_ledger_is_refused(scratch: pathlib.Path) -> None:
    """A ledger with no rows classifies nothing, which is a refusal rather than a green."""
    write(scratch / placement.LEDGER, LEDGER_HEADER)
    stand_up(scratch)
    with pytest.raises(placement.LedgerRefusal) as refused:
        placement.placement_offenders(scratch)
    assert refused.value.verdict == placement.EMPTY_LEDGER


def test_the_gate_says_how_to_classify(tmp_path: pathlib.Path) -> None:
    """The refusal carries its remedy: the ledger path and the two statuses a row may use."""
    stand_up(tmp_path)
    write(tmp_path / "README.md", "# A scratch repository\n")
    write(tmp_path / "docs/guide.md", "# A guide\n")
    ledger(tmp_path, ("docs/guide.md", "published"))
    stand_up(tmp_path)
    offenders = placement.placement_offenders(tmp_path)
    assert offenders and all(placement.LEDGER in line for line in offenders), offenders
    assert any("README.md" in line and placement.UNCLASSIFIED in line for line in offenders), offenders
    assert "published" in offenders[0] and "internal" in offenders[0]
