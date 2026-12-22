"""Meta-gate: every skip row suppresses a real offender; empty walks raise via #1696's Rule.trees().

A dead skip row or an empty walk is vacuity: the gate claims to enforce something it never touches.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import pathlib
from collections.abc import Callable, Iterable, Sequence
from functools import cache
from typing import Protocol

from scripts.walk_primitives import warm_tree
from tests._error_door_trees import error_door_paths
from tests._walk_primitives import discovered_files, read_file_text
from tests._walk_trees import app_python_files
from tests.chokepoint_paths import ADMISSION_ROOT, APP_ROOTS, REPO_ROOT, TESTS_DIR
from tests.chokepoint_walks import app_trees, tree_paths_under
from tests.rules import Registry, Rule

INVARIANTS = REPO_ROOT / "tests" / "invariants"

#: Module-level Registry so the AST-scanning idiom gate sees Rule+Registry, not Rule-only.
META_REGISTRY = Registry(())

#: Rules that legitimately govern a proper subset of their declared surface;
#: each entry names the rule, its surface, and the written reason for narrowing.
ADMITTED_NARROWING: dict[str, tuple[tuple[pathlib.Path, ...], str]] = {
    "fetch-fakes-come-from-the-sanctioned-builder": (
        tree_paths_under(TESTS_DIR),
        "the sanctioned fetch-double implementations are excluded from the walk; "
        "the rule governs the tests home minus those sanctioned files",
    ),
    "storage-reads-funnel-through-the-read-door": (
        tuple(path for root in APP_ROOTS for path in tree_paths_under(root)),
        "migrations and sanctioned wrappers are excluded from the read-door walk; "
        "the rule governs the app surface minus those sanctioned files",
    ),
    "no-hand-rolled-error-envelopes": (
        error_door_paths(),
        "sanctioned envelope modules are excluded from the error-door walk; "
        "the rule governs the error-door surface minus those sanctioned files",
    ),
    "storage-writes-funnel-through-the-write-door": (
        tuple(path for root in APP_ROOTS for path in tree_paths_under(root)),
        "migrations and sanctioned wrappers are excluded from the write-door walk; "
        "the rule governs the app surface minus those sanctioned files",
    ),
}


def _import_module(path: pathlib.Path) -> object:
    parts = list(path.relative_to(REPO_ROOT).parts)
    return importlib.import_module(".".join(parts[:-1] + [path.stem]))


@cache
def _all_rules() -> list[Rule]:
    """Every :class:`Rule` in the invariant suites, cached: the walk imports 465 modules."""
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
    def scope(self) -> Callable[..., Iterable[pathlib.Path | tuple[pathlib.Path, ast.Module]]] | None: ...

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
        return tuple(self._scope(exclude=frozenset())) if self._scope is not None else ()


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


def _dead_excludes_for(rule: Rule | _RuleLike) -> list[str]:
    dead: list[str] = []
    if not rule.excludes:
        return dead
    scope_attr = getattr(rule, "scope", None)
    if scope_attr is None:
        # Probe double without a declared scope: walk the app tree (unchanged behaviour).
        pre_trees = dict(app_trees(exclude=frozenset()))
    else:
        # Real rule: walk pre-exclusion (exclude=frozenset()), parsing each path to a tree.
        # Scope may return paths or (path, tree) pairs (content-filtered walks such as masking).
        pre_trees = {}
        for item in scope_attr(exclude=frozenset()):
            path = item[0] if isinstance(item, tuple) else item
            pre_trees[path] = warm_tree(path)
    for exclude in rule.excludes:
        matches = [(path, tree) for path, tree in pre_trees.items() if path.name == exclude]
        total = [off for path, tree in matches for off in rule.offenders(tree, path)]
        if not matches or not total:
            where = ", ".join(str(p.relative_to(REPO_ROOT)) for p, _ in matches) or "(no walked file)"
            dead.append(f"{rule.name}: excludes row {exclude} suppresses nothing ({where})")
    return dead


def _dead_excludes_rows(extra: Sequence[_RuleLike] = ()) -> list[str]:
    """Excludes rows whose basename yields zero offenders across the walked trees."""
    dead: list[str] = []
    for rule in _all_rules():
        dead.extend(_dead_excludes_for(rule))
    for probe in extra:
        dead.extend(_dead_excludes_for(probe))
    return dead


def _walked_paths(rule: _SurfaceRuleLike) -> frozenset[pathlib.Path]:
    """The paths a rule's scope actually walks (independent of what it claims).

    Path-only: reads scope paths without parsing any AST; content-filtered scopes
    return (path, tree) pairs, only the paths are kept. No cache."""
    walked = (rule.scope or app_python_files)(exclude=getattr(rule, "excludes", frozenset()))
    return frozenset(item[0] if isinstance(item, tuple) else item for item in walked)


def _declared_paths(rule: _SurfaceRuleLike) -> frozenset[pathlib.Path] | None:
    """The surface a rule declares it governs.

    ``None`` means the rule has declared no surface at all -- that is itself a
    failure, not a license to compare the walk against itself.
    """
    surface = rule.surface
    if surface is None:
        return None
    return frozenset(surface)


def _scope_undeclared_surface(rule: _SurfaceRuleLike) -> list[str]:
    """A rule that walks a scope but declares no surface is unverifiable."""
    if rule.scope is None:
        return []
    if _declared_paths(rule) is None:
        return [
            f"{rule.name}: rule walks a scope but declares no surface; set surface= to the roots it "
            f"claims (derived from import_roots() or a named surface tuple -- never a literal path list)"
        ]
    return []


def _scope_walks_outside_claim(rule: _SurfaceRuleLike) -> list[str]:
    """Paths the rule's scope walks that lie outside its declared surface."""
    declared = _declared_paths(rule)
    if declared is None:
        return []
    walked = _walked_paths(rule)
    found: list[str] = []
    for path in sorted(p for p in walked if p not in declared):
        found.append(
            f"{rule.name}: scope walks {path.relative_to(REPO_ROOT).as_posix()} "
            f"outside its declared surface ({len(walked)} walked vs {len(declared)} claimed)"
        )
    return found


def _scope_narrows_without_admission(rule: _SurfaceRuleLike) -> list[str]:
    """A scope that differs from its declared surface with no admitted reason."""
    declared = _declared_paths(rule)
    if declared is None:
        return []
    walked = _walked_paths(rule)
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


def test_rule_scope_declares_a_surface() -> None:
    """Every rule that walks a scope must declare the surface it claims.

    An undeclared surface is unverifiable: the gate must refuse to compare the
    walk against itself. Names each offending rule.
    """
    offending: list[str] = []
    for rule in _all_rules():
        offending.extend(_scope_undeclared_surface(rule))
    assert not offending, "scope with no declared surface:\n" + "\n".join(offending)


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


class _ScopeProbe:
    """Probe rule for _walked_paths tests: configurable scope returning paths or (path, tree)."""

    def __init__(
        self,
        name: str,
        scope: Callable[..., Iterable[pathlib.Path | tuple[pathlib.Path, ast.Module]]],
        surface: tuple[pathlib.Path, ...],
        count_calls: bool = False,
    ) -> None:
        self.name = name
        self._scope = scope
        self.surface = surface
        self.excludes: frozenset[str] = frozenset()
        self._count = count_calls
        self.scope_calls: int = 0

    @property
    def scope(self) -> Callable[..., Iterable[pathlib.Path | tuple[pathlib.Path, ast.Module]]]:
        if self._count:
            self.scope_calls += 1
        return self._scope

    def trees(self) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
        return ()


def test_walked_paths_is_path_only_and_idempotent() -> None:
    """`_walked_paths` reads scope paths without parsing AST; each call walks once,
    path-only, cheap, no cache. Paths equal declared walk. Mutant: tree-returning
    scope breaks path-only contract; different path set breaks equality."""
    path = REPO_ROOT / "tests" / "invariants" / "test_rule_meta_gate.py"

    def scope(*, exclude: frozenset[str]) -> tuple[pathlib.Path, ...]:
        return (path,)

    probe = _ScopeProbe("walked-paths-memo", scope, (path,), count_calls=True)
    first = _walked_paths(probe)
    second = _walked_paths(probe)
    assert probe.scope_calls == 2, f"expected two path-only walks, got {probe.scope_calls}"
    assert first == second == _declared_paths(probe), f"walked paths are not stable: {first!r} != {second!r}"


def test_walked_paths_never_parses_ast() -> None:
    """`_walked_paths` never calls ast.parse, even for a path-only scope."""
    probe_path = REPO_ROOT / "tests" / "invariants" / "test_rule_meta_gate.py"

    # Path-only scope: returns paths, never parses AST.
    def scope(*, exclude: frozenset[str]) -> tuple[pathlib.Path, ...]:
        return (probe_path,)

    probe = _ScopeProbe("no-parse", scope, (probe_path,))
    original = ast.parse

    def raising(*args, **kwargs):
        raise AssertionError("ast.parse must not be called by the walk")

    ast.parse = raising
    try:
        walked = _walked_paths(probe)
    finally:
        ast.parse = original
    assert walked == frozenset({probe_path}), f"expected the single scope path, got: {walked!r}"


def test_walked_paths_rejects_tree_returning_scope() -> None:
    """Typed scope contract: a scope returning (path, tree) tuples is handled by
    extracting paths only; `_walked_paths` itself never warms or parses AST."""
    path = REPO_ROOT / "tests" / "invariants" / "test_rule_meta_gate.py"

    def tree_scope(*, exclude: frozenset[str]) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
        return ((path, ast.parse(read_file_text(path))),)

    probe = _ScopeProbe("tree-scope", tree_scope, (path,))
    walked = _walked_paths(probe)
    assert walked == frozenset({path}), f"expected paths only from tree scope, got: {walked!r}"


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


def _rule_named(name: str) -> Rule:
    """Fetch a real rule by name, or fail the test naming the missing rule."""
    for rule in _all_rules():
        if rule.name == name:
            return rule
    raise AssertionError(f"no rule named {name!r}; the bite target must be a real rule")


def test_arm_scope_bite_real_rule_reds_on_narrowing() -> None:
    """Bite: repoint a live rule's scope at a single subpackage of its declared surface ->
    the gate reds, naming the rule and its claimed-vs-walked counts."""
    real = _rule_named("admission-uses-no-concrete-time-or-sleep")
    mutant = dataclasses.replace(
        real,
        scope=lambda *, exclude: tree_paths_under(ADMISSION_ROOT / "sensing"),
    )
    findings = _scope_narrows_without_admission(mutant)
    assert any(
        "admission-uses-no-concrete-time-or-sleep" in o and "walked vs" in o and "claimed" in o
        for o in findings
    ), f"the gate must name the collapsed real rule, got: {findings!r}"


def test_arm_scope_bite_real_rule_reds_outside_claim() -> None:
    """Bite: repoint a live rule's scope outside its declared surface -> subset arm reds, naming the rule."""
    real = _rule_named("admission-uses-no-concrete-time-or-sleep")
    mutant = dataclasses.replace(
        real,
        scope=lambda *, exclude: tree_paths_under(TESTS_DIR),
    )
    findings = _scope_walks_outside_claim(mutant)
    assert any("admission-uses-no-concrete-time-or-sleep" in o for o in findings), (
        f"the gate must name a real rule walking outside its claim, got: {findings!r}"
    )


def _vacuous_admissions() -> list[str]:
    """An admitted narrowing whose rule still walks its whole claim suppresses nothing."""
    findings: list[str] = []
    for name, (claimed, _reason) in sorted(ADMITTED_NARROWING.items()):
        walked = _walked_paths(_rule_named(name))
        if walked == frozenset(claimed):
            findings.append(
                f"{name}: admitted narrowing but walks its whole claimed surface "
                f"({len(walked)} walked vs {len(walked)} claimed); remove the entry"
            )
    return findings


def test_every_admitted_narrowing_suppresses_a_real_narrowing() -> None:
    """An admission must excuse a real narrowing; a walk equal to its claim is dead."""
    findings = _vacuous_admissions()
    assert not findings, "vacuous admitted narrowing:\n" + "\n".join(findings)


def test_arm_scope_bite_vacuous_admission_reds() -> None:
    """Bite: an entry whose rule walks its whole claim is reported with both counts."""
    real = _rule_named("admission-uses-no-concrete-time-or-sleep")
    claimed = tuple(real.surface or ())
    ADMITTED_NARROWING[real.name] = (claimed, "planted for the bite")
    try:
        findings = _vacuous_admissions()
    finally:
        del ADMITTED_NARROWING[real.name]
    assert any(real.name in f and "walked vs" in f and "claimed" in f for f in findings), (
        f"the gate must name a planted vacuous admission, got: {findings!r}"
    )


def test_arm_scope_admitted_narrowing_passes_on_real_rule() -> None:
    """Bite: an admitted narrowing of a real rule is not flagged."""
    real = _rule_named("admission-uses-no-concrete-time-or-sleep")
    surface = tree_paths_under(ADMISSION_ROOT)
    ADMITTED_NARROWING[real.name] = (surface, "the admission core is its own sanctioned surface")
    try:
        mutant = dataclasses.replace(
            real,
            scope=lambda *, exclude: tree_paths_under(ADMISSION_ROOT / "sensing"),
        )
        assert not _scope_narrows_without_admission(mutant), "an admitted narrowing must pass"
    finally:
        del ADMITTED_NARROWING[real.name]
