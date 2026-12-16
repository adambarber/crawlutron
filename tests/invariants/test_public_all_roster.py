"""The ``__all__`` roster itself: one literal statement of a public surface.

Exactness, not shape, tree-wide: every declared name is bound by its module (#2221),
no roster repeats a name or drifts out of order, and no alias sits beside its home.
"""

from __future__ import annotations

import ast
import pathlib

from crawlutron import deployment
from crawlutron.orchestration import engine
from tests._walk_primitives import python_bearing_roots
from tests.chokepoint_paths import REPO_ROOT, TESTS_DIR, relative_posix
from tests.chokepoint_walks import assignment_targets, trees_under
from tests.invariants._shared import _declared_public_symbols, all_entries


def _top_level_bindings(tree: ast.Module) -> set[str]:
    """Every name a module binds at top level: declarations and imports alike."""
    bound: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.TypeAlias):
            bound.add(node.name.id)
        elif isinstance(node, ast.Assign):
            bound.update(target.id for target in assignment_targets(node) if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            bound.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound.add(alias.asname or alias.name.rsplit(".", 1)[-1])
    return bound


def _declaring_trees() -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """Every module in every python-bearing root, tests and scripts included."""
    return tuple(tree for root in python_bearing_roots() for tree in trees_under(REPO_ROOT / root))


def _all_value(tree: ast.Module) -> ast.expr | None:
    """The single ``__all__`` assignment's value, or None when the module has no one home for it."""
    values = [
        node.value
        for node in tree.body
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets)
        )
        or (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "__all__"
        )
    ]
    return values[0] if len(values) == 1 else None


def _phantom_all_offenders(trees: tuple[tuple[pathlib.Path, ast.Module], ...] | None = None) -> list[str]:
    """An ``__all__`` entry the module never binds exports a name nobody can import:
    the promise is stated and the symbol does not exist."""
    offenders: list[str] = []
    for path, tree in _declaring_trees() if trees is None else trees:
        declared = _declared_public_symbols(tree)
        if declared is None:
            continue
        bound = _top_level_bindings(tree)
        offenders.extend(
            f"{relative_posix(path)}: __all__ names {name}, which the module never binds"
            for name in sorted(declared - bound)
        )
    return offenders


def test_every_all_entry_names_a_bound_symbol():
    assert not (offenders := _phantom_all_offenders()), "; ".join(offenders)


def test_the_phantom_all_detector_bites():
    """The gate reds on a declared-but-unbound entry and stays quiet on a real one."""
    planted = ((REPO_ROOT / "tests/_bite_probe.py", ast.parse('__all__ = ["Ghost"]\n')),)
    assert _phantom_all_offenders(planted) == [
        "tests/_bite_probe.py: __all__ names Ghost, which the module never binds"
    ]
    quiet = (
        (REPO_ROOT / "tests/_bite_probe.py", ast.parse('__all__ = ["Real"]\n\n\nclass Real:\n    pass\n')),
    )
    assert _phantom_all_offenders(quiet) == []


def test_a_computed_all_member_declares_nothing():
    """A computed member makes the roster no declaration at all: reading only the literal
    names would check some and silently skip the rest. Mutant: accept the literal subset."""
    assert _declared_public_symbols(ast.parse('__all__ = [*OTHER, "Real"]\n')) is None
    assert _declared_public_symbols(ast.parse('__all__ = ["Real"]\n')) == {"Real"}


def test_the_sdk_mirror_roster_is_the_classes_the_module_owns():
    """A derived roster is invisible to the literal-roster gates, so two independent
    derivations pin it: the classes the mirror module defines and the model classes the
    facade publishes. Mutant: drop a class from the mirror or from the facade roster.
    """
    from pydantic import BaseModel

    import crawlutron_sdk
    import crawlutron_sdk.models as mirror

    owned = {
        name
        for name, value in vars(mirror).items()
        if isinstance(value, type)
        and getattr(value, "__module__", "") == mirror.__name__
        and not name.startswith("_")
    }
    assert set(mirror.__all__) == owned
    published: set[str] = set()
    for name in crawlutron_sdk.__all__:
        value = getattr(crawlutron_sdk, name)
        if isinstance(value, type) and issubclass(value, BaseModel):
            published.add(name)
    assert published == owned


def _all_order_offenders(trees: tuple[tuple[pathlib.Path, ast.Module], ...] | None = None) -> list[str]:
    """``__all__`` is one sorted, duplicate-free literal list: a surface edited by hand
    drifts order-first, and a repeat is invisible to any set comparison.
    Mutant: plant ``"Zealot"`` ahead of a sorted list."""
    offenders: list[str] = []
    for path, tree in _declaring_trees() if trees is None else trees:
        names = all_entries(_all_value(tree))
        if names is None:
            continue
        relative = relative_posix(path)
        offenders.extend(
            f"{relative}: __all__ repeats {name}" for name in sorted({n for n in names if names.count(n) > 1})
        )
        if names != sorted(names):
            offenders.append(f"{relative}: __all__ is not sorted")
    return offenders


def test_every_all_is_sorted_and_duplicate_free():
    assert not (offenders := _all_order_offenders()), "; ".join(offenders)


def test_the_roster_walk_reaches_the_test_tree():
    """The default walk is every python-bearing root, so a tests-only roster is checked.
    Mutant: derive the walk from the shipped import roots again.
    """
    roots = {path.relative_to(REPO_ROOT).parts[0] for path, _ in _declaring_trees()}
    assert TESTS_DIR.name in roots


def test_the_all_order_detector_bites():
    """The gate reds on an unsorted and a repeated entry, and stays quiet on a sorted one."""
    unsorted = ((REPO_ROOT / "tests/_bite_probe.py", ast.parse('__all__ = ["B", "A"]\n')),)
    assert _all_order_offenders(unsorted) == ["tests/_bite_probe.py: __all__ is not sorted"]
    repeated = ((REPO_ROOT / "tests/_bite_probe.py", ast.parse('__all__ = ["A", "A"]\n')),)
    assert _all_order_offenders(repeated) == ["tests/_bite_probe.py: __all__ repeats A"]
    quiet = ((REPO_ROOT / "tests/_bite_probe.py", ast.parse('__all__ = ["A", "B"]\n')),)
    assert _all_order_offenders(quiet) == []


def test_engine_exposes_no_robots_reexport_aliases() -> None:
    """The live robots doors are imported from their true home."""
    for name in (
        "RobotsMatcher",
        "load_robots_rules",
        "cached_sitemaps",
        "purge_robots_cache",
        "robots_cache",
    ):
        assert not hasattr(engine, name), name


def test_deployment_exposes_no_unused_error_type() -> None:
    """The deployment module reports usage, not an unused exception."""
    assert not hasattr(deployment, "DockerUnavailable")
