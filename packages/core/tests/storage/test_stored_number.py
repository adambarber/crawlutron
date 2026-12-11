"""The one door for an untyped SQLite scalar column: a number or a refusal naming it.

The matrix is the failure contract: every corrupt shape reds by column name, every
finite numeric value keeps its historical reading (int() truncation included).
"""

from __future__ import annotations

import pytest

from crawlutron.storage.safe_db import stored_number


class TestACorruptCellIsRefused:
    @pytest.mark.parametrize(
        "value",
        ["nan", "inf", "-inf", b"\x00\xff", " 3", True, False, None],
        ids=["nan-text", "inf-text", "neg-inf-text", "blob", "padded-text", "true", "false", "none"],
    )
    def test_every_corrupt_shape_reds_by_column_name(self, value: object) -> None:
        with pytest.raises(ValueError, match="window_started"):
            stored_number(value, "window_started", float)

    def test_the_refusal_names_the_column_it_was_given(self) -> None:
        """A decoy column proves the name is interpolated, not a hardcoded string."""
        with pytest.raises(ValueError, match="no_such_column"):
            stored_number(b"", "no_such_column", float)

    def test_a_crash_is_not_the_refusal(self) -> None:
        """The refusal is a ValueError; the old blob path raised TypeError."""
        with pytest.raises(ValueError):
            stored_number(b"\x00\xff", "count", int)

    def test_an_integer_beyond_float_range_is_the_named_refusal(self) -> None:
        """math.isfinite(10**400) raises OverflowError: the guard must wrap the check."""
        with pytest.raises(ValueError, match="count is not a finite number"):
            stored_number("9" * 400, "count", int)


class TestAFiniteCellReadsAsItsNumber:
    @pytest.mark.parametrize(
        ("value", "kind", "expected"),
        [
            ("12.5", float, 12.5),
            (3, float, 3.0),
            (3, int, 3),
            ("42", int, 42),
            # count is INTEGER-valued: int() has always truncated a stored float,
            # and a spent count is never widened past what the row records.
            (12.5, int, 12),
        ],
        ids=["real-text", "int-as-real", "int", "int-text", "fractional-count-truncates"],
    )
    def test_a_finite_value_keeps_its_historical_reading(self, value, kind, expected) -> None:
        assert stored_number(value, "count", kind) == expected
