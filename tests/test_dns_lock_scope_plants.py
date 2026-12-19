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

_LOCK_SCOPE_PLANTS = [
    pytest.param(
        "_dns_pending += 1\n",
        [(_Violation.STATE, "1: _dns_pending accessed outside with _DNS_LOCK")],
        id="state_outside_lock",
    ),
    pytest.param(
        "with _DNS_LOCK:\n    _DNS_EXECUTOR.submit(work)\n",
        [(_Violation.SUBMIT, "2: _DNS_EXECUTOR.submit inside with _DNS_LOCK")],
        id="executor_submit_under_lock",
    ),
    pytest.param(
        "with _DNS_LOCK:\n    future.add_done_callback(cb)\n    future.cancel()\n",
        [
            (_Violation.CALLBACK, "2: add_done_callback inside with _DNS_LOCK"),
            (_Violation.CANCEL, "3: cancel inside with _DNS_LOCK"),
        ],
        id="callback_cancel_under_lock",
    ),
    pytest.param(
        "with _DNS_LOCK:\n    with other:\n        _dns_futures.add(f)\n",
        [],
        id="nested_other_with_inside_lock",
    ),
    pytest.param(
        "with _DNS_LOCK:\n    def f():\n        return 1\n    g = lambda: 1\n",
        [],
        id="function_def_no_state_under_lock",
    ),
    pytest.param(
        "_dns_futures = set()\nwith _DNS_LOCK:\n    _dns_futures.add(1)\n",
        [],
        id="module_state_assign_allowed",
    ),
    pytest.param(
        "with _DNS_LOCK as lock:\n    _dns_futures.add(1)\n",
        [],
        id="with_alias_lock",
    ),
    pytest.param(
        "with _DNS_LOCK:\n    g = lambda: _dns_pending\n",
        [(_Violation.STATE, "2: _dns_pending accessed outside with _DNS_LOCK")],
        id="lambda_state_body_outside_lock",
    ),
    pytest.param(
        "with _DNS_LOCK:\n    def f():\n        return _dns_futures\n",
        [(_Violation.STATE, "3: _dns_futures accessed outside with _DNS_LOCK")],
        id="nested_function_state_body_outside_lock",
    ),
    pytest.param("x = 1\n", [], id="non_state_assign_quiet"),
    pytest.param("_dns_futures: set = set()\n", [], id="annotated_state_assign_quiet"),
    pytest.param("with _DNS_LOCK:\n    plain()\n", [], id="plain_call_inside_lock_quiet"),
    pytest.param(
        "with other:\n    _dns_futures.add(1)\n",
        [(_Violation.STATE, "2: _dns_futures accessed outside with _DNS_LOCK")],
        id="other_with_state_inside",
    ),
    pytest.param(
        "with _DNS_LOCK:\n    async def f():\n        return _dns_futures\n",
        [(_Violation.STATE, "3: _dns_futures accessed outside with _DNS_LOCK")],
        id="async_function_state_under_lock",
    ),
    pytest.param("with _DNS_LOCK:\n    other.submit(work)\n", [], id="other_receiver_submit_under_lock"),
    pytest.param(
        "with _DNS_LOCK, other:\n    _dns_futures.add(1)\n",
        [(_Violation.STATE, "2: _dns_futures accessed outside with _DNS_LOCK")],
        id="multi_item_with_not_lock",
    ),
    pytest.param(
        "with _DNS_LOCK:\n    _DNS_EXECUTOR.other(work)\n",
        [],
        id="executor_other_attr_under_lock",
    ),
    pytest.param(
        "with _DNS_LOCK as _dns_futures:\n    pass\n",
        [(_Violation.STATE, "1: _dns_futures accessed outside with _DNS_LOCK")],
        id="with_alias_binds_state",
    ),
    pytest.param(
        "def f():\n    return _dns_futures\n",
        [(_Violation.STATE, "2: _dns_futures accessed outside with _DNS_LOCK")],
        id="top_level_function_state_body",
    ),
    pytest.param(
        "def f(x=_dns_pending):\n    return 1\n",
        [(_Violation.STATE, "1: _dns_pending accessed outside with _DNS_LOCK")],
        id="function_default_state_argument",
    ),
    pytest.param("_DNS_EXECUTOR.submit(work)\n", [], id="executor_submit_outside_lock_quiet"),
]
_LOCK_SCOPE_PLANT_IDS = (
    "state_outside_lock",
    "executor_submit_under_lock",
    "callback_cancel_under_lock",
    "nested_other_with_inside_lock",
    "function_def_no_state_under_lock",
    "module_state_assign_allowed",
    "with_alias_lock",
    "lambda_state_body_outside_lock",
    "nested_function_state_body_outside_lock",
    "non_state_assign_quiet",
    "annotated_state_assign_quiet",
    "plain_call_inside_lock_quiet",
    "other_with_state_inside",
    "async_function_state_under_lock",
    "other_receiver_submit_under_lock",
    "multi_item_with_not_lock",
    "executor_other_attr_under_lock",
    "with_alias_binds_state",
    "top_level_function_state_body",
    "function_default_state_argument",
    "executor_submit_outside_lock_quiet",
)


@pytest.mark.parametrize(("source", "expected"), _LOCK_SCOPE_PLANTS)
def test_lock_scope_planted_shapes_are_exact(source: str, expected: list[tuple[_Violation, str]]) -> None:
    """State, submit and callback/cancel violations report exact enum/detail tuples."""
    assert _lock_scope_offenders(ast.parse(source)) == expected


def test_lock_scope_plant_table_is_complete() -> None:
    """Every named scope plant row stays present so none can silently disappear."""
    assert len(_LOCK_SCOPE_PLANTS) == 21
    assert tuple(str(param.id) for param in _LOCK_SCOPE_PLANTS) == _LOCK_SCOPE_PLANT_IDS


_LOCK_CONSTRUCTOR_PLANTS = [
    pytest.param("x = 1\n", None, id="unrelated_assign_quiet"),
    pytest.param("_DNS_LOCK = threading.RLock()\n", "threading.RLock", id="valid_rlock"),
    pytest.param("_DNS_LOCK = threading.Lock()\n", "threading.Lock", id="valid_lock"),
    pytest.param("_DNS_LOCK = modules.threading.Lock()\n", None, id="nested_owner_quiet"),
    pytest.param("_DNS_LOCK = threading.Lock\n", None, id="uncalled_attribute_quiet"),
    pytest.param("_DNS_LOCK = 5\n", None, id="integer_value_quiet"),
    pytest.param("_DNS_LOCK = make()\n", None, id="plain_call_quiet"),
    pytest.param("pass\n", None, id="top_level_pass_quiet"),
    pytest.param(
        "_DNS_LOCK = threading.Lock()\n_DNS_LOCK = threading.Lock()\n",
        "threading.Lock",
        id="duplicate_lock_assign",
    ),
    pytest.param("other = threading.Lock()\n", None, id="target_other_quiet"),
    pytest.param("_DNS_LOCK = alias = threading.Lock()\n", None, id="multi_target_quiet"),
    pytest.param("_DNS_LOCK: object = threading.Lock()\n", None, id="annotated_assign_quiet"),
]
_LOCK_CONSTRUCTOR_PLANT_IDS = (
    "unrelated_assign_quiet",
    "valid_rlock",
    "valid_lock",
    "nested_owner_quiet",
    "uncalled_attribute_quiet",
    "integer_value_quiet",
    "plain_call_quiet",
    "top_level_pass_quiet",
    "duplicate_lock_assign",
    "target_other_quiet",
    "multi_target_quiet",
    "annotated_assign_quiet",
)


@pytest.mark.parametrize(("source", "expected"), _LOCK_CONSTRUCTOR_PLANTS)
def test_lock_constructor_shapes_are_exact(source: str, expected: str | None) -> None:
    """The constructor reader distinguishes Lock, non-Lock and missing/uncallable shapes."""
    assert _lock_constructor(ast.parse(source)) == expected


def test_lock_constructor_plant_table_is_complete() -> None:
    """Every named constructor plant row stays present so none can silently disappear."""
    assert len(_LOCK_CONSTRUCTOR_PLANTS) == 12
    assert tuple(str(param.id) for param in _LOCK_CONSTRUCTOR_PLANTS) == _LOCK_CONSTRUCTOR_PLANT_IDS


_LOCK_REBINDING_PLANTS = [
    pytest.param("_DNS_LOCK = threading.Lock()\n", [1], id="single_lock_binding"),
    pytest.param(
        "_DNS_LOCK = threading.Lock()\n_DNS_LOCK = threading.Lock()\n",
        [1, 2],
        id="two_lock_bindings",
    ),
    pytest.param("obj._DNS_LOCK = lock\n", [1], id="attribute_binding"),
    pytest.param("del _DNS_LOCK\n", [1], id="delete_bare"),
    pytest.param("x = 1\n", [], id="unrelated_name_quiet"),
    pytest.param("with _DNS_LOCK:\n    _DNS_LOCK.add(1)\n", [], id="load_only_quiet"),
]
_LOCK_REBINDING_PLANT_IDS = (
    "single_lock_binding",
    "two_lock_bindings",
    "attribute_binding",
    "delete_bare",
    "unrelated_name_quiet",
    "load_only_quiet",
)


@pytest.mark.parametrize(("source", "expected"), _LOCK_REBINDING_PLANTS)
def test_lock_rebindings_rows_are_exact(source: str, expected: list[int]) -> None:
    """Every bare or attribute store/delete of the lock names its exact line list."""
    assert _lock_rebindings(ast.parse(source)) == expected


def test_lock_rebinding_plant_table_is_complete() -> None:
    """Every named rebinding plant row stays present so none can silently disappear."""
    assert len(_LOCK_REBINDING_PLANTS) == 6
    assert tuple(str(param.id) for param in _LOCK_REBINDING_PLANTS) == _LOCK_REBINDING_PLANT_IDS


_MODULE_TARGET_PLANTS = [
    pytest.param("_dns_futures = set()\n", 1, id="assign_state_futures"),
    pytest.param("_dns_pending = 0\n", 1, id="assign_state_pending"),
    pytest.param("_dns_futures: set = set()\n", 1, id="annotated_state_futures"),
    pytest.param("_dns_futures = _dns_pending = set()\n", 2, id="multi_assign_states"),
    pytest.param("obj._dns_futures = 1\n", 0, id="attribute_nonstate"),
    pytest.param("x = 1\n", 0, id="unrelated_assign"),
    pytest.param("x: int = 1\n", 0, id="annotated_nonstate"),
    pytest.param("pass\n", 0, id="pass_top_level"),
    pytest.param("import os\n", 0, id="import_top_level"),
]
_MODULE_TARGET_PLANT_IDS = (
    "assign_state_futures",
    "assign_state_pending",
    "annotated_state_futures",
    "multi_assign_states",
    "attribute_nonstate",
    "unrelated_assign",
    "annotated_nonstate",
    "pass_top_level",
    "import_top_level",
)


@pytest.mark.parametrize(("source", "expected"), _MODULE_TARGET_PLANTS)
def test_module_target_rows_are_exact(source: str, expected: int) -> None:
    """Top-level state assignment targets are counted by exact Name/dump shape."""
    assert len(_module_targets(ast.parse(source))) == expected


def test_module_target_plant_table_is_complete() -> None:
    """Every named module-target plant row stays present so none can silently disappear."""
    assert len(_MODULE_TARGET_PLANTS) == 9
    assert tuple(str(param.id) for param in _MODULE_TARGET_PLANTS) == _MODULE_TARGET_PLANT_IDS
