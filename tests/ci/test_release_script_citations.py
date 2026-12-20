"""Derived script citation rows for the release rehearsal spec."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.ci._release_doc_claims import (
    EMIT_ROSTER_PATH,
    REHEARSAL_SPEC,
    emit_roster_write_span,
    script_citation_offenders,
    script_citations,
)

GOOD_SOURCE = (
    "with open(github_output, 'a', encoding='utf-8') as out:\n"
    "    out.write('a')\n"
    "    out.write('b')\n"
    "    out.write('c')\n"
)


def test_live_rehearsal_spec_script_citations_match_the_tree_and_derived_span() -> None:
    """Kills mutant M-CITE-HARDCODE: the live spec must cite the AST-derived write span."""
    spec = read_file_text(REHEARSAL_SPEC)
    citations = script_citations(spec)
    assert [(item.path, item.first, item.last) for item in citations] == [(EMIT_ROSTER_PATH, 56, 58)]
    source = read_file_text(REPO_ROOT / EMIT_ROSTER_PATH)
    assert emit_roster_write_span(source) == (56, 58)
    assert script_citation_offenders(spec) == []


def test_missing_script_citation_path_is_named_exact() -> None:
    """Kills mutant: ignoring a backticked citation whose path does not exist."""
    text = "Line one.\nMissing `scripts/release/missing.py:1-2` here.\n"
    assert script_citation_offenders(text) == [
        "docs/REHEARSAL-SPEC.md:2: scripts/release/missing.py does not exist"
    ]


def test_out_of_bounds_script_citation_is_named_exact() -> None:
    """Kills mutant: accepting a citation past the end of a real file."""
    line_count = len(read_file_text(REPO_ROOT / EMIT_ROSTER_PATH).splitlines())
    text = f"See `{EMIT_ROSTER_PATH}:1-999`.\n"
    assert script_citation_offenders(text) == [
        f"docs/REHEARSAL-SPEC.md:1: {EMIT_ROSTER_PATH}:1-999 is outside the file bounds 1-{line_count}"
    ]


def test_shifted_emit_roster_span_citation_is_refused_exact() -> None:
    """Kills mutant M-CITE-SHIFT: a planted stale range off the derived span is named."""
    spec = read_file_text(REHEARSAL_SPEC)
    planted = spec.replace(f"{EMIT_ROSTER_PATH}:56-58", f"{EMIT_ROSTER_PATH}:57-59", 1)
    assert planted != spec
    citation = script_citations(planted)[0]
    assert script_citation_offenders(planted) == [
        f"docs/REHEARSAL-SPEC.md:{citation.line}: {EMIT_ROSTER_PATH}:57-59 "
        "is not the derived write span 56-58"
    ]


def test_synthetic_source_shift_proves_the_span_is_derived_not_hardcoded() -> None:
    """Kills mutant M-CITE-HARDCODE: shifting the source shifts the derived span and offenders."""
    live_source = read_file_text(REPO_ROOT / EMIT_ROSTER_PATH)
    shifted = "# synthetic leading line\n" + live_source
    shifted_span = emit_roster_write_span(shifted)
    assert shifted_span == (57, 59)
    spec = read_file_text(REHEARSAL_SPEC)
    citation = script_citations(spec)[0]
    assert script_citation_offenders(spec, derived_spans={EMIT_ROSTER_PATH: shifted_span}) == [
        f"docs/REHEARSAL-SPEC.md:{citation.line}: {EMIT_ROSTER_PATH}:56-58 "
        "is not the derived write span 57-59"
    ]


@pytest.mark.parametrize(
    ("source", "found"),
    [
        (
            "with open(github_output, 'a') as out:\n    out.write('a')\n    out.write('b')\nout.write('c')\n",
            2,
        ),
        (
            "with open('other.txt', 'a') as out:\n"
            "    out.write('a')\n"
            "    out.write('b')\n"
            "    out.write('c')\n",
            0,
        ),
        (
            "with open(github_output, 'a') as out:\n"
            "    out.write('a')\n"
            "    out.write('b')\n"
            "    out.write('c')\n"
            "    out.write('d')\n",
            4,
        ),
    ],
    ids=["write-outside-with-block", "wrong-with-target", "four-writes"],
)
def test_emit_roster_write_span_refuses_wrong_block_or_count_exact(source: str, found: int) -> None:
    """Kills mutant: hardcoding or accepting the wrong out.write block or call count."""
    with pytest.raises(ValueError) as raised:
        emit_roster_write_span(source)
    assert str(raised.value) == (
        f"{EMIT_ROSTER_PATH}: expected 3 out.write calls in the github_output with-block, found {found}"
    )


def test_valid_synthetic_with_block_span_is_derived() -> None:
    """Kills mutant: refusing a correctly shaped github_output with-block."""
    assert emit_roster_write_span(GOOD_SOURCE) == (2, 4)


def test_quiet_non_citation_backticks_are_ignored() -> None:
    """Kills mutant: treating every backticked span as a script line citation."""
    quiet = (
        "Names `scripts/release/emit_roster.py` without a line.\n"
        "Not citations: `scripts/release/emit_roster.py:abc`, `foo:12`, `a.py:1-`.\n"
        "Prose `GITHUB_OUTPUT packages=<JSON array>` and `[project.urls]`.\n"
    )
    assert script_citations(quiet) == []
    assert script_citation_offenders(quiet, root=Path(REPO_ROOT)) == []
