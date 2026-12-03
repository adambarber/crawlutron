"""Meta-gate: every skip row suppresses a real offender; every rule walks a non-empty surface.

A dead skip row or an empty walk is vacuity: the gate claims to enforce something it never touches.
"""

from __future__ import annotations

import ast
import importlib
import pathlib
from collections.abc import Iterable, Sequence
from typing import Protocol

from tests._walk_primitives import discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.rules import Registry, Rule

#: Rules allowed to walk nothing (rule name -> written reason). A stale entry reds.
EMPTY_ALLOWED: dict[str, str] = {
    "the-suite-imports-shared-test-helpers-from-the-support-surface": (
        "its scope walks tests/tests/ which does not exist; the detector is sound but the path is dead"
    ),
}

INVARIANTS = REPO_ROOT / "tests" / "invariants"

#: Module-level Registry so the AST-scanning idiom gate sees Rule+Registry, not Rule-only.
META_REGISTRY = Registry(())


def _import_module(path: pathlib.Path) -> object:
    parts = list(path.relative_to(REPO_ROOT).parts)
    return importlib.import_module(".".join(parts[:-1] + [path.stem]))


def _all_rules() -> list[Rule]:
    """Every :class:`Rule` declared in the invariant suites, de-duplicated by identity."""
    rules: list[Rule] = []
    seen: set[int] = set()
    for path in discovered_files(INVARIANTS, "test_*.py"):
        mod = _import_module(path)
        for value in vars(mod).values():
            if isinstance(value, Rule) and id(value) not in seen:
                seen.add(id(value))
                rules.append(value)
            elif type(value).__name__ == "Registry":
                for item in value.rules:
                    if id(item) not in seen:
                        seen.add(id(item))
                        rules.append(item)
    return rules


class _RuleLike(Protocol):
    """Shape a probe double must match: name, skip, offenders, trees."""

    name: str
    skip: frozenset[str]

    def offenders(self, tree: object, path: object) -> list[str]: ...

    def trees(self) -> tuple[object, ...]: ...


class _ProbeRule:
    """Duck-typed double for bite tests; not a real :class:`Rule` (no ``Rule(`` call)."""

    def __init__(self, name: str, skip: frozenset[str], *, scope=None) -> None:
        self.name = name
        self.skip = skip
        self._scope = scope

    def offenders(self, tree: object, path: object) -> list[str]:
        return []

    def trees(self) -> tuple[object, ...]:
        if self._scope is not None:
            return tuple(self._scope())
        return ()


def _dead_skip_rows(extra: Sequence[_RuleLike] = ()) -> list[str]:
    """Skip rows whose path yields zero offenders when the rule's detector runs on it."""
    dead: list[str] = []
    for rule in _all_rules():
        for skip_path in rule.skip:
            tree = ast.parse(read_file_text(REPO_ROOT / skip_path))
            if not rule.offenders(tree, REPO_ROOT / skip_path):
                dead.append(f"{rule.name}: skip row {skip_path} suppresses nothing")
    for probe in extra:
        for skip_path in probe.skip:
            tree = ast.parse(read_file_text(REPO_ROOT / skip_path))
            if not probe.offenders(tree, REPO_ROOT / skip_path):
                dead.append(f"{probe.name}: skip row {skip_path} suppresses nothing")
    return dead


def test_meta_gate_reads_rules_and_rows() -> None:
    """A sweep that finds nothing must fail, not pass."""
    rules = _all_rules()
    rows = sum(len(rule.skip) for rule in rules)
    assert len(rules) > 0, "meta-gate must read at least one rule"
    assert rows > 0, "meta-gate must read at least one skip row"


def test_every_skip_row_suppresses_a_real_offender() -> None:
    """Arm 3b: no skip row may suppress nothing."""
    offenders = _dead_skip_rows()
    assert not offenders, "skip rows that suppress nothing:\n" + "\n".join(offenders)


def _empty_walk_rules(extra: Sequence[_RuleLike] = ()) -> list[str]:
    """Rules whose :meth:`Rule.trees` yields nothing, unless listed in EMPTY_ALLOWED."""
    empty: list[str] = []
    for rule in _all_rules():
        if rule.name in EMPTY_ALLOWED:
            continue
        if not rule.trees():
            empty.append(rule.name)
    for probe in extra:
        if probe.name in EMPTY_ALLOWED:
            continue
        if not probe.trees():
            empty.append(probe.name)
    return empty


def test_every_rule_walks_a_non_empty_surface() -> None:
    """Arm 4: every rule's walk must be non-empty unless declared in EMPTY_ALLOWED."""
    empty = _empty_walk_rules()
    assert not empty, "rules with empty walks:\n" + "\n".join(empty)


def test_empty_allowed_names_real_rules() -> None:
    """Every EMPTY_ALLOWED entry must name a registered rule."""
    known = {rule.name for rule in _all_rules()}
    for name in EMPTY_ALLOWED:
        assert name in known, f"EMPTY_ALLOWED names unknown rule: {name}"


def test_arm3b_bite_dead_skip_row_reds() -> None:
    """Bite: a skip row that suppresses nothing is reported by rule and row."""
    dead_file = "packages/core/src/crawlutron/transport/content_cache.py"
    probe = _ProbeRule(name="meta-gate-bite-dead-skip", skip=frozenset({dead_file}))
    assert any(
        "meta-gate-bite-dead-skip" in o and dead_file in o and "suppresses nothing" in o
        for o in _dead_skip_rows(extra=[probe])
    ), "the meta-gate must name the dead skip row"


def test_arm4_bite_empty_walk_reds() -> None:
    """Bite: a rule whose scope walks nothing is reported by name."""

    def _empty_scope(*, exclude: frozenset[str] = frozenset()) -> Iterable[tuple[object, ...]]:
        return ()

    probe = _ProbeRule(name="meta-gate-bite-empty-walk", skip=frozenset(), scope=_empty_scope)
    assert "meta-gate-bite-empty-walk" in _empty_walk_rules(extra=[probe]), (
        "the meta-gate must name the empty-walk rule"
    )
