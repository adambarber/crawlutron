"""The placement gate: one ledger row per tracked markdown document, or a red naming the path.

Every row here plants a real document in a real scratch repository, because the gate's input
is the git index and a monkeypatched listing would prove nothing about the door it uses.
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable

import pytest

from scripts.site import placement
from scripts.walk_primitives import clear_discovery_cache, discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.release._scratch_repo import commit, stand_up, write
from utils import site_model


def _raw_ledger(root: pathlib.Path, body: str) -> pathlib.Path:
    """A ledger whose summary is deliberately left un-derived, so a row can be planted as typed."""
    path = root / placement.LEDGER
    preamble = "\n".join((*placement.HEADER, f"# {placement.DECLARATION}", "# pending"))
    write(path, preamble + "\n\n" + body)
    return path


def ledger(root: pathlib.Path, *rows: tuple[str, str], derived: bool = True) -> pathlib.Path:
    """Write a ledger whose rows are ``(path, status)`` pairs and whose summary is derived."""
    body = "".join(f'[[document]]\npath = "{path}"\nstatus = "{status}"\n\n' for path, status in rows)
    path = root / placement.LEDGER
    write(path, "\n".join((*placement.HEADER, f"# {placement.DECLARATION}", "# pending")) + "\n\n" + body)
    if derived:
        write(path, placement.render(root))
    return path


@pytest.fixture
def scratch(tmp_path: pathlib.Path) -> pathlib.Path:
    """A committed scratch repository whose ledger classifies one published document."""
    stand_up(tmp_path)
    write(tmp_path / "README.md", "# A scratch repository\n")
    commit(tmp_path, "readme")
    ledger(tmp_path, ("README.md", "published"))
    return tmp_path


def test_the_live_tree_has_one_row_for_every_document() -> None:
    """The control row: the real tree is classified, so the refusals below are real refusals."""
    assert placement.placement_offenders(REPO_ROOT) == []


def test_a_malformed_ledger_prints_its_verdict_instead_of_a_traceback(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--render`` must reach the refusal arm: a traceback is not a verdict a hook can read."""
    body = '[[document]]\npath = "kept"\nstatus = "published"\n\n[[document]]\nbroken\n'
    ledger_path = tmp_path / placement.LEDGER
    write(ledger_path, body)
    assert placement.main(["--render"], ledger_path) == 2
    printed = capsys.readouterr().out
    assert placement.LEDGER in printed
    assert site_model.MALFORMED in printed, printed


def test_a_missing_ledger_is_refused_with_a_named_verdict(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--render`` on a deleted ledger exits 2 with its verdict, never a traceback."""
    missing = tmp_path / placement.LEDGER
    assert placement.main(["--render"], missing) == 2
    printed = capsys.readouterr().out
    assert placement.LEDGER in printed
    assert placement.MISSING_LEDGER in printed
    assert "Traceback" not in printed


def test_the_ledger_rows_are_exactly_the_tracked_documents() -> None:
    """The header's claim, measured as set equality rather than trusted as prose."""
    declared = {row["path"] for row in placement.rows(REPO_ROOT)}
    assert declared == set(placement.tracked_documents(REPO_ROOT))


def test_there_is_no_build_output_exclusion_to_hide_behind() -> None:
    """No prefix is filtered out of the document census; the gate reads the whole tracked set."""
    assert not hasattr(placement, "BUILD_ROOT")
    walked = sorted(path.relative_to(REPO_ROOT).as_posix() for path in discovered_files(REPO_ROOT, "*.md"))
    assert placement.tracked_documents(REPO_ROOT) == tuple(walked)


def test_a_new_document_without_a_row_is_unclassified(scratch: pathlib.Path) -> None:
    """A document nobody classified is named, with its path, as unclassified."""
    write(scratch / "docs/notes.md", "# Notes\n")
    stand_up(scratch)
    clear_discovery_cache()
    offenders = placement.placement_offenders(scratch)
    assert any("docs/notes.md" in line and placement.UNCLASSIFIED in line for line in offenders), offenders


def test_a_document_under_a_render_root_is_unclassified_too(scratch: pathlib.Path) -> None:
    """`docs/site/` holds no exemption: a page there with no row is named like any other."""
    write(scratch / "docs/site/zz_rendered.md", "# A page nothing classifies\n")
    stand_up(scratch)
    clear_discovery_cache()
    offenders = placement.placement_offenders(scratch)
    assert any("docs/site/zz_rendered.md" in line and placement.UNCLASSIFIED in line for line in offenders), (
        offenders
    )


def test_a_row_whose_document_is_gone_is_a_red(scratch: pathlib.Path) -> None:
    """A ledger row outliving its document would classify a file a reader cannot open."""
    ledger(scratch, ("README.md", "published"), ("docs/vanished.md", "internal"))
    stand_up(scratch)
    clear_discovery_cache()
    offenders = placement.placement_offenders(scratch)
    assert any("docs/vanished.md" in line and placement.DRIFT_VERDICT in line for line in offenders), (
        offenders
    )


def test_a_summary_line_that_disagrees_with_the_tree_is_a_red(scratch: pathlib.Path) -> None:
    """The count sentence is derived, so a hand-typed figure reds instead of reassuring."""
    path = scratch / placement.LEDGER
    text = read_file_text(path)
    stale = text.replace(
        next(line for line in text.splitlines() if line.startswith(f"# {1} tracked")),
        "# 99 tracked markdown documents: 99 published, 0 internal.",
    )
    assert stale != text, "the fixture's summary line changed shape; re-derive this row"
    write(path, stale)
    offenders = placement.placement_offenders(scratch)
    assert any(placement.STALE_COUNT in line for line in offenders), offenders


def test_render_repairs_the_summary_and_leaves_every_row_alone(scratch: pathlib.Path) -> None:
    """``--render`` rewrites the derived text only: the hand-maintained rows survive byte for byte."""
    path = scratch / placement.LEDGER
    live = read_file_text(path)
    stale = live.replace(
        placement.summary_line(scratch), "# 99 tracked markdown documents: 99 published, 0 internal."
    )
    assert stale != live, "the fixture's summary line changed shape; re-derive this row"
    write(path, stale)
    assert placement.main(["--render"], document=path) == 0
    assert read_file_text(path) == live


def test_a_document_cannot_be_classified_twice(scratch: pathlib.Path) -> None:
    """Two rows for one document is a contradiction the gate names rather than tolerates."""
    ledger(scratch, ("README.md", "published"), ("README.md", "internal"))
    stand_up(scratch)
    clear_discovery_cache()
    offenders = placement.placement_offenders(scratch)
    assert any(placement.DUPLICATE_ROW in line for line in offenders), offenders


LEDGER_REFUSALS = (
    (
        "a status outside the vocabulary",
        lambda path: ledger(path, ("README.md", "maybe"), derived=False),
        placement.UNKNOWN_STATUS,
    ),
    (
        "a misspelled row key",
        lambda path: _raw_ledger(
            path,
            '[[document]]\npath = "README.md"\nstatus = "published"\nowener = "typo"\n',
        ),
        placement.UNKNOWN_FIELD,
    ),
    (
        "a bare string where a row belongs",
        lambda path: _raw_ledger(path, 'document = ["README.md"]\n'),
        placement.MALFORMED_ROW,
    ),
    ("a ledger with no rows", lambda path: _raw_ledger(path, ""), placement.EMPTY_LEDGER),
)


@pytest.mark.parametrize(
    ("plant", "verdict"),
    [(plant, verdict) for _id, plant, verdict in LEDGER_REFUSALS],
    ids=[_id for _id, _plant, _verdict in LEDGER_REFUSALS],
)
def test_the_ledger_refuses_what_it_cannot_read(
    scratch: pathlib.Path, plant: Callable[[pathlib.Path], object], verdict: str
) -> None:
    """A ledger the gate cannot read is refused by its own verdict, never read as an empty set."""
    plant(scratch)
    stand_up(scratch)
    with pytest.raises(placement.LedgerRefusal) as refused:
        placement.placement_offenders(scratch)
    assert refused.value.verdict == verdict


def test_the_gate_says_how_to_classify(tmp_path: pathlib.Path) -> None:
    """The refusal carries its remedy: the ledger path and the two statuses a row may use."""
    stand_up(tmp_path)
    write(tmp_path / "README.md", "# A scratch repository\n")
    write(tmp_path / "docs/guide.md", "# A guide\n")
    stand_up(tmp_path)
    ledger(tmp_path, ("docs/guide.md", "published"))
    offenders = placement.placement_offenders(tmp_path)
    assert offenders and all(placement.LEDGER in line for line in offenders), offenders
    assert any("README.md" in line and placement.UNCLASSIFIED in line for line in offenders), offenders
    assert "published" in offenders[0] and "internal" in offenders[0]
