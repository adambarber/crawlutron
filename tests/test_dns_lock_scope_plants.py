"""Planted AST rows pinning the DNS lock-scope guard's exact violation tuples."""

from __future__ import annotations

import ast

import pytest

from tests._dns_lock_scope import (
    _lock_constructor,
    _lock_rebindings,
    _lock_scope_offenders,
    _Violation,
)

_LOCK_SCOPE_PLANTS: tuple[tuple[str, list[tuple[_Violation, str]]], ...] = (
    (
        "_dns_pending += 1\n",
        [(_Violation.STATE, "1: _dns_pending accessed outside with _DNS_LOCK")],
    ),
    (
        "with _DNS_LOCK:\n    _DNS_EXECUTOR.submit(work)\n",
        [(_Violation.SUBMIT, "2: _DNS_EXECUTOR.submit inside with _DNS_LOCK")],
    ),
    (
        "with _DNS_LOCK:\n    future.add_done_callback(cb)\n    future.cancel()\n",
        [
            (_Violation.CALLBACK, "2: add_done_callback inside with _DNS_LOCK"),
            (_Violation.CANCEL, "3: cancel inside with _DNS_LOCK"),
        ],
    ),
    (
        "with _DNS_LOCK:\n    with other:\n        _dns_futures.add(f)\n",
        [],
    ),
    (
        "with _DNS_LOCK:\n    def f():\n        return 1\n    g = lambda: 1\n",
        [],
    ),
    (
        "_dns_futures = set()\nwith _DNS_LOCK:\n    _dns_futures.add(1)\n",
        [],
    ),
    (
        "with _DNS_LOCK as lock:\n    _dns_futures.add(1)\n",
        [],
    ),
    (
        "with _DNS_LOCK:\n    g = lambda: _dns_pending\n",
        [(_Violation.STATE, "2: _dns_pending accessed outside with _DNS_LOCK")],
    ),
    (
        "with _DNS_LOCK:\n    def f():\n        return _dns_futures\n",
        [(_Violation.STATE, "3: _dns_futures accessed outside with _DNS_LOCK")],
    ),
    (
        "x = 1\n",
        [],
    ),
    (
        "_dns_futures: set = set()\n",
        [],
    ),
    (
        "with _DNS_LOCK:\n    plain()\n",
        [],
    ),
)


@pytest.mark.parametrize(("source", "expected"), _LOCK_SCOPE_PLANTS)
def test_lock_scope_planted_shapes_are_exact(source: str, expected: list[tuple[_Violation, str]]) -> None:
    """State, submit and callback/cancel violations report exact enum/detail tuples."""
    assert _lock_scope_offenders(ast.parse(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    (
        ("x = 1\n", None),
        ("_DNS_LOCK = threading.RLock()\n", "threading.RLock"),
        ("_DNS_LOCK = threading.Lock()\n", "threading.Lock"),
        ("_DNS_LOCK = modules.threading.Lock()\n", None),
        ("_DNS_LOCK = threading.Lock\n", None),
        ("_DNS_LOCK = 5\n", None),
        ("_DNS_LOCK = make()\n", None),
        ("pass\n", None),
        ("_DNS_LOCK = threading.Lock()\n_DNS_LOCK = threading.Lock()\n", "threading.Lock"),
    ),
)
def test_lock_constructor_shapes_are_exact(source: str, expected: str | None) -> None:
    """The constructor reader distinguishes Lock, non-Lock and missing/uncallable shapes."""
    assert _lock_constructor(ast.parse(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    (
        ("_DNS_LOCK = threading.Lock()\n", [1]),
        ("_DNS_LOCK = threading.Lock()\n_DNS_LOCK = threading.Lock()\n", [1, 2]),
        ("obj._DNS_LOCK = lock\n", [1]),
        ("del _DNS_LOCK\n", [1]),
        ("x = 1\n", []),
    ),
)
def test_lock_rebindings_rows_are_exact(source: str, expected: list[int]) -> None:
    """Every bare or attribute store/delete of the lock names its exact line list."""
    assert _lock_rebindings(ast.parse(source)) == expected
