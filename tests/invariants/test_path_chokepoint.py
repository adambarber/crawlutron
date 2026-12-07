"""Path roots, labels and composition come from one door, never restated."""

import ast
import pathlib
from types import MappingProxyType, ModuleType
from typing import cast

import pytest

import utils.paths as path_door
from scripts.executables import GIT, require_executable
from tests._release_git import git_env
from tests._subprocess_helpers import run_cmd
from tests._walk_primitives import SCAN_ROOTS, member_src_roots
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import (
    call_nodes,
    clear_discovery_cache,
    discovered_files,
    enclosing_function,
    nodes_of,
    offender_at,
    parent_map,
    parsed_source,
    trees_under,
)

_OWNED = frozenset(
    {
        "ADMISSION_ROOT",
        "APP_ROOT",
        "APP_ROOTS",
        "MCP_ROOT",
        "REST_ROOT",
        "REPO_ROOT",
        "SAFE_URL_ROOT",
        "TESTS_DIR",
        "TRANSPORT_DIR",
        "path_components",
        "relative_posix",
    }
)
_PATH_OWNER = "utils/paths.py"
_PATH_DOORS = frozenset({"tests/chokepoint_paths.py", "tests/_walk_primitives.py", _PATH_OWNER})
_ALLOWED_DOORS = frozenset({"tests.chokepoint_paths", "utils.paths"})


class _ProbeModule(ModuleType):
    VALUE: object


# Production modules locating their own sibling data are not restating the repo layout.
_PRODUCTION_SRC = tuple(r.relative_to(REPO_ROOT).as_posix() for r in member_src_roots())


def _file_anchor(node: ast.expr) -> bool:
    """True for ``Path(__file__)`` in either call spelling."""
    if not isinstance(node, ast.Call) or not node.args:
        return False
    func = node.func
    named = (isinstance(func, ast.Name) and func.id == "Path") or (
        isinstance(func, ast.Attribute) and func.attr == "Path"
    )
    arg = node.args[0]
    return named and isinstance(arg, ast.Name) and arg.id == "__file__"


def _bottom(node: ast.expr) -> bool:
    """Walk a path chain past ``resolve()`` down to ``Path(__file__)``."""
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "resolve":
        node = node.func.value
    return _file_anchor(node)


def _parent_hops(node: ast.expr) -> int:
    """Parent hops in a module-file derivation, or zero if it is not one."""
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "parents"
        and isinstance(node.slice, ast.Constant)
        and isinstance(node.slice.value, int)
        and _bottom(node.value.value)
    ):
        return node.slice.value + 1
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        hops = 0
        cursor: ast.expr = node
        while isinstance(cursor, ast.Attribute) and cursor.attr == "parent":
            hops += 1
            cursor = cursor.value
        return hops if _bottom(cursor) else 0
    return 0


def _ad_hoc_nodes(tree: ast.Module, path: pathlib.Path) -> list[ast.AST]:
    """Derivations that land on the repo root: layout code, not sibling lookups."""
    depth = len(path.parent.relative_to(REPO_ROOT).parts)
    return [
        node
        for node in nodes_of(tree)
        if depth and isinstance(node, ast.expr) and _parent_hops(node) == depth + 1
    ]


def _ad_hoc(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Name every ad hoc repo-root derivation file:line."""
    return [
        offender_at(path, node, "derive the repo root from tests.chokepoint_paths, not __file__")
        for node in _ad_hoc_nodes(tree, path)
    ]


def _wrong_door_nodes(tree: ast.Module, path: pathlib.Path) -> list[tuple[ast.ImportFrom, ast.alias]]:
    """Owned names imported from anywhere but the one door."""
    return [
        (node, alias)
        for node in nodes_of(tree)
        if isinstance(node, ast.ImportFrom) and node.module not in _ALLOWED_DOORS
        for alias in node.names
        if alias.name in _OWNED
    ]


def _wrong_door(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Name every wrong-door path import file:line."""
    return [
        offender_at(path, node, f"{alias.name} must be imported from tests.chokepoint_paths")
        for node, alias in _wrong_door_nodes(tree, path)
    ]


def _local_parser_nodes(tree: ast.Module, path: pathlib.Path) -> list[ast.AST]:
    """Second path-composition parsers outside the one owner."""
    return [
        node
        for node in nodes_of(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in {"path_components", "_path_components"}
    ]


def _local_parser(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Name every local path parser file:line."""
    return [
        offender_at(path, node, "path composition lives in tests.chokepoint_paths")
        for node in _local_parser_nodes(tree, path)
    ]


def _sweep(detector, *, infrastructure_only: bool = False, door_test=None) -> list[str]:
    """One detector over every python-bearing root, owner and door excluded.

    ``door_test`` swaps the owner-only skip for a wider door set; infrastructure-only
    drops production src, because a module finding its own data file restates no layout.
    """
    skip = door_test or (lambda relative: relative in _PATH_DOORS)
    out: list[str] = []
    for root in SCAN_ROOTS:
        for path, tree in trees_under(REPO_ROOT / root):
            relative = path.relative_to(REPO_ROOT).as_posix()
            if skip(relative):
                continue
            if infrastructure_only and relative.startswith(_PRODUCTION_SRC):
                continue
            out.extend(detector(tree, path))
    return out


def test_ad_hoc_root_derivation_is_detected() -> None:
    probe = parsed_source("ROOT = Path(__file__).resolve().parents[2]\n")
    found = _ad_hoc(probe, REPO_ROOT / "tests" / "invariants" / "probe.py")
    assert len(found) == 1
    assert found[0].startswith("tests/invariants/probe.py:1 ")


def test_wrong_door_import_is_detected() -> None:
    probe = parsed_source("from tests._walk_primitives import REPO_ROOT\n")
    assert len(_wrong_door(probe, REPO_ROOT / "probe.py")) == 1


def test_local_parser_is_detected() -> None:
    probe = parsed_source("def path_components(expr):\n    return [expr]\n")
    assert len(_local_parser(probe, REPO_ROOT / "probe.py")) == 1


def test_detectors_stay_clean_on_a_conforming_module() -> None:
    probe = parsed_source("from tests.chokepoint_paths import REPO_ROOT\nROOT = REPO_ROOT\n")
    assert not any(d(probe, REPO_ROOT / "probe.py") for d in (_ad_hoc, _wrong_door, _local_parser))


def test_the_door_freezes_its_names() -> None:
    with pytest.raises(AttributeError, match="immutable"):
        path_door.REPO_ROOT = pathlib.Path("elsewhere")


def test_a_frozen_module_survives_namespace_writes() -> None:
    module = _ProbeModule("sealed_probe")
    module.VALUE = object()
    original = module.VALUE
    path_door.freeze_module(module)
    namespace = cast(dict[str, object], module.__dict__)
    namespace["VALUE"] = "dict-hit"
    assert module.VALUE is original
    del namespace["VALUE"]
    assert module.VALUE is original
    class_name, frozen_name = "__class__", "_frozen"
    with pytest.raises(AttributeError, match="immutable"):
        setattr(module, class_name, ModuleType)
    with pytest.raises(AttributeError, match="immutable"):
        delattr(module, frozen_name)


def test_a_dict_write_cannot_redirect_the_door() -> None:
    original = path_door.REPO_ROOT
    namespace = cast(dict[str, object], path_door.__dict__)
    namespace["REPO_ROOT"] = pathlib.Path("redirected")
    try:
        assert path_door.REPO_ROOT is original
    finally:
        namespace["REPO_ROOT"] = original


def test_derived_names_are_cached_once_and_immutable() -> None:
    roots = path_door.SCAN_ROOTS
    misses = path_door._surface.cache_info().misses
    assert path_door.SCAN_ROOTS is roots
    assert path_door._surface.cache_info().misses == misses
    assert isinstance(roots, tuple)
    assert isinstance(path_door.workspace_package_dirs(path_door.REPO_ROOT), MappingProxyType)


def test_no_ad_hoc_root_derivation_survives() -> None:
    found = _sweep(_ad_hoc, infrastructure_only=True)
    assert not found, f"ad hoc roots: {found[:8]}"


def test_every_path_symbol_comes_from_the_one_door() -> None:
    assert not _sweep(_wrong_door), f"wrong doors: {_sweep(_wrong_door)[:8]}"


def test_path_composition_has_one_home() -> None:
    assert not _sweep(_local_parser), f"local parsers: {_sweep(_local_parser)[:8]}"


_FS_ATTRS = frozenset({"rglob", "glob", "iterdir", "scandir", "walk", "read_text", "read_bytes"})


def _is_fs_door(relative: str) -> bool:
    """Sanctioned filesystem-door modules may use raw FS traversal."""
    return (
        relative.startswith("tests/_walk_")
        or relative.startswith("tests/chokepoint_")
        or relative == "utils/paths.py"
        or relative == "tests/invariants/test_path_chokepoint.py"
    )


def _os_module(receiver: ast.expr) -> bool:
    """True only for a bare ``os`` receiver: ``os.walk``/``os.scandir`` are raw FS; ``ast.walk`` is not."""
    return isinstance(receiver, ast.Name) and receiver.id == "os"


def _fs_traversal_nodes(tree: ast.Module) -> list[ast.AST]:
    """Raw filesystem traversal calls: rglob, glob, iterdir, scandir, walk, read_text, read_bytes.

    ``walk`` and ``scandir`` are receiver-aware: only ``os.<attr>`` counts; ``ast.walk`` is AST
    traversal, not filesystem traversal, and object-bound ``.scandir()`` is not the FS form.
    """
    return [
        node
        for node in nodes_of(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _FS_ATTRS
        and (node.func.attr not in {"walk", "scandir"} or _os_module(node.func.value))
    ]


def _fs_traversal(tree: ast.Module, path: pathlib.Path) -> list[str]:
    return [
        offender_at(
            path,
            node,
            "raw filesystem traversal must go through tests._walk_primitives.discovered_files",
        )
        for node in _fs_traversal_nodes(tree)
    ]


def _fs_sweep() -> list[str]:
    """FS-traversal detector over all roots; sanctioned doors and the gate itself excluded."""
    return _sweep(_fs_traversal, door_test=_is_fs_door)


#: Raw-FS traversal ceiling, pinned AT the measured count: never raised, and a fall
#: is re-pinned by the commit that earns it (#2014 also routed the lifecycle walk's rglob).
_FS_CEILING = 342


def test_fs_traversal_sites_never_grow() -> None:
    """Ceiling on raw-FS traversal sites, pinned at the measured count.

    Equality both ways: a rise adds an offender, a fall means lower the pin.
    """
    found = _fs_sweep()
    assert len(found) == _FS_CEILING, (
        f"raw-FS traversal sites: measured {len(found)}, pinned {_FS_CEILING}; "
        f"a rise is a new offender, a fall must lower the pin: {found[:8]}"
    )


def test_fs_traversal_detector_bites() -> None:
    """rglob detected, ast.walk not (precision), os.walk detected, clean door use not."""
    dirty = parsed_source("paths = list(REPO_ROOT.rglob('*.py'))\n")
    assert _fs_traversal(dirty, REPO_ROOT / "probe.py"), "rglob must be detected"
    ast_walk = parsed_source("x = ast.walk(tree)\n")
    assert not _fs_traversal(ast_walk, REPO_ROOT / "probe.py"), "ast.walk is AST traversal, not raw FS"
    os_walk = parsed_source("x = os.walk(root)\n")
    assert _fs_traversal(os_walk, REPO_ROOT / "probe.py"), "os.walk is raw FS traversal"
    clean = parsed_source("docs = discovered_files(REPO_ROOT, '*.md')\n")
    assert not _fs_traversal(clean, REPO_ROOT / "probe.py"), "door use must stay clean"
    raw_read = parsed_source("x = REPO_ROOT.read_text()\n")
    assert _fs_traversal(raw_read, REPO_ROOT / "probe.py"), "read_text must be detected"


#: Raw file-DOOR forms: a bare ``open``/``fdopen`` and ``<expr>.open``. Reads only; the
#: write family (``write_text``/``write_bytes``) is a separate ratchet, not this ceiling.
_OPEN_ATTRS = frozenset({"open", "fdopen"})

#: The one admitted raw ``open`` site, by (file, function): a scripts-local read door
#: cannot import tests.* without the scripts->tests inversion #2010 ends.
_OPEN_DOOR = ("scripts/dependency_audit.py", "read_text")

#: The only file this ratchet skips is the gate itself; a DOOR's raw opens must be visible.
_OPEN_DETECTOR_ONLY = frozenset({"tests/invariants/test_path_chokepoint.py"})


def _raw_open(node: ast.AST) -> bool:
    """True for ``open(...)`` and ``<expr>.open(...)``: both bypass the read-text door."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in _OPEN_ATTRS
    return isinstance(func, ast.Attribute) and func.attr in _OPEN_ATTRS


def _open_nodes(tree: ast.Module) -> list[ast.Call]:
    """Every raw ``open`` call in ``tree``."""
    return [node for node in call_nodes(tree) if _raw_open(node)]


def _admitted_open_ids(tree: ast.Module, relative: str) -> frozenset[int]:
    """The door function's own calls, by node id: a (file, function) admission, not a file."""
    if relative != _OPEN_DOOR[0]:
        return frozenset()
    parents = parent_map(tree)
    return frozenset(
        id(node)
        for node in _open_nodes(tree)
        if (owner := enclosing_function(node, parents)) is not None and owner.name == _OPEN_DOOR[1]
    )


def _open_sites(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """Name every raw ``open`` outside the admitted (file, function) door, by file:line."""
    relative = path.relative_to(REPO_ROOT).as_posix()
    admitted = _admitted_open_ids(tree, relative)
    return [
        offender_at(path, node, "raw open(...) must go through a sanctioned read door")
        for node in _open_nodes(tree)
        if id(node) not in admitted
    ]


#: Raw ``open`` ceiling, pinned AT the measured count with the door admitted: never raised.
#: ``open``/``fdopen`` are door forms ``_FS_ATTRS`` cannot see, so they carry their own (#1994).
_OPEN_CEILING = 35


def _open_sweep() -> list[str]:
    """Open-ratchet sweep: every root but this gate, so a door's raw opens still count."""
    return _sweep(_open_sites, door_test=lambda relative: relative in _OPEN_DETECTOR_ONLY)


def test_raw_open_sites_never_grow() -> None:
    """Ceiling on raw ``open`` sites, the one scripts read door admitted by name.

    Equality both ways: a rise adds an offender, a fall means lower the pin.
    """
    found = _open_sweep()
    assert len(found) == _OPEN_CEILING, (
        f"raw open sites: measured {len(found)}, pinned {_OPEN_CEILING}; "
        f"a rise is a new offender, a fall must lower the pin: {found[:8]}"
    )


def test_the_open_door_admits_one_file_and_one_function() -> None:
    """The admission is path-exact AND function-exact: a decoy in either place must red."""
    door = REPO_ROOT / _OPEN_DOOR[0]
    elsewhere = parsed_source("def read_text(path):\n    return path.open()\n", "probe.py")
    assert _open_sites(elsewhere, REPO_ROOT / "scripts/probe.py"), "same name in another file passed"
    assert not _open_sites(elsewhere, door), "the door function itself must be admitted"
    sibling = parsed_source("def other(path):\n    return path.open()\n", "probe.py")
    assert _open_sites(sibling, door), "a sibling function inside the door file passed"


def test_the_open_ratchet_sees_inside_a_door_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """A door module is not exempt: `utils/paths.py` holds three raw opens today.

    The sweep skips only this gate, so a planted row there must be counted (34 -> 35).
    """
    planted = REPO_ROOT / "utils" / "paths.py"
    probe = parsed_source("def project(path):\n    return path.open('rb')\n")
    rows = iter(((planted, probe),))
    monkeypatch.setattr(
        "tests.invariants.test_path_chokepoint.trees_under",
        lambda root: rows if root == planted.parent else iter(()),
    )
    found = _open_sweep()
    assert [row.split(" ")[0] for row in found] == ["utils/paths.py:2"], found


def test_discovered_files_content_mode_maps_paths_to_text() -> None:
    """include_content=True returns {path: text}; text equals read_text, keys equal path mode."""
    by_path = discovered_files(REPO_ROOT, "*.md", include_content=True)
    assert by_path
    paths = discovered_files(REPO_ROOT, "*.md")
    assert set(by_path) == set(paths)
    for path, text in by_path.items():
        assert path.read_text(encoding="utf-8") == text


def test_discovery_ignores_ambient_git_state(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """A partial commit hands the hook a one-entry index; the walk must not inherit it.

    Ambient `GIT_DIR` is the same class: poisoned, it must not shrink or empty the walk.
    The cache is cleared on both sides so a warm sibling key cannot answer for this row.
    """
    clear_discovery_cache()
    try:
        git = require_executable(GIT)
        narrow = tmp_path / "narrow.index"
        commit_env = {**git_env(), "GIT_INDEX_FILE": str(narrow)}
        run_cmd([git, "read-tree", "--empty"], cwd=REPO_ROOT, env=commit_env, check=True)
        run_cmd([git, "add", "--", "pyproject.toml"], cwd=REPO_ROOT, env=commit_env, check=True)
        hermetic = run_cmd([git, "ls-files", "*.py"], cwd=REPO_ROOT, env=git_env(), check=True)
        tracked = sorted(hermetic.stdout.splitlines())
        assert tracked, "the hermetic answer must name the tracked modules"
        monkeypatch.setenv("GIT_INDEX_FILE", str(narrow))
        found = [path.relative_to(REPO_ROOT).as_posix() for path in discovered_files(REPO_ROOT, "*.py")]
        assert found == tracked, (
            f"a one-entry index hid {len(tracked) - len(found)} of {len(tracked)} modules"
        )
        monkeypatch.delenv("GIT_INDEX_FILE")
        monkeypatch.setenv("GIT_DIR", str(tmp_path / "not-a-repo"))
        assert discovered_files(REPO_ROOT, "pyproject.toml") == (REPO_ROOT / "pyproject.toml",)
    finally:
        clear_discovery_cache()


def test_root_is_independent_of_the_callers_cwd() -> None:
    """REPO_ROOT is derived from this module's own location, never the caller's cwd,
    so importing the door from any working directory names this tree."""
    assert path_door.REPO_ROOT == pathlib.Path(path_door.__file__).resolve().parents[1]
    assert (path_door.REPO_ROOT / "pyproject.toml").is_file()
