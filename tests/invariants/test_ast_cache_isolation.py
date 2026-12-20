"""Red-first test: AST cache returns isolated copies with metadata.

Each caller receives an independent copy of the _parsed_copy AST carrying the
cache key's ingredients: source SHA-256 and AST schema version.
"""

import ast
from pathlib import Path

import pytest

import tests._walk_primitives as walk_primitives
import tests.invariants.test_env_documentation as env_docs
import tests.invariants.test_loop_blocking as loop_blocking
import tests.invariants.test_no_timing_assertions as timing_gate
import tests.invariants.test_registry_robots as registry_robots
import tests.test_metrics_budget as metrics_budget
from scripts import walk_primitives as script_walk
from tests._walk_primitives import _PARSE_CACHE, _RESULT_CACHE_OWNER, _parsed_copy
from tests._walk_readers import local_calls, local_subtree
from tests._walk_resolution import _import_bindings
from tests._walk_trees import _app_trees
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants import _clock_family, _lifecycle_door, _registry_machinery, _shared, _timing_surface
from utils.paths import python_bearing_roots


def test_ast_cache_returns_isolated_copies_with_metadata():
    """Each call to _parsed_copy() for the same file must return a distinct object
    carrying metadata, and mutating one must not affect the other.
    """
    # Pick a stable test file
    test_file = REPO_ROOT / "scripts" / "walk_primitives.py"

    # Parse twice - should get two independent copies
    tree1 = _parsed_copy(test_file)
    tree2 = _parsed_copy(test_file)

    # They must be different objects (isolated copies)
    assert tree1 is not tree2, "_parsed_copy() must return isolated copies, not shared object"

    # Both must be ast.Module instances
    assert isinstance(tree1, ast.Module)
    assert isinstance(tree2, ast.Module)

    # Both must carry metadata attributes
    assert hasattr(tree1, "_cache_metadata"), "tree1 missing _cache_metadata"
    assert hasattr(tree2, "_cache_metadata"), "tree2 missing _cache_metadata"

    # Metadata must identify the content and the AST schema it was parsed under
    meta1 = tree1._cache_metadata
    meta2 = tree2._cache_metadata

    assert "source_sha256" in meta1, "metadata missing source_sha256"
    assert "ast_schema_version" in meta1, "metadata missing ast_schema_version"

    # Metadata must be equal for same source (same canonical tree)
    assert meta1["source_sha256"] == meta2["source_sha256"]
    assert meta1["ast_schema_version"] == meta2["ast_schema_version"]

    # Structural equality via ast.dump
    assert ast.dump(tree1) == ast.dump(tree2), "copies must be structurally identical"


def test_ast_cache_mutation_isolation():
    """Mutating one caller's tree must not affect another caller's tree."""
    test_file = REPO_ROOT / "scripts" / "walk_primitives.py"

    tree1 = _parsed_copy(test_file)
    tree2 = _parsed_copy(test_file)

    # Record initial structure
    initial_dump1 = ast.dump(tree1)
    initial_dump2 = ast.dump(tree2)

    # Mutate tree1 by adding a bogus node (this should not affect tree2)
    # We add a constant expression to the body - this is a structural mutation
    bogus_node = ast.Expr(value=ast.Constant(value="MUTATED", lineno=99999))
    tree1.body.append(bogus_node)

    # tree2 must be unchanged
    assert ast.dump(tree2) == initial_dump2, "tree2 was corrupted by tree1's mutation"

    # tree1 must show the mutation
    assert ast.dump(tree1) != initial_dump1, "tree1 mutation not reflected"


def test_ast_cache_canonical_tree_stored_once(tmp_path: Path) -> None:
    """A fresh source is stored once; the shared cache is never evicted."""
    from crawlutron.runtime import process_state

    process_state.reset_all_process_state()
    test_file = tmp_path / "unique_module.py"
    test_file.write_text("value = 1\n", encoding="utf-8")
    before = len(_PARSE_CACHE)

    _parsed_copy(test_file)
    after_first = len(_PARSE_CACHE)
    _parsed_copy(test_file)

    assert after_first == before + 1
    assert len(_PARSE_CACHE) == after_first


def test_ast_cache_different_sources_different_entries(tmp_path: Path) -> None:
    """Two fresh sources add two entries without clearing the shared cache."""
    from crawlutron.runtime import process_state

    process_state.reset_all_process_state()
    first = tmp_path / "one.py"
    second = tmp_path / "two.py"
    first.write_text("a = 1\n", encoding="utf-8")
    second.write_text("b = 2\n", encoding="utf-8")
    before = len(_PARSE_CACHE)

    _parsed_copy(first)
    _parsed_copy(second)

    assert len(_PARSE_CACHE) == before + 2


import json
import os
import subprocess
import sys

from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import read_file_text


def _run_python(code: str, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Run a probe script in a fresh interpreter; the worker role env is cleared."""
    env = {**os.environ, "PYTEST_XDIST_WORKER": "", **(extra or {})}
    return run_cmd([sys.executable, "-c", code], cwd=REPO_ROOT, env=env)


def _import_probe(module: str) -> dict[str, str]:
    """Import one module in a fresh interpreter and return its KEY=VALUE report."""
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        f"import {module}\n"
        "from scripts import walk_primitives\n"
        "print('PARSE_CACHE=' + str(len(walk_primitives._PARSE_CACHE)))\n"
    )
    proc = _run_python(code)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    values: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        key, separator, value = line.partition("=")
        if separator and key.replace("_", "").isalnum():
            values[key] = value.strip()
    assert "PARSE_CACHE" in values, proc.stdout + proc.stderr
    return values


def _pytest_probe(tmp_path: Path, args: list[str]) -> dict[str, int]:
    """Run pytest in a fresh interpreter and return selected count, caches, exit status."""
    report = tmp_path / "probe-report.json"
    code = (
        "import json, os, sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "import pytest\n"
        "from scripts import walk_primitives\n"
        "class Probe:\n"
        "    def __init__(self): self.report = {}\n"
        "    def pytest_collection_finish(self, session):\n"
        "        self.report['selected'] = len(session.items)\n"
        "        self.report['collection_cache'] = len(walk_primitives._PARSE_CACHE)\n"
        "    @pytest.hookimpl(hookwrapper=True)\n"
        "    def pytest_runtest_teardown(self, item):\n"
        "        from tests import _walk_primitives as walk\n"
        "        self.report['teardown_parse'] = len(walk_primitives._PARSE_CACHE)\n"
        "        self.report['teardown_nodes'] = (\n"
        "            len(walk._NODES_BY_ROOT) + len(walk._PARENTS_BY_ROOT) + len(walk._NODES_BY_KIND)\n"
        "        )\n"
        "        self.report['teardown_tree'] = walk_primitives._tree_paths_under.cache_info().currsize\n"
        "        yield\n"
        "    def pytest_sessionfinish(self, session, exitstatus):\n"
        "        code = exitstatus.value if hasattr(exitstatus, 'value') else exitstatus\n"
        "        self.report['exitstatus'] = int(code)\n"
        "        self.report['session_cache'] = len(walk_primitives._PARSE_CACHE)\n"
        "        from tests import _walk_primitives as walk\n"
        "        self.report['node_caches'] = (\n"
        "            len(walk._NODES_BY_ROOT) + len(walk._PARENTS_BY_ROOT) + len(walk._NODES_BY_KIND)\n"
        "        )\n"
        "        self.report['tree_cache'] = walk_primitives._tree_paths_under.cache_info().currsize\n"
        "        self.report['derived_caches'] = sum(\n"
        "            cache.cache_info().currsize for cache in walk._loaded_caches()\n"
        "        )\n"
        "        with open(os.environ['PROBE_REPORT'], 'w', encoding='utf-8') as handle:\n"
        "            json.dump(self.report, handle)\n"
        f"pytest.main({args!r}, plugins=[Probe()])\n"
    )
    proc = _run_python(code, {"PROBE_REPORT": str(report)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert report.is_file(), proc.stdout + proc.stderr
    parsed: dict[str, int] = json.loads(read_file_text(report))
    return parsed


def test_importing_the_hygiene_gate_parses_no_tree() -> None:
    """Importing an invariant gate must not parse one whole tree into the worker."""
    values = _import_probe("tests.invariants.test_test_hygiene")
    assert int(values["PARSE_CACHE"]) == 0, f"import parsed tree(s): {values}"


def test_importing_the_timing_gate_parses_no_tree() -> None:
    """The timing surface imports committed sources lazily, not at module import."""
    values = _import_probe("tests.invariants.test_no_timing_assertions")
    assert int(values["PARSE_CACHE"]) == 0, f"timing gate import parsed tree(s): {values}"


def test_importing_the_admission_doubles_test_parses_no_tree() -> None:
    """Importing the admission-doubles test must not import or parse the suite."""
    values = _import_probe("tests.admission.test_admission_doubles")
    assert int(values["PARSE_CACHE"]) == 0, f"admission-doubles import parsed tree(s): {values}"


def test_collecting_the_test_tree_stays_bounded_and_succeeds(tmp_path: Path) -> None:
    """Collection exits 0, selects tests, and parses no tree into the worker cache."""
    report = _pytest_probe(
        tmp_path,
        ["tests", "--collect-only", "-q", "-p", "no:cacheprovider", "-o", "addopts="],
    )
    assert report["exitstatus"] == 0, report
    assert int(report["selected"]) > 0, report
    assert int(report["collection_cache"]) <= 64, report
    assert int(report["session_cache"]) <= 64, report
    assert int(report["collection_cache"]) < int(report["selected"]), report
    assert int(report["derived_caches"]) <= 64, report


def test_rule_meta_excludes_sweep_stays_within_cache_bounds(tmp_path: Path) -> None:
    """The rule-meta sweep parses lazily within its cache bounds and resets to empty."""
    from scripts import walk_primitives as script_walk

    limit = getattr(script_walk, "PARSE_CACHE_MAX_ENTRIES", None)
    assert isinstance(limit, int) and limit > 0, "the parse cache declares no capacity bound"
    tree_bound = script_walk._tree_paths_under.cache_parameters()["maxsize"]
    assert isinstance(tree_bound, int) and tree_bound > 0
    report = _pytest_probe(
        tmp_path,
        [
            "tests/invariants/test_rule_meta_gate.py::test_every_excludes_row_suppresses_a_real_offender",
            "-q",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
        ],
    )
    assert report["exitstatus"] == 0, report
    assert int(report["selected"]) >= 1, report
    assert int(report["collection_cache"]) == 0, report
    assert 0 < int(report["teardown_parse"]) <= limit, report
    assert 0 < int(report["teardown_nodes"]) <= limit, report
    assert 0 < int(report["teardown_tree"]) <= tree_bound, report
    assert int(report["session_cache"]) == 0, report
    assert int(report["node_caches"]) == 0, report
    assert int(report["tree_cache"]) == 0, report
    assert int(report["derived_caches"]) == 0, report


def test_timing_surface_trees_are_the_canonical_trees() -> None:
    """The timing surface must reuse the one canonical cache, never a second copy."""
    from scripts.walk_primitives import canonical_tree
    from tests.invariants import _timing_surface
    from tests.invariants._timing_surface import test_trees

    trees = test_trees()
    assert trees, "the timing surface enumerated no committed test modules"
    homes = tuple(
        home.relative_to(_timing_surface.REPO_ROOT).as_posix() for home in _timing_surface._test_homes()
    )
    committed = dict(_timing_surface._index_sources(_timing_surface._index_entries(homes)))
    checked = 0
    for path, tree in trees:
        if not path.is_file() or read_file_text(path) != committed[path]:
            continue
        assert tree is canonical_tree(path), f"timing surface holds a second AST for {path.name}"
        checked += 1
    assert checked, "no worktree file matched its committed blob; the identity row checked nothing"


def _sibling_cache_sizes() -> dict[str, int]:
    """Sizes of the walk/AST caches and the _app_names result cache."""
    return {
        "_PARSE_CACHE": len(script_walk._PARSE_CACHE),
        "_tree_paths_under": script_walk._tree_paths_under.cache_info().currsize,
        "_NODES_BY_ROOT": len(walk_primitives._NODES_BY_ROOT),
        "_PARENTS_BY_ROOT": len(walk_primitives._PARENTS_BY_ROOT),
        "_NODES_BY_KIND": len(walk_primitives._NODES_BY_KIND),
        "local_subtree": local_subtree.cache_info().currsize,
        "local_calls": local_calls.cache_info().currsize,
        "_import_bindings": _import_bindings.cache_info().currsize,
        "test_trees": _timing_surface.test_trees.cache_info().currsize,
        "_app_trees": _app_trees.cache_info().currsize,
        "door_modules": _lifecycle_door.door_modules.cache_info().currsize,
        "_atwin_twins": loop_blocking._atwin_twins.cache_info().currsize,
        "_offloaded_nodes": loop_blocking._offloaded_nodes.cache_info().currsize,
        "_blocking_sites": loop_blocking._blocking_sites.cache_info().currsize,
        "_blocking_sites_of_tree": loop_blocking._blocking_sites_of_tree.cache_info().currsize,
        "_clock_parts": timing_gate._clock_parts.cache_info().currsize,
        "_source_and_literals": registry_robots._source_and_literals.cache_info().currsize,
        "_app_and_scripts_sources": env_docs._app_and_scripts_sources.cache_info().currsize,
        "_candidates": metrics_budget._candidates.cache_info().currsize,
        "suite_trees": _clock_family.suite_trees.cache_info().currsize,
        "_module_definition_index_cached": _shared._module_definition_index_cached.cache_info().currsize,
        "_tree_definitions": _registry_machinery._tree_definitions.cache_info().currsize,
        "door_exports": _lifecycle_door.door_exports.cache_info().currsize,
        "python_bearing_roots": python_bearing_roots.cache_info().currsize,
        "_app_names": _shared._app_names.cache_info().currsize,
    }


def _warm_sibling_caches() -> None:
    """Fill every classified sibling cache before reset assertions."""
    sample = REPO_ROOT / "scripts" / "walk_primitives.py"
    tree = script_walk.canonical_tree(sample)
    script_walk.trees_under(REPO_ROOT / "tests" / "invariants")
    walk_primitives.nodes_of(tree)
    walk_primitives.parent_map(tree)
    walk_primitives._narrow(tree, "probe", ast.Name)
    local_subtree(tree)
    local_calls(tree)
    _import_bindings(tree)
    _app_trees(frozenset())
    _timing_surface.test_trees()
    _lifecycle_door.door_exports(_lifecycle_door.door_modules((sample,)))
    function = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef))
    loop_blocking._atwin_twins(tree)
    loop_blocking._offloaded_nodes(tree)
    loop_blocking._blocking_sites(tree, sample)
    loop_blocking._blocking_sites_of_tree(sample, tree)
    timing_gate._clock_parts(tree)
    registry_robots._source_and_literals(function)
    env_docs._app_and_scripts_sources()
    metrics_budget._candidates(tree)
    _clock_family.suite_trees()
    python_bearing_roots()
    _shared._app_names(_shared._app_tree_key())
    _shared._module_definition_index_cached(((sample, tree),))
    _registry_machinery._tree_definitions(tree)


def test_walk_caches_are_cleared_by_the_process_state_reset() -> None:
    """Kills M27 and W01-W19: scoped clears all 19 walk caches; full clears result owner too."""
    from crawlutron.runtime import process_state

    _warm_sibling_caches()
    before = _sibling_cache_sizes()
    assert all(value > 0 for value in before.values()), f"a cache was never filled: {before}"
    process_state.reset_all_process_state(per_test_only=True)
    scoped = _sibling_cache_sizes()
    assert scoped.pop("_app_names") > 0, "scoped reset dropped the per_test=False result owner"
    assert not any(scoped.values()), f"scoped reset left walk/AST cache state: {scoped}"
    assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is True
    process_state.reset_all_process_state()
    after = _sibling_cache_sizes()
    assert not any(after.values()), f"reset left cache state behind: {after}"
    assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is False


def test_scoped_sweep_clears_default_walk_caches_but_spares_session_owner() -> None:
    """Kills M2 and M3: scoped reset honours per_test_only selection for walk owners."""
    from crawlutron.runtime import process_state
    from scripts import walk_primitives as script_walk
    from tests import _walk_primitives as walk
    from tests._walk_readers import local_calls, local_subtree
    from tests._walk_resolution import _import_bindings

    sample = REPO_ROOT / "scripts" / "walk_primitives.py"
    tree = script_walk.canonical_tree(sample)
    walk.nodes_of(tree)
    walk.parent_map(tree)
    walk._narrow(tree, "probe", ast.Name)
    local_subtree(tree)
    local_calls(tree)
    _import_bindings(tree)
    assert len(_PARSE_CACHE) > 0 and walk._NODES_BY_ROOT
    session = {"warm": True}
    process_state.register("test-fake-scoped-walk", session.clear, lambda: bool(session), per_test=False)
    try:
        process_state.reset_all_process_state(per_test_only=True)
        assert session == {"warm": True}, "the scoped sweep emptied a per_test=False owner"
        assert not _PARSE_CACHE, "the scoped sweep left parse entries"
        assert not (walk._NODES_BY_ROOT or walk._PARENTS_BY_ROOT or walk._NODES_BY_KIND)
        assert not local_subtree.cache_info().currsize and not local_calls.cache_info().currsize
        assert not _import_bindings.cache_info().currsize
    finally:
        process_state.unregister("test-fake-scoped-walk")


def test_streamed_trees_propagates_parse_errors_without_retaining_caches(tmp_path: Path) -> None:
    """Missing and malformed files raise and leave caches empty; kills M18."""
    from crawlutron.runtime import process_state
    from tests import _walk_primitives as walk
    from tests._walk_primitives import _streamed_trees

    process_state.reset_all_process_state()
    with pytest.raises(FileNotFoundError):
        list(_streamed_trees((tmp_path / "absent.py",)))
    broken = tmp_path / "broken.py"
    broken.write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(SyntaxError):
        list(_streamed_trees((broken,)))
    assert len(_PARSE_CACHE) == 0
    assert not (walk._NODES_BY_ROOT or walk._PARENTS_BY_ROOT or walk._NODES_BY_KIND)


def test_conftest_global_reset_is_scoped_to_per_test_owners() -> None:
    """Kills M17a: the conftest global reset path must leave a per_test=False fake warm."""
    import tests.conftest as conftest
    from crawlutron.runtime import process_state

    session = {"warm": True}
    scoped = {"warm": True}
    process_state.register("test-fake-conftest-session", session.clear, lambda: bool(session), per_test=False)
    process_state.register("test-fake-conftest-scoped", scoped.clear, lambda: bool(scoped))
    try:
        conftest._clear_global_http_state()
        assert session == {"warm": True}, "conftest still ran the full process-state reset"
        assert not scoped, "conftest scoped reset left a per-test owner warm"
    finally:
        process_state.unregister("test-fake-conftest-session")
        process_state.unregister("test-fake-conftest-scoped")


def test_conftest_pooled_teardown_reset_is_scoped_to_per_test_owners(monkeypatch) -> None:
    """Kills M17b: the pooled-socket teardown reset must leave a session fake warm."""
    import asyncio

    import tests.conftest as conftest
    from crawlutron.runtime import process_state
    from crawlutron.transport import pooled_clients

    class _BuiltPooled:
        def reset_clients_built_flag(self) -> None:
            return None

        def clients_were_built(self) -> bool:
            return True

    async def _drain() -> None:
        return None

    monkeypatch.setattr(pooled_clients, "http_singleton", lambda: _BuiltPooled())
    monkeypatch.setattr(pooled_clients, "drain_pending_client_closes", _drain)
    session = {"warm": True}
    scoped = {"warm": True}
    process_state.register("test-fake-pooled-session", session.clear, lambda: bool(session), per_test=False)
    process_state.register("test-fake-pooled-scoped", scoped.clear, lambda: bool(scoped))

    async def _drive() -> None:
        fixture = conftest._reset_pooled_sockets_on_the_live_loop._get_wrapped_function()
        generator = fixture()
        await anext(generator)
        await anext(generator, None)

    try:
        asyncio.run(_drive())
        assert session == {"warm": True}, "pooled teardown ran the full process-state reset"
        assert not scoped, "pooled teardown scoped reset left a per-test owner warm"
    finally:
        process_state.unregister("test-fake-pooled-session")
        process_state.unregister("test-fake-pooled-scoped")


def test_parse_cache_evicts_oldest_entries_at_its_bound(tmp_path: Path) -> None:
    """The parse cache is bounded: one entry over capacity evicts the oldest."""
    from scripts import walk_primitives

    limit = getattr(walk_primitives, "PARSE_CACHE_MAX_ENTRIES", None)
    assert isinstance(limit, int) and limit > 0, "the parse cache declares no capacity bound"
    process_state_reset = __import__(
        "crawlutron.runtime.process_state", fromlist=["reset_all_process_state"]
    ).reset_all_process_state
    process_state_reset()
    script = tmp_path / "probe.py"
    import hashlib

    first_key = (str(script), hashlib.sha256(b"value = 0\n").hexdigest())
    last_key = (str(script), hashlib.sha256(f"value = {limit}\n".encode()).hexdigest())
    for index in range(limit + 1):
        script.write_text(f"value = {index}\n", encoding="utf-8")
        walk_primitives.canonical_tree(script)
    assert len(walk_primitives._PARSE_CACHE) == limit, (
        f"cache grew to {len(walk_primitives._PARSE_CACHE)} past its bound {limit}"
    )
    assert first_key not in walk_primitives._PARSE_CACHE, "the oldest entry was retained instead of evicted"
    assert last_key in walk_primitives._PARSE_CACHE, "the newest entry was not retained"
    process_state_reset()
