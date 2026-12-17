"""Memory-budget and cache-reset rows for the test-harness collection path (#2382)."""

from __future__ import annotations

import ast
import os
import pathlib
import sys

from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT


def _run_probe(code: str) -> dict[str, str]:
    """Run one probe in a fresh interpreter and parse its KEY=VALUE lines."""
    proc = run_cmd(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTEST_XDIST_WORKER": ""},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    values: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        key, separator, value = line.partition("=")
        if separator and key.replace("_", "").isalnum():
            values[key] = value.strip()
    return values


_RSS_MB = (
    "(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss "
    "/ (1024 * 1024 if sys.platform == 'darwin' else 1024))"
)


def test_importing_the_hygiene_gate_parses_no_tree() -> None:
    """Importing an invariant gate must not parse one whole tree into the worker."""
    values = _run_probe(
        "import resource, sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "import tests.invariants.test_test_hygiene\n"
        "from scripts import walk_primitives\n"
        "print('PARSE_CACHE=' + str(len(walk_primitives._PARSE_CACHE)))\n"
        f"print('RSS_MB=' + str({_RSS_MB}))\n"
    )
    assert int(values["PARSE_CACHE"]) == 0, f"import parsed tree(s): {values}"
    rss_mb = float(values["RSS_MB"])
    assert rss_mb < 400, f"importing the hygiene gate held {rss_mb:.1f} MB; budget is 400 MB"


def test_collecting_the_test_tree_stays_under_the_worker_budget() -> None:
    """Full collection must not load the whole parsed tree before the first test."""
    values = _run_probe(
        "import resource, sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "import pytest\n"
        "from scripts import walk_primitives\n"
        "class Probe:\n"
        "    def pytest_collection_finish(self, session):\n"
        "        print('PARSE_CACHE=' + str(len(walk_primitives._PARSE_CACHE)))\n"
        f"        print('RSS_MB=' + str({_RSS_MB}))\n"
        "pytest.main(['tests', '--collect-only', '-q', '-p', 'no:cacheprovider', "
        "'-o', 'addopts='], plugins=[Probe()])\n"
    )
    rss_mb = float(values["RSS_MB"])
    assert rss_mb < 400, f"collection loaded {rss_mb:.1f} MB; budget is 400 MB"


def test_importing_the_timing_gate_parses_no_tree() -> None:
    """The timing surface imports committed sources lazily, not at module import."""
    values = _run_probe(
        "import resource, sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "import tests.invariants.test_no_timing_assertions\n"
        "from scripts import walk_primitives\n"
        "print('PARSE_CACHE=' + str(len(walk_primitives._PARSE_CACHE)))\n"
        f"print('RSS_MB=' + str({_RSS_MB}))\n"
    )
    assert int(values["PARSE_CACHE"]) == 0, f"timing gate import parsed tree(s): {values}"
    rss_mb = float(values["RSS_MB"])
    assert rss_mb < 200, f"timing gate import held {rss_mb:.1f} MB; budget is 200 MB"


def test_importing_the_admission_doubles_test_parses_no_tree() -> None:
    """Importing the admission-doubles test must not import or parse the suite."""
    values = _run_probe(
        "import sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "import tests.admission.test_admission_doubles\n"
        "from scripts import walk_primitives\n"
        "print('PARSE_CACHE=' + str(len(walk_primitives._PARSE_CACHE)))\n"
    )
    assert int(values["PARSE_CACHE"]) == 0, f"admission-doubles import parsed tree(s): {values}"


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
        if read_file_text(path) != committed[path]:
            continue
        assert tree is canonical_tree(path), f"timing surface holds a second AST for {path.name}"
        checked += 1
    assert checked, "no worktree file matched its committed blob; the identity row checked nothing"


def test_walk_caches_are_cleared_by_the_process_state_reset() -> None:
    """The one registered reset door empties the parse cache and every derived cache."""
    import tests._walk_primitives as walk_primitives
    from crawlutron.runtime import process_state
    from scripts import walk_primitives as script_walk
    from tests._walk_readers import local_calls, local_subtree
    from tests._walk_trees import _app_trees
    from tests.invariants import _clock_family, _registry_machinery, _shared, _timing_surface

    def cache_sizes() -> dict[str, int]:
        return {
            "_PARSE_CACHE": len(script_walk._PARSE_CACHE),
            "_trees_under": script_walk._trees_under.cache_info().currsize,
            "_NODES_BY_ROOT": len(walk_primitives._NODES_BY_ROOT),
            "_PARENTS_BY_ROOT": len(walk_primitives._PARENTS_BY_ROOT),
            "_NODES_BY_KIND": len(walk_primitives._NODES_BY_KIND),
            "local_subtree": local_subtree.cache_info().currsize,
            "local_calls": local_calls.cache_info().currsize,
            "test_trees": _timing_surface.test_trees.cache_info().currsize,
            "_app_trees": _app_trees.cache_info().currsize,
        }

    sample = REPO_ROOT / "scripts" / "walk_primitives.py"
    tree = script_walk.canonical_tree(sample)
    script_walk.trees_under(REPO_ROOT / "tests" / "invariants")
    walk_primitives.nodes_of(tree)
    walk_primitives.parent_map(tree)
    walk_primitives._narrow(tree, "probe", ast.Name)
    local_subtree(tree)
    local_calls(tree)
    _app_trees(frozenset())
    _timing_surface.test_trees()
    _clock_family.suite_trees()
    _shared._app_names(_shared._app_tree_key())
    _shared._module_definition_index_cached(((sample, tree),))
    _registry_machinery._tree_definitions(tree)

    before = cache_sizes()
    assert all(value > 0 for value in before.values()), f"a cache was never filled: {before}"

    process_state.reset_all_process_state()

    after = cache_sizes()
    assert not any(after.values()), f"reset left cache state behind: {after}"


def test_parse_cache_evicts_oldest_entries_at_its_bound(tmp_path: pathlib.Path) -> None:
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
