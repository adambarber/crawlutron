"""The walk primitives live in ``scripts``; the test tree reaches them through one shim.

A double planted on the shim shadows only the shim, because the moved bodies
resolve their own module's globals -- so only the declaring module can be patched.
"""

from __future__ import annotations

import ast
import inspect
import pathlib
import sys
from collections.abc import Mapping

import pytest

import scripts.walk_primitives as door
import utils.paths as paths
from tests import _walk_primitives as shim

_MOVED = (
    "canonical_tree",
    "canonical_tree_from_source",
    "clear_discovery_cache",
    "discovered_files",
    "parsed_source",
    "read_file_text",
    "tree_paths_under",
    "trees_under",
)

_CALLABLES = tuple(name for name in _MOVED if callable(getattr(door, name)))

_DECLARED_SURFACE = (
    "ADMISSION_ROOT",
    "APP_ROOT",
    "APP_ROOTS",
    "COMMAND_TOKENS",
    "MCP_ROOT",
    "PACKAGE_ROOTS",
    "REPO_ROOT",
    "REST_ROOT",
    "SAFE_URL_ROOT",
    "SCAN_ROOTS",
    "TESTS_DIR",
    "TRANSPORT_DIR",
    "canonical_tree",
    "canonical_tree_from_source",
    "discovered_files",
    "get_test_roots",
    "import_roots",
    "is_exempt",
    "member_import_names",
    "member_src_roots",
    "package_roots",
    "path_components",
    "prepend_member_roots",
    "python_bearing_roots",
    "python_files_under",
    "reachable_command_texts",
    "read_file_text",
    "relative_posix",
    "root_module_files",
    "scan_findings",
    "scan_roots",
    "scanned_files",
    "tree_paths_under",
    "uv_workspace_members",
    "workspace_package_dirs",
    "workspace_project",
)

_PATH_DOOR_NAMES = (
    "REPO_ROOT",
    "SCAN_ROOTS",
    "get_test_roots",
    "import_roots",
    "package_roots",
    "scan_roots",
    "workspace_package_dirs",
)


@pytest.mark.parametrize("name", _MOVED)
def test_the_shim_hands_back_the_declaring_objects(name: str) -> None:
    """Identity rather than equality: a re-implemented shim would satisfy ``==`` and drift."""
    assert getattr(shim, name) is getattr(door, name)


@pytest.mark.parametrize("name", _CALLABLES)
def test_every_moved_callable_declares_the_scripts_home(name: str) -> None:
    """``__module__`` names where the body was written; a local copy in the shim would say here."""
    assert inspect.unwrap(getattr(shim, name)).__module__ == "scripts.walk_primitives"


def test_the_primary_bodies_resolve_the_door_globals() -> None:
    """A body's name lookups go through its defining module's dict, never an importer's."""
    assert door.discovered_files.__globals__ is vars(door)
    assert door.read_file_text.__globals__ is vars(door)
    assert door.trees_under.__globals__ is vars(door)


def test_the_shim_keeps_the_declared_surface_unchanged() -> None:
    """The same 36 names moved, so one door still answers every test-side call; the
    roster's order belongs to the tree-wide sorted-roster gate.
    """
    assert sorted(shim.__all__) == sorted(_DECLARED_SURFACE)


@pytest.mark.parametrize("name", _PATH_DOOR_NAMES)
def test_the_path_doors_stay_utils_paths_objects(name: str) -> None:
    """``utils.paths`` stays the single owner of layout truth; the shim only re-exports it."""
    assert getattr(shim, name) is getattr(paths, name)


def test_a_double_on_the_shim_cannot_bind_the_door(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RED half of the retarget: patching the shim leaves the real door body untouched."""
    target = tmp_path / "probe.txt"
    target.write_text("live text\n", encoding="utf-8")
    monkeypatch.setattr(shim, "read_file_text", lambda *args, **kwargs: "SHIM-DOUBLE")
    assert door.read_file_text is not shim.read_file_text
    assert door.read_file_text(target) == "live text\n"


def test_the_git_double_binds_only_on_the_declaring_module(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QUIET half: the door's ``run_git`` is the address a fallback test must patch, and
    the shim has no such name to patch -- a shim-side double would silently never bind."""
    assert not hasattr(shim, "run_git")
    tree = tmp_path / "tree"
    (tree / ".git").mkdir(parents=True)
    (tree / "alpha.py").write_text("x = 1\n", encoding="utf-8")
    calls: list[tuple[str, ...]] = []

    def recorder(*args: str, **kwargs: object) -> None:
        calls.append(args)

    monkeypatch.setattr(door, "run_git", recorder)
    assert shim.discovered_files(tree, "*.py") == (tree / "alpha.py",)
    assert calls and calls[0][0] == "ls-files"


def test_clearing_the_tree_cache_makes_a_new_module_visible(tmp_path: pathlib.Path) -> None:
    """Kills M6: a cleared path memo stops serving the pre-add walk; parse reset clears too."""
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "first.py").write_text("value = 1\n", encoding="utf-8")
    before = door.trees_under(tree)
    assert door._tree_paths_under.cache_info().currsize > 0
    (tree / "second.py").write_text("value = 2\n", encoding="utf-8")
    assert door.trees_under(tree) == before, "the memo must answer the pre-add walk while warm"
    door.clear_tree_cache()
    assert door._tree_paths_under.cache_info().currsize == 0
    names = {path.name for path, _tree in door.trees_under(tree)}
    assert names == {"first.py", "second.py"}, "the reset left the stale walk in place"


def test_the_door_imports_no_test_module() -> None:
    """The no-cycle guarantee: a ``tests`` import here would close the edge the move removes."""
    source = door.read_file_text(paths.REPO_ROOT / "scripts" / "walk_primitives.py")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    roots = {name.split(".")[0] for name in imported}
    assert "tests" not in roots, f"the door imports the test tree: {sorted(imported)}"
    project = {name for name in imported if name.split(".")[0] not in sys.stdlib_module_names}
    assert project == {"scripts.git_files"}, f"the door's project fan-out grew: {sorted(project)}"


def test_discovery_cache_evicts_oldest_at_entry_bound_and_recomputes_fresh(
    tmp_path: pathlib.Path,
) -> None:
    """Kills M1 (unbounded @cache), M2 (no eviction), and a wrong-end pop evicting the newest."""
    bound = getattr(door, "DISCOVERY_CACHE_MAX_ENTRIES", None)
    assert isinstance(bound, int) and bound > 0, "the discovery cache declares no capacity bound"
    assert bound == 256, f"expected the measured 256-entry bound, got {bound}"
    door.clear_discovery_cache()
    try:
        roots = [tmp_path / f"tree{index}" for index in range(bound + 1)]
        for root in roots:
            root.mkdir()
        oldest, newest = roots[0], roots[-1]
        (oldest / "first.py").write_text("value = 1\n", encoding="utf-8")
        (newest / "first.py").write_text("value = 1\n", encoding="utf-8")
        assert door.discovered_files(oldest, "*.py") == (oldest / "first.py",)
        for root in roots[1:]:
            door.discovered_files(root, "*.py")
        (oldest / "second.py").write_text("value = 2\n", encoding="utf-8")
        fresh = door.discovered_files(oldest, "*.py")
        assert fresh == (oldest / "first.py", oldest / "second.py"), (
            "the oldest entry survived eviction: a mutated root answered from the stale memo"
        )
        (newest / "second.py").write_text("value = 2\n", encoding="utf-8")
        assert door.discovered_files(newest, "*.py") == (newest / "first.py",), (
            "the newest entry was evicted instead of retained while warm"
        )
        assert len(door._DISCOVERY_CACHE) == bound, (
            f"discovery memo holds {len(door._DISCOVERY_CACHE)} entries past bound {bound}"
        )
        assert door._DISCOVERY_CACHE_BYTES == 0, "path selections must carry no retained-size cost"
    finally:
        door.clear_discovery_cache()


def test_discovery_content_cache_evicts_by_retained_size_bound_and_skips_oversized_retention(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills M2a/M2b and eviction mutants: retained-size cost, LRU evict, oversized uncached."""
    declared = getattr(door, "DISCOVERY_CACHE_MAX_CONTENT_BYTES", None)
    assert isinstance(declared, int) and declared > 0, "no content size bound declared"
    assert declared == 16 * 1024 * 1024, f"expected the measured 16 MiB bound, got {declared}"
    item_size = sys.getsizeof("x = 12345\n")
    assert item_size == 51 and sys.getsizeof("x = 99999\n") == item_size
    door.clear_discovery_cache()
    try:
        monkeypatch.setattr(door, "DISCOVERY_CACHE_MAX_CONTENT_BYTES", 2 * item_size)
        roots = [tmp_path / f"content{index}" for index in range(3)]
        for root in roots:
            root.mkdir()
            (root / "item.py").write_text("x = 12345\n", encoding="utf-8")
        for root in roots:
            door.discovered_files(root, "*.py", include_content=True)
        (roots[0] / "item.py").write_text("x = 99999\n", encoding="utf-8")
        refreshed = door.discovered_files(roots[0], "*.py", include_content=True)
        assert refreshed == {roots[0] / "item.py": "x = 99999\n"}, (
            "the oldest content entry survived the two-entry retained-size bound"
        )
        assert len(door._DISCOVERY_CACHE) == 2 and door._DISCOVERY_CACHE_BYTES == 2 * item_size, (
            f"retained-size accounting drifted: {len(door._DISCOVERY_CACHE)} entries, "
            f"{door._DISCOVERY_CACHE_BYTES} bytes"
        )
        door.clear_discovery_cache()
        small_size = sys.getsizeof("ok")
        assert small_size == 43
        monkeypatch.setattr(door, "DISCOVERY_CACHE_MAX_CONTENT_BYTES", small_size)
        small = tmp_path / "small"
        small.mkdir()
        (small / "item.py").write_text("ok", encoding="utf-8")
        door.discovered_files(small, "*.py", include_content=True)
        oversized = tmp_path / "oversized"
        oversized.mkdir()
        (oversized / "item.py").write_text("ééé", encoding="utf-8")
        returned = door.discovered_files(oversized, "*.py", include_content=True)
        assert returned == {oversized / "item.py": "ééé"}, "oversized content must still be returned"
        (oversized / "item.py").write_text("éééé", encoding="utf-8")
        assert door.discovered_files(oversized, "*.py", include_content=True) == {
            oversized / "item.py": "éééé"
        }, "oversized content was retained though its retained size exceeds the bound"
        assert len(door._DISCOVERY_CACHE) == 1 and door._DISCOVERY_CACHE_BYTES == small_size, (
            f"oversized result polluted the memo: {len(door._DISCOVERY_CACHE)} entries, "
            f"{door._DISCOVERY_CACHE_BYTES} bytes"
        )
    finally:
        door.clear_discovery_cache()


def test_clear_discovery_cache_empties_entries_and_retained_size_accounting(
    tmp_path: pathlib.Path,
) -> None:
    """Kills M3 (a no-op clear) and a clear that leaves the retained-size tracker nonzero."""
    expected = sys.getsizeof("éé")
    assert expected == 59
    changed = sys.getsizeof("changed")
    assert changed == 48
    door.clear_discovery_cache()
    try:
        root = tmp_path / "tree"
        root.mkdir()
        (root / "doc.md").write_text("éé", encoding="utf-8")
        assert door.discovered_files(root, "*.md", include_content=True) == {root / "doc.md": "éé"}
        assert len(door._DISCOVERY_CACHE) == 1 and door._DISCOVERY_CACHE_BYTES == expected
        door.clear_discovery_cache()
        assert len(door._DISCOVERY_CACHE) == 0, "clear_discovery_cache left entries behind"
        assert door._DISCOVERY_CACHE_BYTES == 0, "clear_discovery_cache left its tracker nonzero"
        (root / "doc.md").write_text("changed", encoding="utf-8")
        assert door.discovered_files(root, "*.md", include_content=True) == {root / "doc.md": "changed"}
        assert door._DISCOVERY_CACHE_BYTES == changed
    finally:
        door.clear_discovery_cache()


def test_parse_cache_bound_sits_above_committed_test_home_and_below_tracked_repo() -> None:
    """Kills M5: 2048 retains the whole repo; below the test-home count thrashes timing."""
    from tests.invariants import _timing_surface

    limit = getattr(door, "PARSE_CACHE_MAX_ENTRIES", None)
    assert isinstance(limit, int) and limit > 0, "the parse cache declares no capacity bound"
    test_home_modules = len(_timing_surface.surface_paths())
    door.clear_discovery_cache()
    try:
        tracked_repo_modules = len(door.discovered_files(paths.REPO_ROOT, "*.py"))
        assert 0 < test_home_modules < limit < tracked_repo_modules, (
            f"parse bound {limit} must sit between the committed test home "
            f"({test_home_modules} modules) and the tracked repository "
            f"({tracked_repo_modules} .py modules)"
        )
    finally:
        door.clear_discovery_cache()


def test_explicit_clear_doors_reach_only_their_own_cache(tmp_path: pathlib.Path) -> None:
    """Kills M4b and M4d: clear doors stay independent and the two probes stay distinct."""
    from crawlutron.runtime import process_state
    from tests._walk_primitives import _RESULT_CACHE_OWNER

    process_state.reset_all_process_state()
    door.clear_tree_cache()
    content_root = tmp_path / "discovery"
    content_root.mkdir()
    (content_root / "doc.md").write_text("abc", encoding="utf-8")
    tree_root = tmp_path / "ast"
    tree_root.mkdir()
    (tree_root / "module.py").write_text("value = 1\n", encoding="utf-8")
    content_size = sys.getsizeof("abc")
    assert content_size == 44

    def fill_all() -> None:
        door.discovered_files(content_root, "*.md", include_content=True)
        door.trees_under(tree_root)

    try:
        fill_all()
        assert len(door._DISCOVERY_CACHE) == 1 and door._DISCOVERY_CACHE_BYTES == content_size
        assert door._tree_paths_under.cache_info().currsize > 0 and len(door._PARSE_CACHE) > 0
        assert shim._has_walk_cache_state() is True
        assert shim._has_suite_result_cache_state() is True
        assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is True
        door.clear_discovery_cache()
        assert len(door._DISCOVERY_CACHE) == 0 and door._DISCOVERY_CACHE_BYTES == 0
        assert door._tree_paths_under.cache_info().currsize > 0
        assert len(door._PARSE_CACHE) > 0
        assert shim._has_suite_result_cache_state() is False
        assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is False
        for clear in (door.clear_tree_cache, shim.reset_walk_caches):
            fill_all()
            clear()
            assert len(door._DISCOVERY_CACHE) == 1
            assert door._DISCOVERY_CACHE_BYTES == content_size
            assert door._tree_paths_under.cache_info().currsize == 0
            assert len(door._PARSE_CACHE) == 0
            assert shim._has_walk_cache_state() is False
            assert shim._has_suite_result_cache_state() is True
            assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is True
    finally:
        door.clear_discovery_cache()
        door.clear_tree_cache()


def test_discovery_owner_reset_spares_scoped_and_clears_full(tmp_path: pathlib.Path) -> None:
    """Kills M4a-M4c: scoped reset spares discovery, full reset clears and owner reports."""
    from crawlutron.runtime import process_state
    from tests._walk_primitives import _RESULT_CACHE_OWNER

    process_state.reset_all_process_state()
    content_root = tmp_path / "discovery"
    content_root.mkdir()
    (content_root / "doc.md").write_text("abc", encoding="utf-8")
    try:
        door.discovered_files(content_root, "*.md", include_content=True)
        process_state.reset_all_process_state(per_test_only=True)
        assert len(door._DISCOVERY_CACHE) == 1
        assert shim._has_walk_cache_state() is False
        assert shim._has_suite_result_cache_state() is True
        assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is True
        process_state.reset_all_process_state()
        assert len(door._DISCOVERY_CACHE) == 0 and door._DISCOVERY_CACHE_BYTES == 0
        assert door._tree_paths_under.cache_info().currsize == 0 and len(door._PARSE_CACHE) == 0
        assert shim._has_walk_cache_state() is False
        assert shim._has_suite_result_cache_state() is False
        assert process_state.owner_has_state(_RESULT_CACHE_OWNER) is False
    finally:
        door.clear_discovery_cache()
        door.clear_tree_cache()


def test_discovery_cache_keys_path_content_and_pattern_apart(tmp_path: pathlib.Path) -> None:
    """Kills M7: dropping the content flag or pattern from the key collides modes."""
    door.clear_discovery_cache()
    try:
        root = tmp_path / "shared"
        root.mkdir()
        (root / "alpha.py").write_text("value = 1\n", encoding="utf-8")
        paths = door.discovered_files(root, "*.py")
        content = door.discovered_files(root, "*.py", include_content=True)
        assert isinstance(paths, tuple) and paths == (root / "alpha.py",)
        assert isinstance(content, Mapping) and content == {root / "alpha.py": "value = 1\n"}
        (root / "alpha.py").write_text("value = 2\n", encoding="utf-8")
        (root / "beta.md").write_text("# doc\n", encoding="utf-8")
        assert door.discovered_files(root, "*.py") == (root / "alpha.py",)
        assert door.discovered_files(root, "*.py", include_content=True) == {root / "alpha.py": "value = 1\n"}
        assert door.discovered_files(root, "*.md") == (root / "beta.md",)
    finally:
        door.clear_discovery_cache()


def test_discovery_cache_hit_promotes_entry_ahead_of_eviction(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills M8: a hit without move_to_end turns LRU eviction into FIFO."""
    monkeypatch.setattr(door, "DISCOVERY_CACHE_MAX_ENTRIES", 3)
    door.clear_discovery_cache()
    try:
        roots = [tmp_path / f"lru{index}" for index in range(4)]
        for root in roots:
            root.mkdir()
            (root / "first.py").write_text("value = 1\n", encoding="utf-8")
        for root in roots[:3]:
            door.discovered_files(root, "*.py")
        door.discovered_files(roots[0], "*.py")
        door.discovered_files(roots[3], "*.py")
        (roots[0] / "second.py").write_text("value = 2\n", encoding="utf-8")
        (roots[1] / "second.py").write_text("value = 2\n", encoding="utf-8")
        assert door.discovered_files(roots[0], "*.py") == (roots[0] / "first.py",), (
            "promoted entry was evicted: the hit did not move it to the newest end"
        )
        assert door.discovered_files(roots[1], "*.py") == (
            roots[1] / "first.py",
            roots[1] / "second.py",
        ), "the unpromoted second-oldest entry survived eviction"
    finally:
        door.clear_discovery_cache()


def test_concurrent_miss_on_one_key_charges_retained_size_once(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills M9 and M2a/M2b: an unlocked duplicate insert double-charges the tracker."""
    import threading

    door.clear_discovery_cache()
    root = tmp_path / "shared"
    root.mkdir()
    body = "shared payload"
    (root / "doc.md").write_text(body, encoding="utf-8")
    original_read = door.read_file_text
    barrier = threading.Barrier(2, timeout=5)

    def synchronized_read(path: pathlib.Path, *, errors: str = "strict") -> str:
        text = original_read(path, errors=errors)
        barrier.wait()
        return text

    monkeypatch.setattr(door, "read_file_text", synchronized_read)
    results: list[object] = []
    failures: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(door.discovered_files(root, "*.md", include_content=True))
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert not failures, failures
        assert results == [{root / "doc.md": body}, {root / "doc.md": body}]
        assert len(door._DISCOVERY_CACHE) == 1
        assert sys.getsizeof(body) == 55
        assert door._DISCOVERY_CACHE_BYTES == sys.getsizeof(body)
    finally:
        door.clear_discovery_cache()


def test_discovery_cache_stores_replacement_text_and_its_retained_size(
    tmp_path: pathlib.Path,
) -> None:
    """Kills M2a/M2b: char-length and UTF-8 costs undercount decoded replacement storage."""
    door.clear_discovery_cache()
    try:
        root = tmp_path / "encoded"
        root.mkdir()
        target = root / "doc.md"
        target.write_bytes(b"\xff\xfeok")
        replacement = "\ufffd\ufffdok"
        expected = sys.getsizeof(replacement)
        assert expected == 66
        assert door.discovered_files(root, "*.md", include_content=True) == {target: replacement}
        assert door._DISCOVERY_CACHE_BYTES == expected
        target.write_bytes(b"ok")
        assert door.discovered_files(root, "*.md", include_content=True) == {target: replacement}
        door.clear_discovery_cache()
        assert door.discovered_files(root, "*.md", include_content=True) == {target: "ok"}
        assert sys.getsizeof("ok") == 43 and door._DISCOVERY_CACHE_BYTES == 43
    finally:
        door.clear_discovery_cache()
