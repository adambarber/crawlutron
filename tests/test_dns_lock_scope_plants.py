"""Planted AST rows pinning the DNS lock-scope guard's exact violation tuples."""

from __future__ import annotations

import ast

import pytest

from tests._dns_lock_scope import (
    _lock_constructor,
    _lock_rebindings,
    _lock_scope_offenders,
    _module_targets,
    _Violation,
)
from tests._guard_helper_ledger import _assert_predicate_ledger, _GuardPredicate, _plant_params
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

_LOCK_SCOPE_PLANTS: tuple[tuple[str, str, list[tuple[_Violation, str]]], ...] = (
    (
        "state_outside_lock",
        "_dns_pending += 1\n",
        [(_Violation.STATE, "1: _dns_pending accessed outside with _DNS_LOCK")],
    ),
    (
        "executor_submit_under_lock",
        "with _DNS_LOCK:\n    _DNS_EXECUTOR.submit(work)\n",
        [(_Violation.SUBMIT, "2: _DNS_EXECUTOR.submit inside with _DNS_LOCK")],
    ),
    (
        "callback_cancel_under_lock",
        "with _DNS_LOCK:\n    future.add_done_callback(cb)\n    future.cancel()\n",
        [
            (_Violation.CALLBACK, "2: add_done_callback inside with _DNS_LOCK"),
            (_Violation.CANCEL, "3: cancel inside with _DNS_LOCK"),
        ],
    ),
    (
        "nested_other_with_inside_lock",
        "with _DNS_LOCK:\n    with other:\n        _dns_futures.add(f)\n",
        [],
    ),
    (
        "function_def_no_state_under_lock",
        "with _DNS_LOCK:\n    def f():\n        return 1\n    g = lambda: 1\n",
        [],
    ),
    (
        "module_state_assign_allowed",
        "_dns_futures = set()\nwith _DNS_LOCK:\n    _dns_futures.add(1)\n",
        [],
    ),
    (
        "with_alias_lock",
        "with _DNS_LOCK as lock:\n    _dns_futures.add(1)\n",
        [],
    ),
    (
        "lambda_state_body_outside_lock",
        "with _DNS_LOCK:\n    g = lambda: _dns_pending\n",
        [(_Violation.STATE, "2: _dns_pending accessed outside with _DNS_LOCK")],
    ),
    (
        "nested_function_state_body_outside_lock",
        "with _DNS_LOCK:\n    def f():\n        return _dns_futures\n",
        [(_Violation.STATE, "3: _dns_futures accessed outside with _DNS_LOCK")],
    ),
    (
        "non_state_assign_quiet",
        "x = 1\n",
        [],
    ),
    (
        "annotated_state_assign_quiet",
        "_dns_futures: set = set()\n",
        [],
    ),
    (
        "plain_call_inside_lock_quiet",
        "with _DNS_LOCK:\n    plain()\n",
        [],
    ),
    (
        "other_with_state_inside",
        "with other:\n    _dns_futures.add(1)\n",
        [(_Violation.STATE, "2: _dns_futures accessed outside with _DNS_LOCK")],
    ),
    (
        "async_function_state_under_lock",
        "with _DNS_LOCK:\n    async def f():\n        return _dns_futures\n",
        [(_Violation.STATE, "3: _dns_futures accessed outside with _DNS_LOCK")],
    ),
    (
        "other_receiver_submit_under_lock",
        "with _DNS_LOCK:\n    other.submit(work)\n",
        [],
    ),
    (
        "multi_item_with_not_lock",
        "with _DNS_LOCK, other:\n    _dns_futures.add(1)\n",
        [(_Violation.STATE, "2: _dns_futures accessed outside with _DNS_LOCK")],
    ),
    (
        "executor_other_attr_under_lock",
        "with _DNS_LOCK:\n    _DNS_EXECUTOR.other(work)\n",
        [],
    ),
    (
        "with_alias_binds_state",
        "with _DNS_LOCK as _dns_futures:\n    pass\n",
        [(_Violation.STATE, "1: _dns_futures accessed outside with _DNS_LOCK")],
    ),
    (
        "top_level_function_state_body",
        "def f():\n    return _dns_futures\n",
        [(_Violation.STATE, "2: _dns_futures accessed outside with _DNS_LOCK")],
    ),
    (
        "function_default_state_argument",
        "def f(x=_dns_pending):\n    return 1\n",
        [(_Violation.STATE, "1: _dns_pending accessed outside with _DNS_LOCK")],
    ),
    (
        "executor_submit_outside_lock_quiet",
        "_DNS_EXECUTOR.submit(work)\n",
        [],
    ),
)
_LOCK_SCOPE_ROW_NAMES = frozenset(row for row, _, _ in _LOCK_SCOPE_PLANTS)


@pytest.mark.parametrize(("source", "expected"), _plant_params(_LOCK_SCOPE_PLANTS))
def test_lock_scope_planted_shapes_are_exact(source: str, expected: list[tuple[_Violation, str]]) -> None:
    """State, submit and callback/cancel violations report exact enum/detail tuples."""
    assert _lock_scope_offenders(ast.parse(source)) == expected


_LOCK_CONSTRUCTOR_PLANTS: tuple[tuple[str, str, str | None], ...] = (
    ("unrelated_assign_quiet", "x = 1\n", None),
    ("valid_rlock", "_DNS_LOCK = threading.RLock()\n", "threading.RLock"),
    ("valid_lock", "_DNS_LOCK = threading.Lock()\n", "threading.Lock"),
    ("nested_owner_quiet", "_DNS_LOCK = modules.threading.Lock()\n", None),
    ("uncalled_attribute_quiet", "_DNS_LOCK = threading.Lock\n", None),
    ("integer_value_quiet", "_DNS_LOCK = 5\n", None),
    ("plain_call_quiet", "_DNS_LOCK = make()\n", None),
    ("top_level_pass_quiet", "pass\n", None),
    (
        "duplicate_lock_assign",
        "_DNS_LOCK = threading.Lock()\n_DNS_LOCK = threading.Lock()\n",
        "threading.Lock",
    ),
    ("target_other_quiet", "other = threading.Lock()\n", None),
    ("multi_target_quiet", "_DNS_LOCK = alias = threading.Lock()\n", None),
    ("annotated_assign_quiet", "_DNS_LOCK: object = threading.Lock()\n", None),
)
_LOCK_CONSTRUCTOR_ROW_NAMES = frozenset(row for row, _, _ in _LOCK_CONSTRUCTOR_PLANTS)


@pytest.mark.parametrize(("source", "expected"), _plant_params(_LOCK_CONSTRUCTOR_PLANTS))
def test_lock_constructor_shapes_are_exact(source: str, expected: str | None) -> None:
    """The constructor reader distinguishes Lock, non-Lock and missing/uncallable shapes."""
    assert _lock_constructor(ast.parse(source)) == expected


_LOCK_REBINDING_PLANTS: tuple[tuple[str, str, list[int]], ...] = (
    ("single_lock_binding", "_DNS_LOCK = threading.Lock()\n", [1]),
    (
        "two_lock_bindings",
        "_DNS_LOCK = threading.Lock()\n_DNS_LOCK = threading.Lock()\n",
        [1, 2],
    ),
    ("attribute_binding", "obj._DNS_LOCK = lock\n", [1]),
    ("delete_bare", "del _DNS_LOCK\n", [1]),
    ("unrelated_name_quiet", "x = 1\n", []),
    ("load_only_quiet", "with _DNS_LOCK:\n    _DNS_LOCK.add(1)\n", []),
)
_LOCK_REBINDING_ROW_NAMES = frozenset(row for row, _, _ in _LOCK_REBINDING_PLANTS)


@pytest.mark.parametrize(("source", "expected"), _plant_params(_LOCK_REBINDING_PLANTS))
def test_lock_rebindings_rows_are_exact(source: str, expected: list[int]) -> None:
    """Every bare or attribute store/delete of the lock names its exact line list."""
    assert _lock_rebindings(ast.parse(source)) == expected


_MODULE_TARGET_PLANTS: tuple[tuple[str, str, int], ...] = (
    ("assign_state_futures", "_dns_futures = set()\n", 1),
    ("assign_state_pending", "_dns_pending = 0\n", 1),
    ("annotated_state_futures", "_dns_futures: set = set()\n", 1),
    ("multi_assign_states", "_dns_futures = _dns_pending = set()\n", 2),
    ("attribute_nonstate", "obj._dns_futures = 1\n", 0),
    ("unrelated_assign", "x = 1\n", 0),
    ("annotated_nonstate", "x: int = 1\n", 0),
    ("pass_top_level", "pass\n", 0),
    ("import_top_level", "import os\n", 0),
)
_MODULE_TARGET_ROW_NAMES = frozenset(row for row, _, _ in _MODULE_TARGET_PLANTS)


@pytest.mark.parametrize(("source", "expected"), _plant_params(_MODULE_TARGET_PLANTS))
def test_module_target_rows_are_exact(source: str, expected: int) -> None:
    """Top-level state assignment targets are counted by exact Name/dump shape."""
    assert len(_module_targets(ast.parse(source))) == expected


_ROW_NAMES = (
    _LOCK_SCOPE_ROW_NAMES | _LOCK_CONSTRUCTOR_ROW_NAMES | _LOCK_REBINDING_ROW_NAMES | _MODULE_TARGET_ROW_NAMES
)

_LOCK_HELPER_FUNCTIONS = (
    "_module_targets",
    "_is_lock_with",
    "_lock_scope_offenders",
    "_lock_constructor",
    "_lock_rebindings",
)

_LOCK_HELPER_LEDGER = (
    _GuardPredicate(
        "_module_targets",
        "not isinstance(node, (ast.Assign, ast.AnnAssign))",
        ("assign_state_futures", "pass_top_level"),
    ),
    _GuardPredicate(
        "_module_targets",
        "isinstance(node, (ast.Assign, ast.AnnAssign))",
        ("assign_state_futures", "pass_top_level"),
    ),
    _GuardPredicate(
        "_module_targets",
        "isinstance(node, ast.Assign)",
        ("assign_state_futures", "annotated_state_futures"),
    ),
    _GuardPredicate(
        "_module_targets",
        "ast.dump(target) in _STATE_TARGET_DUMPS",
        ("assign_state_futures", "unrelated_assign"),
    ),
    _GuardPredicate(
        "_is_lock_with",
        "len(node.items) != 1",
        ("multi_item_with_not_lock", "executor_submit_under_lock"),
    ),
    _GuardPredicate(
        "_is_lock_with",
        "ast.dump(node.items[0].context_expr) == _LOCK_CONTEXT_DUMP",
        ("other_with_state_inside", "executor_submit_under_lock"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "isinstance(node, ast.With)",
        ("state_outside_lock", "module_state_assign_allowed"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "inside or _is_lock_with(node)",
        ("module_state_assign_allowed", "other_with_state_inside", "nested_other_with_inside_lock"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "item.optional_vars is not None",
        ("with_alias_binds_state", "executor_submit_under_lock"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))",
        (
            "state_outside_lock",
            "nested_function_state_body_outside_lock",
            "async_function_state_under_lock",
            "lambda_state_body_outside_lock",
        ),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "isinstance(node.body, list)",
        ("lambda_state_body_outside_lock", "nested_function_state_body_outside_lock"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "id(child) not in body_ids",
        ("top_level_function_state_body", "function_default_state_argument"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "isinstance(node, ast.Call) and inside",
        ("executor_submit_outside_lock_quiet", "callback_cancel_under_lock"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "isinstance(node, ast.Call)",
        ("with_alias_binds_state", "callback_cancel_under_lock"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "isinstance(func, ast.Attribute)",
        ("plain_call_inside_lock_quiet", "callback_cancel_under_lock"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "locked_call is not None",
        ("executor_submit_under_lock", "callback_cancel_under_lock"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "ast.dump(func) == _EXECUTOR_SUBMIT_DUMP",
        ("executor_submit_under_lock", "other_receiver_submit_under_lock", "executor_other_attr_under_lock"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "isinstance(node, ast.Name) and node.id in _STATE and (not inside) and (id(node) not in allowed)",
        (
            "state_outside_lock",
            "non_state_assign_quiet",
            "module_state_assign_allowed",
            "annotated_state_assign_quiet",
        ),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "isinstance(node, ast.Name)",
        ("state_outside_lock", "non_state_assign_quiet"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "node.id in _STATE",
        ("state_outside_lock", "non_state_assign_quiet"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "not inside",
        ("state_outside_lock", "module_state_assign_allowed"),
    ),
    _GuardPredicate(
        "_lock_scope_offenders",
        "id(node) not in allowed",
        ("state_outside_lock", "module_state_assign_allowed"),
    ),
    _GuardPredicate(
        "_lock_constructor",
        "not isinstance(node, ast.Assign)",
        ("valid_lock", "top_level_pass_quiet"),
    ),
    _GuardPredicate(
        "_lock_constructor",
        "isinstance(node, ast.Assign)",
        ("valid_lock", "top_level_pass_quiet"),
    ),
    _GuardPredicate(
        "_lock_constructor",
        "len(node.targets) != 1 or ast.dump(node.targets[0]) != _LOCK_TARGET_DUMP",
        ("valid_lock", "target_other_quiet", "multi_target_quiet"),
    ),
    _GuardPredicate(
        "_lock_constructor",
        "len(node.targets) != 1",
        ("valid_lock", "multi_target_quiet"),
    ),
    _GuardPredicate(
        "_lock_constructor",
        "ast.dump(node.targets[0]) != _LOCK_TARGET_DUMP",
        ("valid_lock", "target_other_quiet"),
    ),
    _GuardPredicate(
        "_lock_constructor",
        "not isinstance(value, ast.Call)",
        ("valid_lock", "integer_value_quiet"),
    ),
    _GuardPredicate(
        "_lock_constructor",
        "isinstance(value, ast.Call)",
        ("valid_lock", "integer_value_quiet"),
    ),
    _GuardPredicate(
        "_lock_constructor",
        "not isinstance(func, ast.Attribute)",
        ("valid_lock", "plain_call_quiet"),
    ),
    _GuardPredicate(
        "_lock_constructor",
        "isinstance(func, ast.Attribute)",
        ("valid_lock", "plain_call_quiet"),
    ),
    _GuardPredicate(
        "_lock_constructor",
        "not isinstance(owner, ast.Name)",
        ("valid_lock", "nested_owner_quiet"),
    ),
    _GuardPredicate(
        "_lock_constructor",
        "isinstance(owner, ast.Name)",
        ("valid_lock", "nested_owner_quiet"),
    ),
    _GuardPredicate(
        "_lock_rebindings",
        "not isinstance(node, (ast.Name, ast.Attribute))",
        ("single_lock_binding", "attribute_binding", "unrelated_name_quiet"),
    ),
    _GuardPredicate(
        "_lock_rebindings",
        "isinstance(node, (ast.Name, ast.Attribute))",
        ("single_lock_binding", "attribute_binding", "unrelated_name_quiet"),
    ),
    _GuardPredicate(
        "_lock_rebindings",
        "not isinstance(node.ctx, (ast.Store, ast.Del))",
        ("single_lock_binding", "delete_bare", "load_only_quiet"),
    ),
    _GuardPredicate(
        "_lock_rebindings",
        "isinstance(node.ctx, (ast.Store, ast.Del))",
        ("single_lock_binding", "delete_bare", "load_only_quiet"),
    ),
    _GuardPredicate(
        "_lock_rebindings",
        "isinstance(node, ast.Name)",
        ("single_lock_binding", "attribute_binding"),
    ),
    _GuardPredicate(
        "_lock_rebindings",
        "name == _LOCK_NAME",
        ("single_lock_binding", "unrelated_name_quiet"),
    ),
)


def test_lock_helper_predicates_map_to_named_killing_rows() -> None:
    """Every lock-helper predicate site maps to named plant rows that kill it."""
    source = read_file_text(REPO_ROOT / "tests" / "_dns_lock_scope.py")
    _assert_predicate_ledger(source, _LOCK_HELPER_FUNCTIONS, _LOCK_HELPER_LEDGER, _ROW_NAMES)


def test_predicate_ledger_refuses_missing_helpers_drift_and_unknown_rows() -> None:
    """The ledger self-check fails loud on missing helpers, duplicate/stale entries and unknown rows."""
    branching = (
        "def helper(x):\n    while x:\n        if x > 1:\n            return x\n"
        "    return x == 2 if x else False\n"
    )
    simple = "def helper(x):\n    return x > 1\n"
    with pytest.raises(AssertionError, match="missing helper functions"):
        _assert_predicate_ledger(branching, ("absent",), (), frozenset())
    with pytest.raises(AssertionError, match="duplicate predicate ledger entries"):
        _assert_predicate_ledger(
            simple,
            ("helper",),
            (
                _GuardPredicate("helper", "x > 1", ("row",)),
                _GuardPredicate("helper", "x > 1", ("row",)),
            ),
            frozenset({"row"}),
        )
    with pytest.raises(AssertionError, match="predicate ledger drift"):
        _assert_predicate_ledger(simple, ("helper",), (), frozenset())
    with pytest.raises(AssertionError, match="predicate ledger drift"):
        _assert_predicate_ledger(
            simple,
            ("helper",),
            (
                _GuardPredicate("helper", "x > 1", ("row",)),
                _GuardPredicate("helper", "x < 1", ("row",)),
            ),
            frozenset({"row"}),
        )
    with pytest.raises(AssertionError, match="maps no killing row"):
        _assert_predicate_ledger(simple, ("helper",), (_GuardPredicate("helper", "x > 1", ()),), frozenset())
    with pytest.raises(AssertionError, match="names unknown rows"):
        _assert_predicate_ledger(
            simple,
            ("helper",),
            (_GuardPredicate("helper", "x > 1", ("ghost",)),),
            frozenset({"row"}),
        )
