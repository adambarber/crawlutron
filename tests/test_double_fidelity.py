"""The real-class fidelity helpers, branch by branch.

Each case drives a branch the live census cannot reach.
"""

from __future__ import annotations

import ast
import pathlib

import tests._double_fidelity as fidelity
from tests._double_fidelity import _base_names, class_members, fidelity_findings


def _planted_class(source: str, name: str) -> ast.ClassDef:
    """The named top-level class of a planted source, or a loud miss."""
    for node in ast.parse(source).body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found in planted source")


def test_an_attribute_target_annotation_is_a_member() -> None:
    """Kills the mutant that drops the AnnAssign-with-attribute branch: a class
    body's ``self.url: str`` annotation declares exactly what ``url: str`` does."""
    node = _planted_class("class Planted:\n    self.url: str = 'x'\n", "Planted")
    assert class_members(node) == frozenset({"url"})


def test_a_subscript_base_contributes_no_ancestor_name() -> None:
    """Kills the mutant that reads a subscript base as its text: ``Generic[T]``
    is neither a Name nor an Attribute, so it names no ancestor."""
    assert _base_names("class Planted(Generic[T]):\n    pass\n", "Planted") == frozenset()


def test_a_base_reached_twice_is_walked_once() -> None:
    """Kills the mutant that removes the seen-name guard: a base repeated across
    two paths must be visited once, and the walk must still terminate."""
    source = (
        "class Base:\n    pass\n"
        "class Left(Base):\n    pass\n"
        "class Right(Base):\n    pass\n"
        "class Planted(Left, Right, Base):\n    pass\n"
    )
    assert _base_names(source, "Planted") == frozenset({"Left", "Right", "Base"})


def _quiet_gate(monkeypatch, *, index, doubles, real, admitted) -> None:
    """Pin the gate's census inputs so one test sees exactly one finding."""
    monkeypatch.setattr(fidelity, "_home_index", lambda: index)
    monkeypatch.setattr(fidelity, "_DOUBLE_REAL", real)
    monkeypatch.setattr(fidelity, "_ADMITTED", admitted)
    monkeypatch.setattr(fidelity, "_ADMITTED_CEILING", len(admitted))
    monkeypatch.setattr(fidelity, "_census", lambda _doubles: doubles)


def test_a_governed_double_with_two_homes_is_named(monkeypatch) -> None:
    """Kills the mutant that drops the uniqueness finding: a governed name
    declared twice is reported, never silently resolved to one of its homes."""
    _quiet_gate(
        monkeypatch,
        index={"FakeBrowser": [("a.py", ""), ("b.py", "")]},
        doubles={"FakeBrowser": pathlib.Path("_browser_doubles.py")},
        real={"FakeBrowser": "playwright.async_api.Browser"},
        admitted={},
    )
    assert fidelity_findings() == ["FakeBrowser has 2 homes; a governed double must be unique"]


def test_an_invented_member_is_reported_by_the_gate(monkeypatch) -> None:
    """Kills the mutant that collects inventions but drops them from the report:
    the gate's finding names the double, the member and the real class."""
    _quiet_gate(
        monkeypatch,
        index={"Planted": [("x.py", "class Planted:\n    def frobnicate(self): ...\n")]},
        doubles={"Planted": pathlib.Path("x.py")},
        real={"Planted": "playwright.async_api.Browser"},
        admitted={},
    )
    assert fidelity_findings() == [
        "Planted publishes 'frobnicate', which playwright.async_api.Browser does not declare"
    ]


def test_an_admitted_ceiling_mismatch_is_named(monkeypatch) -> None:
    """Kills the mutant that drops the ceiling check: admitting one more double
    without earning the ratchet down must be a finding, never absorbed."""
    admitted = dict.fromkeys(fidelity._ADMITTED, "x")
    _quiet_gate(
        monkeypatch,
        index={},
        doubles={name: pathlib.Path("x.py") for name in admitted},
        real={},
        admitted=admitted,
    )
    monkeypatch.setattr(fidelity, "_ADMITTED_CEILING", len(admitted) - 1)
    assert fidelity_findings() == [f"admitted list holds {len(admitted)}, pinned at {len(admitted) - 1}"]
