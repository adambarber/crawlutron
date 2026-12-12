"""One exemption door: a row that names no literal path segment, or an empty
substring, exempts everything, so both are refused rather than silently matching."""

from __future__ import annotations

import pytest

from tests.invariants import test_moved_module_string_drift as drift
from tests.invariants import test_no_weighted_admission_survivors as survivors
from utils.paths import WHOLE_FILE, is_exempt


def _justification(index: int) -> str:
    return f"reason {index}"


@pytest.mark.parametrize(
    "pattern",
    ["**", "*", "*.py"],
)
def test_a_pattern_with_no_literal_segment_is_refused(pattern: str) -> None:
    """``**``, ``*`` and ``*.py`` match the whole tree; a row must name a segment."""
    rows = ((pattern, "anything", _justification(0)),)
    with pytest.raises(ValueError, match="no literal path segment"):
        is_exempt("tests/one.py", "anything", rows)


@pytest.mark.parametrize("pattern", ["**", "x.py", "tests/*"])
def test_an_empty_allowed_substring_is_refused(pattern: str) -> None:
    """``"" in value`` is always true, so an empty row would exempt the whole file."""
    rows = ((pattern, "", _justification(0)),)
    with pytest.raises(ValueError, match="empty allowed substring"):
        is_exempt("tests/one.py", "anything", rows)


def test_a_whole_file_row_exempts_the_file_and_nothing_else() -> None:
    """``WHOLE_FILE`` is the stated spelling; it still honours its own path pattern."""
    rows = (("tests/one.py", WHOLE_FILE, "one file's ledger"),)
    assert is_exempt("tests/one.py", "any value at all", rows) == "one file's ledger"
    assert is_exempt("tests/two.py", "any value at all", rows) is None


def test_a_row_with_an_empty_justification_is_refused() -> None:
    """Kills the missing-truthiness mutant: ``''`` reads as "not exempt" at both call
    sites, so an unjustified row would silently exempt nothing."""
    rows = (("tests/one.py", WHOLE_FILE, ""),)
    with pytest.raises(ValueError, match="empty justification"):
        is_exempt("tests/one.py", "anything", rows)


def test_no_matching_row_returns_none_and_a_match_returns_its_justification() -> None:
    """False is the only non-exempt answer; a match carries the reason, never a bare True."""
    rows = (("tests/one.py", "ledger", "the ledger row"),)
    assert is_exempt("tests/one.py", "the ledger table", rows) == "the ledger row"
    assert is_exempt("tests/one.py", "unrelated value", rows) is None
    assert is_exempt("tests/two.py", "the ledger table", rows) is None


def test_the_real_drift_tables_are_quiet_at_their_own_rows() -> None:
    """QUIET half: every shipped row matches its value, so the refusals admit real rows."""
    for table in (drift.EXEMPTIONS, survivors.EXEMPTIONS):
        for pattern, allowed, justification in table:
            value = "crawlutron" if allowed is WHOLE_FILE else allowed
            assert is_exempt(pattern, value, table) == justification


def test_the_survivors_whole_file_row_is_the_stated_spelling() -> None:
    """The empty substring became ``WHOLE_FILE``: the table says what the row means."""
    own = "tests/invariants/test_no_weighted_admission_survivors.py"
    rows = tuple(row for row in survivors.EXEMPTIONS if row[0] == own)
    assert [row[1] for row in rows] == [WHOLE_FILE]
    assert is_exempt(own, "the retired pressure knob", survivors.EXEMPTIONS)
