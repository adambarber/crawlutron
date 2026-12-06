"""Gates and tooling in ``scripts/`` must not import the test tree.

The walk primitives moved to ``scripts/walk_primitives.py`` behind a shim, so every
remaining ``tests.*`` import here is a named, down-only exception.
"""

from __future__ import annotations

import ast

from tests._walk_primitives import canonical_tree, declared_root_files, parsed_source
from tests.chokepoint_paths import REPO_ROOT

_SCRIPTS = REPO_ROOT / "scripts"

#: Named exceptions, each a module whose helpers the gate truly needs. Down only.
ALLOWED: dict[str, frozenset[str]] = {
    "_jscpd_pair_resolution.py": frozenset({"tests._support._jscpd_report_types"}),
    "agent_review.py": frozenset({"tests._support._review_contract"}),
    "bench_spill_setup.py": frozenset({"tests._fetch_doubles"}),
    "coverage_floor_gate.py": frozenset({"tests.invariants._coverage_floors"}),
    "coverage_gate.py": frozenset({"tests.invariants._coverage_floors"}),
    "gen_gate_exemptions.py": frozenset({"tests.invariants.test_rule_meta_gate"}),
    "gen_ssrf_symbol_index.py": frozenset({"tests._workflow_documents"}),
    "jscpd_gate.py": frozenset({"tests._support._jscpd_report_types"}),
    "jscpd_sweep.py": frozenset({"tests._support._jscpd_report_types"}),
    "release/image.py": frozenset({"tests._support._image_types"}),
    "review_probes.py": frozenset({"tests._support._review_contract"}),
    "review_registry.py": frozenset({"tests._support._review_contract"}),
    "review_support.py": frozenset({"tests._support._review_contract"}),
    "review_verdict_bounds.py": frozenset({"tests._support._review_contract"}),
    "test_inventory.py": frozenset({"tests.chokepoint_walks"}),
}

_DYNAMIC_IMPORTERS = frozenset({"__import__", "import_module"})


def _dynamic_name(func: ast.expr) -> str | None:
    """The called import helper's bare name, or None for any other call."""
    if isinstance(func, ast.Name) and func.id in _DYNAMIC_IMPORTERS:
        return func.id
    if isinstance(func, ast.Attribute) and func.attr in _DYNAMIC_IMPORTERS:
        return func.attr
    return None


def _test_tree_imports(tree: ast.Module) -> set[str]:
    """Every dotted ``tests`` module named by a static import or a literal import call."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] == "tests":
                found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names if alias.name.split(".")[0] == "tests")
        elif (
            isinstance(node, ast.Call)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and node.args[0].value.split(".")[0] == "tests"
            and _dynamic_name(node.func)
        ):
            found.add(node.args[0].value)
    return found


def _live_imports() -> dict[str, frozenset[str]]:
    """``scripts``-relative path -> the test modules it imports, straight off the tree."""
    live: dict[str, frozenset[str]] = {}
    for path in declared_root_files("scripts"):
        imported = _test_tree_imports(canonical_tree(path))
        if imported:
            live[path.relative_to(_SCRIPTS).as_posix()] = frozenset(imported)
    return live


def test_no_scripts_module_adds_a_test_tree_import() -> None:
    """RED on a new ``tests.*`` import in any scripts module outside the named ledger."""
    live = _live_imports()
    offenders = sorted(
        f"scripts/{relative} imports {sorted(modules - ALLOWED.get(relative, frozenset()))}"
        for relative, modules in live.items()
        if modules - ALLOWED.get(relative, frozenset())
    )
    assert not offenders, (
        "scripts must not import the test tree; use utils.paths or scripts/walk_primitives: "
        + "; ".join(offenders)
    )


def test_the_ledger_names_only_live_imports() -> None:
    """DOWN only: a row whose import is gone is stale surface, so it must be deleted."""
    live = _live_imports()
    stale = sorted(
        f"scripts/{relative} imports {sorted(modules - live.get(relative, frozenset()))}"
        for relative, modules in ALLOWED.items()
        if modules - live.get(relative, frozenset())
    )
    assert not stale, "ledger rows name imports the tree no longer makes; delete them: " + "; ".join(stale)


def test_a_planted_test_tree_import_is_detected() -> None:
    """Failure matrix: from-import, plain import, and a literal import helper all RED."""
    from_import = parsed_source("from tests._walk_primitives import discovered_files\n")
    assert _test_tree_imports(from_import) == {"tests._walk_primitives"}
    plain = parsed_source("import tests.chokepoint_walks\n")
    assert _test_tree_imports(plain) == {"tests.chokepoint_walks"}
    dynamic_source = "import importlib\nmod = importlib.import_module('tests._support._review_contract')\n"
    dynamic = parsed_source(dynamic_source)
    assert _test_tree_imports(dynamic) == {"tests._support._review_contract"}


def test_the_doors_and_stdlib_stay_quiet() -> None:
    """QUIET side: the sanctioned doors, stdlib and first-party packages are not the test tree."""
    quiet = parsed_source(
        "import ast\n"
        "from scripts.walk_primitives import discovered_files\n"
        "from utils.paths import REPO_ROOT\n"
    )
    assert not _test_tree_imports(quiet)


def test_a_local_relative_import_is_not_a_test_tree_import() -> None:
    """QUIET: ``from . import x`` carries no module name, and a sibling is not ``tests``."""
    relative = parsed_source("from . import helpers\nfrom tests_helpers import gate\n")
    assert not _test_tree_imports(relative)
