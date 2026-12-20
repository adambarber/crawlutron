"""Gates and tooling in ``scripts/`` must not import the test tree.

The walk primitives moved to ``scripts/walk_primitives.py`` behind a shim, so every
remaining ``tests.*`` import here is a named, down-only exception.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from tests._walk_primitives import canonical_tree, declared_root_files, parsed_source, trees_under
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants._cache_walk_probe import spy_path_reads
from tests.rules import Registry, Rule

_SCRIPTS = REPO_ROOT / "scripts"

#: Named exceptions, each a module whose helpers the gate truly needs. Down only.
ALLOWED: dict[str, frozenset[str]] = {
    "_jscpd_pair_resolution.py": frozenset({"tests._support._jscpd_report_types"}),
    "bench_spill_setup.py": frozenset({"tests._fetch_doubles"}),
    "coverage_floor_gate.py": frozenset({"tests.invariants._coverage_floors"}),
    "coverage_gate.py": frozenset({"tests.invariants._coverage_floors"}),
    "gen_gate_exemptions.py": frozenset({"tests.invariants.test_rule_meta_gate"}),
    "gen_ssrf_symbol_index.py": frozenset({"tests._workflow_documents"}),
    "jscpd_gate.py": frozenset({"tests._support._jscpd_report_types"}),
    "jscpd_sweep.py": frozenset({"tests._support._jscpd_report_types"}),
    "release/image.py": frozenset({"tests._support._image_types"}),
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


def _scripts_trees(*, exclude: frozenset[str] = frozenset()) -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """Every scripts module with its canonical tree; no owner file is exempt."""
    del exclude
    return trees_under(_SCRIPTS)


def _unledgered_imports(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Test-tree imports in one scripts module that the named ledger does not excuse."""
    relative = path.relative_to(_SCRIPTS).as_posix()
    extra = sorted(_test_tree_imports(tree) - ALLOWED.get(relative, frozenset()))
    return [f"scripts/{relative} imports {extra}"] if extra else []


SCRIPTS_IMPORT_BOUNDARY = Rule(
    name="scripts-do-not-import-the-test-tree",
    find=_unledgered_imports,
    summary=(
        "a scripts/ module imports the test tree; host the helper in scripts/ or utils/ "
        "and keep any ledger row down only"
    ),
    scope=_scripts_trees,
    surface=declared_root_files("scripts"),
    proof_path=_SCRIPTS / "_synthetic.py",
    bite=lambda: ("from tests._walk_primitives import discovered_files\n",),
    clean=lambda: ("import ast\n\nfrom utils.paths import REPO_ROOT\nroot = REPO_ROOT\n",),
)

SCRIPTS_RULES = Registry((SCRIPTS_IMPORT_BOUNDARY,))
test_scripts_rules_clean, test_scripts_rules_bite = SCRIPTS_RULES.as_tests()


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
    dynamic_source = "import importlib\nmod = importlib.import_module('tests._support._jscpd_report_types')\n"
    dynamic = parsed_source(dynamic_source)
    assert _test_tree_imports(dynamic) == {"tests._support._jscpd_report_types"}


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


def test_scripts_scope_reuses_warm_trees_without_rereading(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills restoring canonical_tree in _scripts_trees: a repeat scripts scope reads no file."""
    import scripts.walk_primitives as door

    root = tmp_path / "scripts"
    root.mkdir()
    module = root / "mod.py"
    module.write_text("value = 1\n", encoding="utf-8")
    monkeypatch.setattr("tests.invariants.test_scripts_import_boundary._SCRIPTS", root)
    door.clear_tree_cache()
    try:
        cold = _scripts_trees()
        reads = spy_path_reads(monkeypatch)
        warm = _scripts_trees()
        assert not reads, f"the scripts scope re-read {len(reads)} file(s): {reads}"
        assert warm[0][1] is cold[0][1]
    finally:
        door.clear_tree_cache()


def test_a_builtin_dunder_import_is_detected() -> None:
    """BYPASS: the ``__import__`` name form is a dynamic import too, not only the module one."""
    source = parsed_source("mod = __import__('tests._support._jscpd_report_types')\n")
    assert _test_tree_imports(source) == {"tests._support._jscpd_report_types"}


def test_a_literal_import_call_through_another_helper_is_quiet() -> None:
    """BOUNDARY: a tests-shaped literal handed to a non-import helper is not an import."""
    source = parsed_source("from somewhere import loader\nmod = loader('tests._support._doors')\n")
    assert not _test_tree_imports(source)


def test_the_ledger_row_is_path_exact_not_name_wide() -> None:
    """BYPASS: an allowed import stays an offender in a module the ledger never names."""
    source = parsed_source("from tests._support._jscpd_report_types import RECORD\n")
    assert _unledgered_imports(source, _SCRIPTS / "_jscpd_pair_resolution.py") == []
    assert _unledgered_imports(source, _SCRIPTS / "other_tool.py")


def test_a_nested_ledger_row_matches_only_its_own_path() -> None:
    """BOUNDARY: release/image.py's row must not admit a top-level image.py."""
    source = parsed_source("from tests._support._image_types import ImageRef\n")
    assert _unledgered_imports(source, _SCRIPTS / "release" / "image.py") == []
    assert _unledgered_imports(source, _SCRIPTS / "image.py")


def test_a_ledgered_module_still_reports_an_unlisted_import() -> None:
    """MUTANT: the ledger subtracts per module, never as a union of every row."""
    source = parsed_source(
        "from tests._support._jscpd_report_types import A\nfrom tests._walk_primitives import B\n"
    )
    offenders = _unledgered_imports(source, _SCRIPTS / "_jscpd_pair_resolution.py")
    assert len(offenders) == 1
    assert "tests._walk_primitives" in offenders[0]
