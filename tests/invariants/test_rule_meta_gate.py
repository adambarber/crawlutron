"""Meta-gate: every skip row suppresses a real offender; empty walks raise via #1696's Rule.trees().

A dead skip row or an empty walk is vacuity: the gate claims to enforce something it never touches.
"""

from __future__ import annotations

import ast
import importlib
import pathlib
from collections.abc import Iterable, Sequence
from typing import Protocol

from tests._walk_primitives import discovered_files, read_file_text, trees_under
from tests.chokepoint_paths import ADMISSION_ROOT, REPO_ROOT
from tests.chokepoint_walks import app_trees
from tests.rules import Registry, Rule

INVARIANTS = REPO_ROOT / "tests" / "invariants"

#: Module-level Registry so the AST-scanning idiom gate sees Rule+Registry, not Rule-only.
META_REGISTRY = Registry(())

#: Rules that legitimately govern a proper subset of their declared surface;
#: each entry names the rule, its surface, and the written reason for narrowing.
ADMITTED_NARROWING: dict[str, tuple[tuple[pathlib.Path, ...], str]] = {}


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
    """Shape a probe double must match: name, skip, excludes, offenders, trees."""

    name: str
    skip: frozenset[str]
    excludes: frozenset[str]

    def offenders(self, tree: object, path: object) -> list[str]: ...

    def trees(self) -> tuple[object, ...]: ...


class _SurfaceRuleLike(Protocol):
    """Shape a rule (real or probe) that carries a declared surface."""

    @property
    def name(self) -> str: ...

    @property
    def surface(self) -> Iterable[pathlib.Path] | None: ...

    def trees(self) -> tuple[tuple[pathlib.Path, ast.Module], ...]: ...


class _ProbeRule:
    """Duck-typed double for bite tests; not a real :class:`Rule` (no ``Rule(`` call)."""

    def __init__(
        self,
        name: str,
        skip: frozenset[str] = frozenset(),
        *,
        scope=None,
        surface: Iterable[pathlib.Path] | None = None,
        excludes: frozenset[str] = frozenset(),
        offenders_return: Sequence[str] = (),
    ) -> None:
        self.name = name
        self.skip = skip
        self.excludes = excludes
        self._scope = scope
        self.surface = surface
        self._offenders = list(offenders_return)

    def offenders(self, tree: object, path: object) -> list[str]:
        return list(self._offenders)

    def trees(self) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
        if self._scope is not None:
            return tuple(self._scope(exclude=frozenset()))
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


def _dead_excludes_rows(extra: Sequence[_RuleLike] = ()) -> list[str]:
    """Excludes rows whose basename yields zero offenders across the walked trees.

    ``excludes`` is basename-keyed (unlike path-keyed ``skip``); each excluded basename is
    resolved against the files the rule would walk pre-exclusion and the detector run on them.
    """
    dead: list[str] = []
    for rule in _all_rules():
        pre_trees = dict((rule.scope or app_trees)(exclude=frozenset()))
        for exclude in rule.excludes:
            matches = [(path, tree) for path, tree in pre_trees.items() if path.name == exclude]
            total = [off for path, tree in matches for off in rule.offenders(tree, path)]
            if not matches or not total:
                where = ", ".join(str(p.relative_to(REPO_ROOT)) for p, _ in matches) or "(no walked file)"
                dead.append(f"{rule.name}: excludes row {exclude} suppresses nothing ({where})")
    for probe in extra:
        pre_trees = dict((getattr(probe, "scope", None) or app_trees)(exclude=frozenset()))
        for exclude in probe.excludes:
            matches = [(path, tree) for path, tree in pre_trees.items() if path.name == exclude]
            total = [off for path, tree in matches for off in probe.offenders(tree, path)]
            if not matches or not total:
                where = ", ".join(str(p.relative_to(REPO_ROOT)) for p, _ in matches) or "(no walked file)"
                dead.append(f"{probe.name}: excludes row {exclude} suppresses nothing ({where})")
    return dead


def _walked_paths(rule: _SurfaceRuleLike) -> frozenset[pathlib.Path]:
    """The paths a rule's scope actually walks (independent of what it claims)."""
    return frozenset(path for path, _ in rule.trees())


def _declared_paths(rule: _SurfaceRuleLike) -> frozenset[pathlib.Path]:
    """The surface a rule declares it governs.

    None surface means the rule claims equality with its own walked scope -- the
    default. A set surface is the independently derived declared surface.
    """
    surface = rule.surface
    if surface is None:
        return _walked_paths(rule)
    return frozenset(surface)


def _scope_walks_outside_claim(rule: _SurfaceRuleLike) -> list[str]:
    """Paths the rule's scope walks that lie outside its declared surface."""
    walked = _walked_paths(rule)
    declared = _declared_paths(rule)
    found: list[str] = []
    for path in sorted(p for p in walked if p not in declared):
        found.append(
            f"{rule.name}: scope walks {path.relative_to(REPO_ROOT).as_posix()} "
            f"outside its declared surface ({len(walked)} walked vs {len(declared)} claimed)"
        )
    return found


def _scope_narrows_without_admission(rule: _SurfaceRuleLike) -> list[str]:
    """A scope that differs from its declared surface with no admitted reason."""
    walked = _walked_paths(rule)
    declared = _declared_paths(rule)
    if walked == declared or rule.name in ADMITTED_NARROWING:
        return []
    return [
        f"{rule.name}: scope narrows its declared surface without an admitted "
        f"reason ({len(walked)} walked vs {len(declared)} claimed); add it to "
        f"ADMITTED_NARROWING with a written reason, or restore the full surface"
    ]


def test_meta_gate_reads_rules_and_rows() -> None:
    """A sweep that finds nothing must fail, not pass."""
    rules = _all_rules()
    rows = sum(len(rule.skip) for rule in rules)
    assert len(rules) > 0, "meta-gate must read at least one rule"
    assert rows > 0, "meta-gate must read at least one skip row"


def test_rule_scope_never_walks_outside_declared_surface() -> None:
    """A rule's scope trees are a subset of its declared surface."""
    offending: list[str] = []
    for rule in _all_rules():
        if rule.scope is None:
            continue
        offending.extend(_scope_walks_outside_claim(rule))
    assert not offending, "scope walks outside declared surface:\n" + "\n".join(offending)


def test_rule_scope_equals_declared_surface_unless_admitted() -> None:
    """Exact equality is the default; narrowing is an explicit, named act."""
    offending: list[str] = []
    for rule in _all_rules():
        if rule.scope is None:
            continue
        offending.extend(_scope_narrows_without_admission(rule))
    assert not offending, "unadmitted scope narrowing:\n" + "\n".join(offending)


def test_every_skip_row_suppresses_a_real_offender() -> None:
    """Arm 3b: no skip row may suppress nothing."""
    offenders = _dead_skip_rows()
    assert not offenders, "skip rows that suppress nothing:\n" + "\n".join(offenders)


def test_every_excludes_row_suppresses_a_real_offender() -> None:
    """Arm 3b extended: no excludes row may suppress nothing."""
    offenders = _dead_excludes_rows()
    assert not offenders, "excludes rows that suppress nothing:\n" + "\n".join(offenders)


#: Empty-walk vacuity is enforced by #1696's Rule.trees() (tests/rules.py:149-162);
#: no second allowlist for that property lives here.


def test_arm3b_bite_dead_skip_row_reds() -> None:
    """Bite: a skip row that suppresses nothing is reported by rule and row."""
    dead_file = "packages/core/src/crawlutron/transport/content_cache.py"
    probe = _ProbeRule(name="meta-gate-bite-dead-skip", skip=frozenset({dead_file}))
    assert any(
        "meta-gate-bite-dead-skip" in o and dead_file in o and "suppresses nothing" in o
        for o in _dead_skip_rows(extra=[probe])
    ), "the meta-gate must name the dead skip row"


def test_arm3b_bite_dead_excludes_row_reds() -> None:
    """Bite: an excludes row naming a walked file that yields no offenders is reported."""
    probe = _ProbeRule(name="meta-gate-bite-dead-excludes", excludes=frozenset({"content_cache.py"}))
    assert any(
        "meta-gate-bite-dead-excludes" in o and "content_cache.py" in o and "suppresses nothing" in o
        for o in _dead_excludes_rows(extra=[probe])
    ), "the meta-gate must name the dead excludes row"


def test_arm3b_bite_live_excludes_row_passes() -> None:
    """Bite: an excludes row naming a file the rule genuinely flags is not flagged."""
    probe = _ProbeRule(
        name="meta-gate-bite-live-excludes",
        excludes=frozenset({"content_cache.py"}),
        offenders_return=["probe hit"],
    )
    assert all("meta-gate-bite-live-excludes" not in o for o in _dead_excludes_rows(extra=[probe])), (
        "a live excludes row must not be reported"
    )


def test_arm_scope_bite_collapsed_scope_reds() -> None:
    """Bite: a scope repointed at a single package while claiming the app surface reds,
    naming the rule and its claimed-vs-walked tree counts."""
    probe = _ProbeRule(
        name="meta-gate-bite-collapsed-scope",
        surface=tuple(path for path, _ in app_trees(exclude=frozenset())),
        scope=lambda *, exclude: trees_under(ADMISSION_ROOT),
    )
    findings = _scope_narrows_without_admission(probe)
    assert any(
        "meta-gate-bite-collapsed-scope" in o and "walked vs" in o and "admitted" in o for o in findings
    ), f"the meta-gate must name the collapsed scope, got: {findings!r}"


def test_arm_scope_bite_walks_outside_claim_reds() -> None:
    """Bite: a scope that reaches outside its declared surface reds on the subset arm."""
    probe = _ProbeRule(
        name="meta-gate-bite-outside-claim",
        surface=tuple(path for path, _ in trees_under(ADMISSION_ROOT)),
        scope=lambda *, exclude: app_trees(exclude=frozenset()),
    )
    findings = _scope_walks_outside_claim(probe)
    assert any("meta-gate-bite-outside-claim" in o for o in findings), (
        f"the meta-gate must name a scope walking outside its claim, got: {findings!r}"
    )


def test_arm_scope_admitted_narrowing_passes() -> None:
    """Bite: an admitted narrowing (named in ADMITTED_NARROWING) is not flagged."""
    probe = _ProbeRule(
        name="meta-gate-bite-admitted-narrowing",
        surface=tuple(path for path, _ in app_trees(exclude=frozenset())),
        scope=lambda *, exclude: trees_under(ADMISSION_ROOT),
    )
    ADMITTED_NARROWING[probe.name] = (
        tuple(path for path, _ in app_trees(exclude=frozenset())),
        "the admission core is its own sanctioned surface",
    )
    try:
        assert not _scope_narrows_without_admission(probe), "an admitted narrowing must pass"
    finally:
        del ADMITTED_NARROWING[probe.name]
