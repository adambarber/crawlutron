"""The real-class fidelity helpers, branch by branch.

Each case drives a branch the live census cannot reach.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

import tests._double_fidelity as fidelity
from tests._double_fidelity import fidelity_findings
from tests._double_surface import class_members
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import TESTS_DIR

_PLANTED_HOME = pathlib.Path("tests/_planted_doubles.py")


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


def test_a_class_level_assignment_is_a_member() -> None:
    """Kills the mutant that reads only ``self.X`` in a class body: ``foo = 1``
    is the same member declaration a ``foo: int`` annotation is."""
    node = _planted_class("class Planted:\n    foo = 1\n", "Planted")
    assert class_members(node) == frozenset({"foo"})


def test_a_self_attribute_assigned_outside_init_is_a_member() -> None:
    """Kills the mutant that walks only ``__init__``: a lazily-set ``self.foo``
    in any method establishes the member just as the constructor does."""
    node = _planted_class("class Planted:\n    def open(self):\n        self.foo = 1\n", "Planted")
    assert class_members(node) == frozenset({"open", "foo"})


def test_an_augmented_self_assignment_is_a_member() -> None:
    """Kills the mutant that ignores AugAssign: ``self.count += 1`` reads and
    writes a member, so a class that only ever increments still declares it."""
    node = _planted_class("class Planted:\n    def bump(self):\n        self.count += 1\n", "Planted")
    assert class_members(node) == frozenset({"bump", "count"})


def test_unpacked_targets_establish_every_self_member() -> None:
    """Kills the mutant that reads only a bare Attribute target: tuple, list and
    starred unpacking each declare their ``self.X`` elements."""
    source = (
        "class Planted:\n"
        "    def __init__(self):\n"
        "        self.left, *self.rest = 1, 2, 3\n"
        "        [self.first] = [4]\n"
    )
    assert class_members(_planted_class(source, "Planted")) == frozenset({"left", "rest", "first"})


def test_setattr_stays_a_documented_static_limit() -> None:
    """Pins the stated limit: a dynamic ``setattr(self, ...)`` is invisible to a
    static read, so the docstring says so instead of a half-detector claiming it."""
    source = "class Planted:\n    def __init__(self):\n        setattr(self, 'url', 'x')\n"
    assert class_members(_planted_class(source, "Planted")) == frozenset()


def test_a_nested_function_s_self_target_is_not_the_class_s() -> None:
    """Kills the mutant that walks nested scopes: a closure's ``self.X`` belongs
    to the enclosing method's frame, not to the class's member set."""
    source = (
        "class Planted:\n"
        "    def __init__(self):\n"
        "        def inner():\n"
        "            self.leaked = 1\n"
        "        inner()\n"
        "        lambda: setattr(self, 'also_leaked', 1)\n"
    )
    assert class_members(_planted_class(source, "Planted")) == frozenset()


def test_an_ancestor_double_still_reports_its_own_invention() -> None:
    """Kills the ancestor short-circuit: a double that inherits its real class can
    still invent a member (FakeBrowserPool.closed), so inheriting must not exempt."""
    source = read_file_text(TESTS_DIR / "_browser_pool_doubles.py")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "FakeBrowserPool":
            node.body.append(ast.parse("def mark(self):\n    self.closed = True\n").body[0])
            break
    else:
        pytest.fail("FakeBrowserPool not found; re-derive the mutant")
    invented = fidelity.invented_members(
        ast.unparse(tree), "FakeBrowserPool", "crawlutron.transport.browser_pool.BrowserPool"
    )
    assert "closed" in invented, f"the ancestor-double invention was not seen: {invented}"


def test_a_subscript_base_names_no_real_class() -> None:
    """Kills the mutant that reads a subscript base as its text: ``Generic[T]``
    is neither a Name nor an Attribute, so it names no counterpart."""
    assert fidelity._derived_real("class Planted(Generic[T]):\n    pass\n", "Planted") is None


def test_a_base_cycle_terminates() -> None:
    """Kills the mutant that removes the seen-name guard: two classes inheriting
    each other must end the walk, never recurse forever."""
    source = "class Left(Right):\n    pass\nclass Right(Left):\n    pass\nclass Planted(Left):\n    pass\n"
    assert fidelity._derived_real(source, "Planted") is None


def test_a_marker_base_is_not_a_counterpart() -> None:
    """Kills the mutant that drops the marker filter: ``Protocol`` is a typing
    marker, so inheriting it does not make a class stand in for anything."""
    source = "from typing import Protocol\n\nclass Planted(Protocol):\n    pass\n"
    assert fidelity._derived_real(source, "Planted") is None


def test_an_attribute_base_resolves_through_its_module() -> None:
    """Kills the mutant that cannot read ``module.Class`` bases: the binding table
    turns ``httpx.Response`` into the dotted real class."""
    source = "import httpx\n\nclass Planted(httpx.Response):\n    pass\n"
    assert fidelity._derived_real(source, "Planted") == "httpx.Response"


def _quiet_gate(
    monkeypatch,
    *,
    index,
    doubles,
    real,
    admitted,
    helpers=None,
    declared=None,
    constructible=None,
    forwarding=None,
) -> None:
    """Pin the gate's tables and census so one test sees exactly its planted findings."""
    helpers = helpers or {}
    declared = declared or {}
    constructible = constructible or {}
    forwarding = forwarding or {}
    monkeypatch.setattr(fidelity, "_home_index", lambda: index)
    monkeypatch.setattr(fidelity, "_DOUBLE_REAL", real)
    monkeypatch.setattr(fidelity, "_DOUBLE_REAL_CEILING", len(real))
    monkeypatch.setattr(fidelity, "_ADMITTED", admitted)
    monkeypatch.setattr(fidelity, "_ADMITTED_CEILING", len(admitted))
    monkeypatch.setattr(fidelity, "_HELPERS", helpers)
    monkeypatch.setattr(fidelity, "_HELPERS_CEILING", len(helpers))
    monkeypatch.setattr(fidelity, "_DECLARED_EXTRAS", declared)
    monkeypatch.setattr(fidelity, "_CONSTRUCTIBLE", constructible)
    monkeypatch.setattr(fidelity, "_FORWARDING", forwarding)
    monkeypatch.setattr(fidelity, "_FORWARDING_CEILING", len(forwarding))
    monkeypatch.setattr(fidelity, "_census", lambda _doubles: doubles)


def test_a_governed_double_with_two_homes_is_named(monkeypatch) -> None:
    """Kills the mutant that drops the uniqueness finding: a governed name
    declared twice is reported, never silently resolved to one of its homes."""
    _quiet_gate(
        monkeypatch,
        index={"FakeBrowser": [("a.py", ""), ("b.py", "")]},
        doubles={"FakeBrowser": (pathlib.Path("_browser_doubles.py"), "")},
        real={"FakeBrowser": "playwright.async_api.Browser"},
        admitted={},
    )
    assert fidelity_findings() == ["FakeBrowser has 2 homes; a governed double must be unique"]


def test_an_invented_member_is_reported_by_the_gate(monkeypatch) -> None:
    """Kills the mutant that collects inventions but drops them from the report:
    the gate's finding names the double, the member and the real class."""
    source = "class Planted:\n    def frobnicate(self): ...\n"
    _quiet_gate(
        monkeypatch,
        index={"Planted": [("x.py", source)]},
        doubles={"Planted": (pathlib.Path("x.py"), source)},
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
        doubles={name: (pathlib.Path("x.py"), "") for name in admitted},
        real={},
        admitted=admitted,
    )
    monkeypatch.setattr(fidelity, "_ADMITTED_CEILING", len(admitted) - 1)
    assert fidelity_findings() == [f"admitted list holds {len(admitted)}, pinned at {len(admitted) - 1}"]


def test_an_unclassified_double_is_named(monkeypatch) -> None:
    """Kills the mutant that drops the unclassified finding: a census class in no
    table must be named, never silently skipped."""
    source = "class Stranger:\n    pass\n"
    _quiet_gate(
        monkeypatch,
        index={},
        doubles={"Stranger": (pathlib.Path("tests/_planted_doubles.py"), source)},
        real={},
        admitted={},
    )
    assert fidelity_findings() == ["unclassified double: tests/_planted_doubles.py::Stranger"]


def test_an_admitted_double_missing_from_the_census_is_named(monkeypatch) -> None:
    """Kills the mutant that drops the stale-admitted check: a row no census class
    backs is dead classification, not an exemption."""
    _quiet_gate(monkeypatch, index={}, doubles={}, real={}, admitted={"Ghost": "x"})
    assert fidelity_findings() == ["admitted but not in the census: Ghost"]


def test_a_helper_missing_from_the_census_is_named(monkeypatch) -> None:
    """The helper table is stale-checked exactly like the admitted one."""
    _quiet_gate(monkeypatch, index={}, doubles={}, real={}, admitted={}, helpers={"Ghost": "x"})
    assert fidelity_findings() == ["helper but not in the census: Ghost"]


def test_a_helper_named_like_a_double_is_named(monkeypatch) -> None:
    """Kills the mutant that lets a double launder itself into the helper table:
    a helper whose name announces a double is a contradiction."""
    source = "class FakeGhost:\n    pass\n"
    _quiet_gate(
        monkeypatch,
        index={},
        doubles={"FakeGhost": (pathlib.Path("x.py"), source)},
        real={},
        admitted={},
        helpers={"FakeGhost": "x"},
    )
    assert fidelity_findings() == ["FakeGhost is named like a double but listed as a helper"]


def test_a_double_inheriting_its_real_class_is_governed_by_derivation(monkeypatch) -> None:
    """Kills the mutant that drops base derivation: a double subclassing a
    production class is governed with no roster row, so an invention is named."""
    source = "from pathlib import Path\n\nclass Planted(Path):\n    def frobnicate(self): ...\n"
    _quiet_gate(
        monkeypatch,
        index={"Planted": [(_PLANTED_HOME, source)]},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={},
        admitted={},
    )
    assert fidelity_findings() == ["Planted publishes 'frobnicate', which pathlib.Path does not declare"]


def test_an_exempt_double_inheriting_a_real_class_is_named(monkeypatch) -> None:
    """Kills the mutant that exempts a subclass from the census: admitted is for
    class-less doubles, so inheriting a real one must be governed instead."""
    source = "from pathlib import Path\n\nclass Planted(Path):\n    pass\n"
    _quiet_gate(
        monkeypatch,
        index={},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={},
        admitted={"Planted": "x"},
    )
    assert fidelity_findings() == ["Planted is exempt but inherits pathlib.Path; govern it"]


def test_a_declared_extra_for_an_ungoverned_double_is_named(monkeypatch) -> None:
    """Kills the mutant that validates only the extras' names: a row for a double
    nothing governs is unreachable documentation."""
    source = "class Planted:\n    foo = 1\n"
    _quiet_gate(
        monkeypatch,
        index={},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={},
        admitted={"Planted": "x"},
        declared={"Planted": {"foo": "why"}},
    )
    assert fidelity_findings() == ["declared extras for an ungoverned double: Planted"]


def test_a_declared_extra_the_double_does_not_carry_is_named(monkeypatch) -> None:
    """Kills the mutant that trusts the extras table: a stale row (ScriptedPage's
    old ``closed``) must red instead of silently excusing nothing."""
    source = "class Planted:\n    pass\n"
    _quiet_gate(
        monkeypatch,
        index={"Planted": [(_PLANTED_HOME, source)]},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={"Planted": "pathlib.Path"},
        admitted={},
        declared={"Planted": {"ghost": "why"}},
    )
    assert fidelity_findings() == ["Planted declares 'ghost', which it does not carry"]


def test_a_declared_extra_needs_exactly_one_home(monkeypatch) -> None:
    """Kills the mutant that indexes a declared extra's fake ambiguously: two
    homes means the row cannot know which class it documents."""
    source = "class Planted:\n    pass\n"
    _quiet_gate(
        monkeypatch,
        index={"Planted": [("a.py", source), ("b.py", source)]},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={"Planted": "pathlib.Path"},
        admitted={},
        declared={"Planted": {"foo": "why"}},
    )
    assert fidelity_findings() == [
        "Planted has 2 homes; a governed double must be unique",
        "Planted has 2 homes; a declared-extra row needs exactly one",
    ]


def test_a_name_classified_twice_is_named(monkeypatch) -> None:
    """Kills the mutant that assumes the tables are disjoint (P3e): a name in two
    tables is one classification too many."""
    source = "class Planted:\n    pass\n"
    _quiet_gate(
        monkeypatch,
        index={"Planted": [(_PLANTED_HOME, source)]},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={"Planted": "pathlib.Path"},
        admitted={"Planted": "x"},
    )
    assert fidelity_findings() == ["Planted is classified twice: governed and admitted"]


def test_the_governed_roster_is_pinned(monkeypatch) -> None:
    """Kills the mutant that drops the roster ceiling: a hand-pinned row is a
    reviewed decision, so the table can shrink but never grow unnoticed."""
    source = "class Planted:\n    pass\n"
    _quiet_gate(
        monkeypatch,
        index={"Planted": [(_PLANTED_HOME, source)]},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={"Planted": "pathlib.Path"},
        admitted={},
    )
    monkeypatch.setattr(fidelity, "_DOUBLE_REAL_CEILING", 0)
    assert fidelity_findings() == ["governed roster holds 1, pinned at 0"]


def test_a_class_only_member_is_quiet_when_constructibility_is_declared() -> None:
    """Kills the union-to-dir(Cls) mutant: a member the class publishes and an
    instance only has after construction (httpx's max_redirects) is honest on a
    row DECLARED constructible -- the double carrying it is not an invention."""
    source = (
        "class Planted(httpx.AsyncClient):\n"
        "    def __init__(self):\n"
        "        super().__init__()\n"
        "        self.max_redirects = 5\n"
    )
    assert fidelity.invented_members(source, "Planted", "httpx.AsyncClient") == frozenset()


def test_a_class_only_member_is_reported_when_constructibility_is_not_declared() -> None:
    """The other half of the same mutant: Browser cannot be constructed here, so
    its row is declared non-constructible and the class-only read is the oracle;
    a double publishing a member only construction would add must be named."""
    source = (
        "class Planted(playwright.async_api.Browser):\n"
        "    def __init__(self):\n"
        "        self.is_connected = True\n"
        "        self.guess = True\n"
    )
    invented = fidelity.invented_members(source, "Planted", "playwright.async_api.Browser")
    assert invented == frozenset({"guess"}), invented


def test_a_getattr_double_without_a_forwarding_row_is_named(monkeypatch) -> None:
    """Refuse-by-default: a governed double that forwards unknown attributes
    must name the real class it forwards to, or the gate cannot tell a
    faithful delegation from an invention."""
    source = "class Planted:\n    def __getattr__(self, name):\n        return getattr(object(), name)\n"
    _quiet_gate(
        monkeypatch,
        index={"Planted": [(_PLANTED_HOME, source)]},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={"Planted": "pathlib.Path"},
        admitted={},
    )
    assert fidelity_findings() == [
        "Planted forwards unknown attributes but no _FORWARDING row names its target"
    ]


def test_a_forwarding_row_resolves_through_the_real_class(monkeypatch) -> None:
    """Kills the mutant that reads a forwarding double's own AST only: the
    adapter's stream is a real AsyncClient member, so with the row it is quiet."""
    source = (
        "class Planted:\n"
        "    def __init__(self, client):\n"
        "        self._client = client\n"
        "    def stream(self, *args):\n"
        "        return self._client.stream(*args)\n"
        "    def __getattr__(self, name):\n"
        "        return getattr(self._client, name)\n"
    )
    _quiet_gate(
        monkeypatch,
        index={"Planted": [(_PLANTED_HOME, source)]},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={"Planted": "pathlib.Path"},
        admitted={},
        forwarding={"Planted": "httpx.AsyncClient"},
    )
    assert fidelity_findings() == []


def test_a_forwarding_row_whose_own_members_are_not_on_the_target_is_named(monkeypatch) -> None:
    """Kills the mutant that trusts a forwarding row: an adapter declaring a
    member its forwarding target lacks is still an invention, named against the
    row's target rather than the census base."""
    source = (
        "class Planted:\n"
        "    def __init__(self, client):\n"
        "        self._client = client\n"
        "    def frobnicate(self):\n"
        "        return None\n"
        "    def __getattr__(self, name):\n"
        "        return getattr(self._client, name)\n"
    )
    _quiet_gate(
        monkeypatch,
        index={"Planted": [(_PLANTED_HOME, source)]},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={"Planted": "pathlib.Path"},
        admitted={},
        forwarding={"Planted": "httpx.AsyncClient"},
    )
    assert fidelity_findings() == ["Planted publishes 'frobnicate', which httpx.AsyncClient does not declare"]


def test_a_classified_constructibility_row_names_its_real_class(monkeypatch) -> None:
    """Constructibility is a DECLARED fact per row: a name no governed row backs
    is a stale declaration, never a silent default."""
    _quiet_gate(
        monkeypatch,
        index={},
        doubles={},
        real={},
        admitted={},
        constructible={"Ghost": True},
    )
    assert fidelity_findings() == ["constructibility declared for an ungoverned double: Ghost"]


def test_the_forwarding_table_is_pinned(monkeypatch) -> None:
    """Kills the mutant that drops the forwarding ceiling: helpers are a closed
    set too, so a new row is a deliberate ratchet edit."""
    source = "class Planted:\n    pass\n"
    _quiet_gate(
        monkeypatch,
        index={"Planted": [(_PLANTED_HOME, source)]},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={"Planted": "pathlib.Path"},
        admitted={},
        forwarding={"Planted": "httpx.AsyncClient"},
    )
    monkeypatch.setattr(fidelity, "_FORWARDING_CEILING", 0)
    assert fidelity_findings() == ["forwarding table holds 1, pinned at 0"]


def test_the_helper_table_is_pinned(monkeypatch) -> None:
    """Kills the mutant that drops the helper ceiling: infrastructure is a closed
    set too, so a new row is a deliberate ratchet edit."""
    source = "class Planted:\n    pass\n"
    _quiet_gate(
        monkeypatch,
        index={},
        doubles={"Planted": (_PLANTED_HOME, source)},
        real={},
        admitted={},
        helpers={"Planted": "x"},
    )
    monkeypatch.setattr(fidelity, "_HELPERS_CEILING", 0)
    assert fidelity_findings() == ["helper table holds 1, pinned at 0"]
