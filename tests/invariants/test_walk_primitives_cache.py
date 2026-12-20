"""The suite's memoized walk helpers serve repeat asks from one cached result."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests._walk_primitives import import_roots, package_roots, trees_under
from tests._walk_trees import app_trees
from tests.invariants._cache_walk_probe import assert_repeat_call_skips_the_walk
from tests.invariants._doc_symbols import _app_symbol_definitions
from tests.trees import test_tree_module_names as _test_tree_module_names


def test_package_roots_returns_same_object_twice():
    """Two calls to package_roots() must return the exact same object."""
    assert package_roots() is package_roots()


def test_import_roots_is_memoized_without_clearing_the_cache():
    """A repeat ask reuses the first derivation; no test invalidates it for others."""
    assert import_roots() is import_roots()


def test_app_trees_is_memoized_without_clearing_the_cache():
    """The metric collectors share one app-tree result across every ask."""
    assert app_trees() is app_trees()


def test_trees_under_walks_a_fresh_directory_once(tmp_path: Path) -> None:
    """Kills M5: a repeat call reuses the cached path walk and the canonical tree object."""
    (tmp_path / "sample.py").write_text("value = 1\n", encoding="utf-8")
    trees = assert_repeat_call_skips_the_walk(lambda: trees_under(tmp_path))
    assert len(trees) == 1
    assert trees_under(tmp_path)[0][1] is trees[0][1]


def test_tree_module_names_is_memoized_without_clearing_the_cache():
    """The test-tree name set is one object for the whole process."""
    assert _test_tree_module_names() is _test_tree_module_names()


def test_app_symbol_definitions_is_memoized():
    """The ~200-module symbol walk runs once: a repeat ask is the same full mapping."""
    definitions = _app_symbol_definitions()
    assert _app_symbol_definitions() is definitions
    assert definitions["CrawlerSettings"] == frozenset({"packages/core/src/crawlutron/config/settings.py"})


_EXPECTED_RESULT_CACHES: tuple[tuple[str, str, str], ...] = (
    ("tests._walk_resolution", "module_name", "str"),
    ("tests._walk_trees", "_app_files", "tuple"),
    ("tests.invariants._timing_surface", "surface_paths", "tuple"),
    ("tests.invariants._shared", "_app_names", "set"),
    ("tests.invariants._doc_symbols", "_app_symbol_definitions", "dict"),
    ("tests.trees", "test_tree_module_names", "frozenset"),
    ("tests.invariants.test_interfaces", "_app_announced_names", "frozenset"),
    ("tests.invariants.test_tree_vocabulary", "_reference_index", "dict"),
    ("tests.invariants.test_readme_command_contract", "_cached_run", "tuple"),
    ("tests.invariants.test_settings_field_readers", "_field_walker_frames", "frozenset"),
    ("tests.invariants.test_browser_cookies_read_through_accessors", "_owner_relative", "str"),
    ("tests.invariants.test_browser_cookies_read_through_accessors", "_owner_path", "Path"),
)


def _fill_result_cache(module_name: str, attribute: str, scratch: Path) -> object:
    """Populate one expected test-suite result/path cache through its real function."""
    import importlib

    from tests.chokepoint_paths import REPO_ROOT
    from tests.invariants._shared import _app_tree_key

    module = importlib.import_module(module_name)
    fill = getattr(module, attribute)
    key = (module_name, attribute)
    if key == ("tests._walk_resolution", "module_name"):
        return fill(REPO_ROOT / "packages/core/src/crawlutron/__init__.py")
    if key == ("tests._walk_trees", "_app_files"):
        return fill(frozenset())
    if key == ("tests.invariants._shared", "_app_names"):
        return fill(_app_tree_key())
    if key == ("tests.invariants.test_readme_command_contract", "_cached_run"):
        return fill("builtins:print", (), str(scratch))
    if key == ("tests.invariants.test_settings_field_readers", "_field_walker_frames"):
        return fill(str(REPO_ROOT / "tests/invariants/_cache_walk_probe.py"))
    if key in {
        ("tests.invariants._timing_surface", "surface_paths"),
        ("tests.invariants._doc_symbols", "_app_symbol_definitions"),
        ("tests.trees", "test_tree_module_names"),
        ("tests.invariants.test_interfaces", "_app_announced_names"),
        ("tests.invariants.test_tree_vocabulary", "_reference_index"),
        ("tests.invariants.test_browser_cookies_read_through_accessors", "_owner_relative"),
        ("tests.invariants.test_browser_cookies_read_through_accessors", "_owner_path"),
    }:
        return fill()
    raise AssertionError(f"no filler for registered result cache {key}")


@pytest.mark.parametrize(("module_name", "attribute", "return_type"), _EXPECTED_RESULT_CACHES)
def test_result_cache_owner_spares_each_entry_by_scope(
    tmp_path: Path, module_name: str, attribute: str, return_type: str
) -> None:
    """Kills per-entry drop M40-M51 and scope flip M36: each result cache spared scoped/full."""
    import importlib

    from crawlutron.runtime import process_state
    from tests._walk_primitives import _RESULT_CACHE_ATTRS, _RESULT_CACHE_OWNER

    assert (module_name, attribute) in _RESULT_CACHE_ATTRS, f"registry dropped {module_name}.{attribute}"
    module = importlib.import_module(module_name)
    cache = getattr(module, attribute)
    process_state.reset_all_process_state()
    assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is False
    result = _fill_result_cache(module_name, attribute, tmp_path)
    assert isinstance(result, Path) if return_type == "Path" else type(result).__name__ == return_type
    assert cache.cache_info().currsize > 0, f"{module_name}.{attribute} never filled"
    assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is True
    process_state.reset_all_process_state(per_test_only=True)
    assert cache.cache_info().currsize > 0, f"scoped reset dropped {module_name}.{attribute}"
    assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is True
    process_state.reset_all_process_state()
    assert cache.cache_info().currsize == 0, f"full reset left {module_name}.{attribute}"
    assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is False


def test_result_cache_owner_probe_and_reset_handle_all_entries(tmp_path: Path) -> None:
    """Kills M37, M38 and M39: reset no-op, probe lies, and roster drift for the result registry."""
    from crawlutron.runtime import process_state
    from tests._walk_primitives import _RESULT_CACHE_ATTRS, _RESULT_CACHE_OWNER, _loaded_result_caches

    expected = {(module_name, attribute) for module_name, attribute, _ in _EXPECTED_RESULT_CACHES}
    assert set(_RESULT_CACHE_ATTRS) == expected, "result registry drifted from the expected roster"
    process_state.reset_all_process_state()
    assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is False
    for module_name, attribute in _RESULT_CACHE_ATTRS:
        _fill_result_cache(module_name, attribute, tmp_path)
    assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is True
    assert all(cached.cache_info().currsize for cached in _loaded_result_caches())
    process_state.reset_all_process_state()
    assert all(cached.cache_info().currsize == 0 for cached in _loaded_result_caches())
    assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is False


_EXPECTED_WALK_CACHES: tuple[tuple[str, str, str], ...] = (
    ("tests._walk_readers", "local_subtree", "tuple"),
    ("tests._walk_readers", "local_calls", "tuple"),
    ("tests._walk_resolution", "_import_bindings", "dict"),
    ("tests._walk_trees", "_app_trees", "tuple"),
    ("tests.invariants._shared", "_module_definition_index_cached", "dict"),
    ("tests.invariants._registry_machinery", "_tree_definitions", "dict"),
    ("tests.invariants._lifecycle_door", "door_modules", "tuple"),
    ("tests.invariants._lifecycle_door", "door_exports", "tuple"),
    ("tests.invariants._timing_surface", "test_trees", "tuple"),
    ("tests.invariants._clock_family", "suite_trees", "tuple"),
    ("tests.invariants.test_env_documentation", "_app_and_scripts_sources", "list"),
    ("tests.invariants.test_loop_blocking", "_atwin_twins", "frozenset"),
    ("tests.invariants.test_loop_blocking", "_offloaded_nodes", "frozenset"),
    ("tests.invariants.test_loop_blocking", "_blocking_sites", "tuple"),
    ("tests.invariants.test_loop_blocking", "_blocking_sites_of_tree", "tuple"),
    ("tests.invariants.test_no_timing_assertions", "_clock_parts", "tuple"),
    ("tests.invariants.test_registry_robots", "_source_and_literals", "tuple"),
    ("tests.test_metrics_budget", "_candidates", "list"),
    ("utils.paths", "python_bearing_roots", "tuple"),
)


def _fill_walk_cache(module_name: str, attribute: str) -> object:
    """Populate one expected walk/AST cache through its real function."""
    import ast
    import importlib

    from scripts import walk_primitives as script_walk
    from tests.chokepoint_paths import REPO_ROOT

    module = importlib.import_module(module_name)
    fill = getattr(module, attribute)
    tree = ast.parse("def f(x):\n    time.sleep(1)\n    return x\n")
    function = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef))
    sample = REPO_ROOT / "scripts" / "walk_primitives.py"
    key = (module_name, attribute)
    if key in {
        ("tests._walk_readers", "local_subtree"),
        ("tests._walk_readers", "local_calls"),
        ("tests._walk_resolution", "_import_bindings"),
        ("tests.invariants._registry_machinery", "_tree_definitions"),
        ("tests.invariants.test_loop_blocking", "_atwin_twins"),
        ("tests.invariants.test_loop_blocking", "_offloaded_nodes"),
        ("tests.invariants.test_no_timing_assertions", "_clock_parts"),
        ("tests.test_metrics_budget", "_candidates"),
    }:
        return fill(tree)
    if key == ("tests._walk_trees", "_app_trees"):
        return fill(frozenset())
    if key == ("tests.invariants._shared", "_module_definition_index_cached"):
        return fill(((sample, script_walk.canonical_tree(sample)),))
    if key == ("tests.invariants._lifecycle_door", "door_modules"):
        return fill((sample,))
    if key == ("tests.invariants._lifecycle_door", "door_exports"):
        return fill(((sample, script_walk.canonical_tree(sample)),))
    if key == ("tests.invariants.test_loop_blocking", "_blocking_sites"):
        return fill(tree, sample)
    if key == ("tests.invariants.test_loop_blocking", "_blocking_sites_of_tree"):
        return fill(sample, tree)
    if key == ("tests.invariants.test_registry_robots", "_source_and_literals"):
        return fill(function)
    if key in {
        ("tests.invariants._timing_surface", "test_trees"),
        ("tests.invariants._clock_family", "suite_trees"),
        ("tests.invariants.test_env_documentation", "_app_and_scripts_sources"),
        ("utils.paths", "python_bearing_roots"),
    }:
        return fill()
    raise AssertionError(f"no filler for registered walk cache {key}")


@pytest.mark.parametrize(("module_name", "attribute", "return_type"), _EXPECTED_WALK_CACHES)
def test_walk_cache_entry_is_cleared_by_reset(module_name: str, attribute: str, return_type: str) -> None:
    """Kills per-entry walk drop W01-W19: every walk cache clears on scoped reset."""
    import importlib

    from crawlutron.runtime import process_state
    from tests._walk_primitives import _WALK_CACHE_ATTRS

    assert (module_name, attribute) in _WALK_CACHE_ATTRS, f"registry dropped {module_name}.{attribute}"
    module = importlib.import_module(module_name)
    cache = getattr(module, attribute)
    process_state.reset_all_process_state()
    assert process_state.owner_has_state("tests._walk_primitives") is False
    result = _fill_walk_cache(module_name, attribute)
    assert type(result).__name__ == return_type, f"{module_name}.{attribute} returned {type(result).__name__}"
    assert cache.cache_info().currsize > 0, f"{module_name}.{attribute} never filled"
    assert process_state.owner_has_state("tests._walk_primitives") is True
    process_state.reset_all_process_state(per_test_only=True)
    assert cache.cache_info().currsize == 0, f"scoped reset left {module_name}.{attribute}"
    assert process_state.owner_has_state("tests._walk_primitives") is False


def test_walk_cache_registry_has_expected_roster() -> None:
    """Kills roster drift: the explicit walk registry equals the independent expected list."""
    from tests._walk_primitives import _WALK_CACHE_ATTRS

    assert set(_WALK_CACHE_ATTRS) == {(m, a) for m, a, _ in _EXPECTED_WALK_CACHES}
    assert len(_WALK_CACHE_ATTRS) == len(_EXPECTED_WALK_CACHES)


def test_walk_membership_model_modules_is_a_session_discovery_cache() -> None:
    """Kills M29: module discovery holds ModuleTypes, not ASTs, and is outside walk reset."""
    from crawlutron.runtime import process_state
    from tests import _walk_membership

    process_state.reset_all_process_state()
    modules = _walk_membership._model_modules()
    process_state.reset_all_process_state()
    assert _walk_membership._model_modules() is modules


def test_streamed_trees_evicts_subroot_node_cache_entries(tmp_path: Path) -> None:
    """Kills M13: nodes_of on a sub-root inside the stream leaves no cache residue."""
    import ast

    from crawlutron.runtime import process_state
    from tests import _walk_primitives as walk
    from tests._walk_primitives import _streamed_trees

    process_state.reset_all_process_state()
    sample = tmp_path / "sample.py"
    sample.write_text("def f():\n    return 1\n", encoding="utf-8")
    for _path, tree in _streamed_trees((sample,)):
        function = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef))
        walk.nodes_of(function)
        walk.parent_map(function)
        walk._narrow(function, "probe", ast.Name)
        assert function in walk._NODES_BY_ROOT
    assert not (walk._NODES_BY_ROOT or walk._PARENTS_BY_ROOT or walk._NODES_BY_KIND)
