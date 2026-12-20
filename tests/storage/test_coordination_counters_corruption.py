"""Coordination counters refuse a corrupt persisted value by name, never 0.0.

The REAL NOT NULL ``value`` column stores int, numeric text, padded numeric text and
TRUE as REAL; text, blob and non-finite cells are refused through ``stored_number``.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from crawlutron.storage.coordination_counters import CoordinationCounters

_CORRUPT_VALUES = [
    pytest.param("not-a-number", "value is not a stored number: 'not-a-number'", id="text-garbage"),
    pytest.param("9" * 400, "value is not a finite number: inf", id="numeric-overflow-stored-real-inf"),
    pytest.param(" garbage ", "value is not a stored number: padded text ' garbage '", id="padded-text"),
    pytest.param(b"\x00\xff", "value is not a stored number: b'\\x00\\xff'", id="blob"),
    pytest.param("nan", "value is not a finite number: 'nan'", id="text-nan"),
    pytest.param(float("inf"), "value is not a finite number: inf", id="real-positive-inf"),
    pytest.param("inf", "value is not a finite number: 'inf'", id="text-positive-inf"),
    pytest.param(float("-inf"), "value is not a finite number: -inf", id="real-negative-inf"),
    pytest.param("-inf", "value is not a finite number: '-inf'", id="text-negative-inf"),
    pytest.param("TRUE", "value is not a stored number: 'TRUE'", id="text-true"),
]


def _seed(store: CoordinationCounters, name: str, value: object) -> None:
    """Write one counter row around the store, the way a corrupt writer would."""
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute("INSERT INTO coordination_counters (name, value) VALUES (?, ?)", (name, value))
        conn.commit()


@pytest.mark.parametrize(("seed", "expected_message"), _CORRUPT_VALUES)
def test_get_refuses_a_corrupt_counter_value_by_column_name(
    tmp_path: Path, seed: object, expected_message: str
) -> None:
    """Kills N1 (bare float in get: wrong refusal/silent nan) and N3 (guess 0.0)."""
    store = CoordinationCounters(tmp_path / "counters.db")
    try:
        _seed(store, "c", seed)
        with pytest.raises(ValueError) as raised:
            store.get("c")
        assert str(raised.value) == expected_message
    finally:
        store.close()


@pytest.mark.parametrize(("seed", "expected_message"), _CORRUPT_VALUES)
def test_snapshot_refuses_a_corrupt_counter_value_by_column_name(
    tmp_path: Path, seed: object, expected_message: str
) -> None:
    """Kills N2 (bare float in snapshot: wrong refusal/silent nan) and N4 (guess 0.0)."""
    store = CoordinationCounters(tmp_path / "counters.db")
    try:
        _seed(store, "c", seed)
        store.add("good", 2.0)
        with pytest.raises(ValueError) as raised:
            store.snapshot()
        assert str(raised.value) == expected_message
    finally:
        store.close()


_QUIET_VALUES = [
    pytest.param(50.0, 50.0, id="real-50.0"),
    pytest.param(999, 999.0, id="int-999-stored-real-999.0"),
    pytest.param("999.0", 999.0, id="text-999.0-stored-real-999.0"),
    pytest.param(" 3", 3.0, id="padded-3-stored-real-3.0"),
    pytest.param(True, 1.0, id="true-stored-real-1.0"),
]


@pytest.mark.parametrize(("seed", "expected"), _QUIET_VALUES)
def test_finite_stored_counter_values_keep_their_exact_reading(
    tmp_path: Path, seed: object, expected: float
) -> None:
    """Kills N5 (get zeroed) and N6 (snapshot emptied); REAL affinity stores all seeds as REAL."""
    store = CoordinationCounters(tmp_path / "counters.db")
    try:
        _seed(store, "c", seed)
        assert store.get("c") == expected
        assert store.snapshot() == {"c": expected}
    finally:
        store.close()
