"""The one path door: caller-owned root, surfaces derived from the uv manifest.

No derivation here depends on where a script or a test file happens to live.
"""

from __future__ import annotations

import ast
import pathlib
import sys
import tomllib
from collections.abc import Callable, Mapping
from functools import cache
from types import MappingProxyType, ModuleType
from typing import TYPE_CHECKING

from utils.git import run_git

if TYPE_CHECKING:
    SCAN_ROOTS: tuple[str, ...]
    PACKAGE_ROOTS: tuple[str, ...]
    APP_ROOT: pathlib.Path
    ADMISSION_ROOT: pathlib.Path
    REST_ROOT: pathlib.Path
    MCP_ROOT: pathlib.Path
    SDK_ROOT: pathlib.Path
    SAFE_URL_ROOT: pathlib.Path
    APP_ROOTS: tuple[pathlib.Path, ...]
    TRANSPORT_DIR: pathlib.Path


def _root() -> pathlib.Path:
    """The door's own root, confirmed by the uv manifest: never the caller's cwd."""
    root = pathlib.Path(__file__).resolve().parents[1]
    if not (root / "pyproject.toml").is_file():
        raise RuntimeError(f"path door is installed outside a uv project: {root}")
    return root


REPO_ROOT = _root()
TESTS_DIR = REPO_ROOT / "tests"


@cache
def _tracked_root_names(base: pathlib.Path) -> frozenset[str] | None:
    """The top-level names git tracks under ``base``, or None when git cannot answer.

    In a checkout membership is git's answer, never the shape of a directory on disk."""
    if not (base / ".git").exists():
        return None
    output = run_git("ls-files", "-z", root=base)
    if output is None:
        return None
    return frozenset(name.split("/", 1)[0] for name in output.decode().split("\0") if name)


def _is_python_bearing(entry: pathlib.Path) -> bool:
    """A root-level module, or a dir holding any code ``__pycache__`` aside."""
    if entry.is_file():
        return entry.suffix == ".py"
    return entry.is_dir() and any("__pycache__" not in q.parts for q in entry.rglob("*.py"))


@cache
def python_bearing_roots(base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """Every top-level python-bearing entry under ``base``, sorted: dirs holding any ``*.py``
    plus root-level ``*.py`` modules; hidden entries and symlinked trees (venvs) are skipped.
    In a checkout git membership decides what is shipped; a non-repo keeps the shape walk.
    """
    tracked = _tracked_root_names(base)
    roots = [
        entry.name
        for entry in base.iterdir()
        if not entry.is_symlink()
        and not entry.name.startswith(".")
        and (tracked is None or entry.name in tracked)
        and _is_python_bearing(entry)
    ]
    if not roots:
        raise AssertionError(f"no python-bearing roots under {base}: repo surface is empty")
    return tuple(sorted(roots))


@cache
def root_module_files(base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """The root-level python modules directly under ``base``, sorted: the root's own surface."""
    return tuple(entry for entry in python_bearing_roots(base) if (base / entry).is_file())


def uv_workspace_members(base: pathlib.Path = REPO_ROOT) -> tuple[str, ...] | None:
    """``[tool.uv.workspace].members`` from the root pyproject, or None when absent.

    The packaging truth's key: when a UV workspace declares members, PACKAGE_ROOTS
    derives from them; until then the current-layout fallback stands."""
    pyproject = base / "pyproject.toml"
    if not pyproject.is_file():
        return None
    try:
        with pyproject.open("rb") as handle:
            table = tomllib.load(handle)
    except tomllib.TOMLDecodeError:
        return None
    tool = table.get("tool")
    if not isinstance(tool, dict):
        return None
    workspace = tool.get("uv", {}).get("workspace") if isinstance(tool.get("uv"), dict) else None
    if not isinstance(workspace, dict):
        return None
    members = workspace.get("members")
    if not isinstance(members, list):
        return None
    return tuple(str(m) for m in members if isinstance(m, str))


def _expanded_members(base: pathlib.Path, pattern: str) -> tuple[str, ...]:
    """A member pattern as concrete member dirs, named repo-relatively.

    UV members are gitignore-style globs (``packages/*``); a literal path is its own
    match, and a dir is a member only when it carries uv's ``pyproject.toml``."""
    literal = base / pattern
    if (literal / "pyproject.toml").is_file():
        return (pattern,)
    return tuple(
        sorted(p.relative_to(base).as_posix() for p in base.glob(pattern) if (p / "pyproject.toml").is_file())
    )


def workspace_package_dirs(base: pathlib.Path = REPO_ROOT) -> Mapping[str, pathlib.Path]:
    """The root project plus every workspace member, keyed by base-relative path."""
    dirs: dict[str, pathlib.Path] = {".": base}
    for pattern in uv_workspace_members(base) or ():
        dirs.update({member: base / member for member in _expanded_members(base, pattern)})
    return MappingProxyType(dirs)


def workspace_project(directory: pathlib.Path) -> Mapping[str, object]:
    """A package's ``[project]`` table, keyed by string."""
    with (directory / "pyproject.toml").open("rb") as handle:
        project = tomllib.load(handle)["project"]
    if not isinstance(project, dict):
        raise AssertionError(f"[project] table is not a mapping in {directory}")
    return MappingProxyType({str(key): value for key, value in project.items()})


def _member_package_roots(base: pathlib.Path, members: tuple[str, ...]) -> tuple[str, ...]:
    """The python-bearing member dirs of a UV workspace, named repo-relatively.

    A member that holds any ``*.py`` is its own package root; a member with none
    is a stub (docs-only), not part of the packaging surface."""
    roots = [
        member
        for pattern in members
        for member in _expanded_members(base, pattern)
        if any("__pycache__" not in q.parts for q in (base / member).rglob("*.py"))
    ]
    if not roots:
        raise AssertionError(f"uv workspace members declare no python-bearing dirs under {base}: {members}")
    return tuple(sorted(set(roots)))


@cache
def package_roots(base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """The importable package dirs (derived packaging truth), sorted.

    A UV workspace declaration keys it; without one, the current-layout fallback
    (every top-level python-bearing dir) stands until the Wave A manifest arrives."""
    members = uv_workspace_members(base)
    if members is not None:
        return _member_package_roots(base, members)
    return tuple(root for root in python_bearing_roots(base) if (base / root).is_dir())


def hatch_wheel_target(manifest: Mapping[str, object]) -> Mapping[str, object] | None:
    """The ``[tool.hatch.build.targets.wheel]`` table from a parsed manifest, or None."""
    node: object = manifest
    for key in ("tool", "hatch", "build", "targets", "wheel"):
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
        if node is None:
            return None
    return node if isinstance(node, Mapping) else None


def _member_import_packages(base: pathlib.Path, member: str) -> tuple[str, ...]:
    """The import names a member's wheel ships, from its own ``packages`` list.

    A member without a wheel target is a stub container and ships nothing.
    """
    pyproject = base / member / "pyproject.toml"
    if not pyproject.is_file():
        return ()
    try:
        with pyproject.open("rb") as handle:
            table = tomllib.load(handle)
    except tomllib.TOMLDecodeError:
        return ()
    wheel = hatch_wheel_target(table)
    if wheel is None:
        return ()
    packages = wheel.get("packages")
    if not isinstance(packages, list):
        return ()
    return tuple(str(p) for p in packages if isinstance(p, str))


@cache
def import_roots(base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """The import-root package dirs (``packages/<member>/<import-name>``), derived.

    From each member's wheel ``packages`` truth; a new member lands here by its
    own pyproject, never a hand-typed list (#906). Memoized via @cache."""
    roots = [
        f"{member}/{pkg}" for member in package_roots(base) for pkg in _member_import_packages(base, member)
    ]
    if not roots:
        raise AssertionError(f"uv members declare no import roots under {base}")
    return tuple(sorted(set(roots)))


@cache
def member_src_roots(base: pathlib.Path = REPO_ROOT) -> tuple[pathlib.Path, ...]:
    """Every uv member's src dir, derived from the manifest, not hand-listed."""
    roots = [
        base / member / "src"
        for pattern in uv_workspace_members(base) or ()
        for member in _expanded_members(base, pattern)
        if (base / member / "src").is_dir()
    ]
    if not roots:
        raise AssertionError(f"uv members declare no src dirs under {base}")
    return tuple(sorted(roots))


@cache
def yoyo_migration_dirs(base: pathlib.Path = REPO_ROOT) -> tuple[pathlib.Path, ...]:
    """Where yoyo keeps migrations: a member src dir holding a ``migrations`` dir.

    yoyo names each migration module after its absolute path, so coverage can only
    match it through a path source; derive that path from the members, never list it.
    """
    dirs = sorted(path for src in member_src_roots(base) for path in src.rglob("migrations") if path.is_dir())
    if not dirs:
        raise AssertionError(f"uv members declare no migrations dirs under {base}")
    return tuple(dirs)


@cache
def member_import_names(base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """The import names the members ship, from each wheel's packages list."""
    names = [
        pathlib.PurePosixPath(pkg).name
        for member in package_roots(base)
        for pkg in _member_import_packages(base, member)
    ]
    if not names:
        raise AssertionError(f"uv members declare no import names under {base}")
    return tuple(sorted(set(names)))


def prepend_member_roots(base: pathlib.Path, search_path: list[str]) -> None:
    """Put this tree's member roots ahead of any editable install from another tree."""
    search_path[:0] = [str(root) for root in reversed(member_src_roots(base))]


def _holds_python(directory: pathlib.Path) -> bool:
    """True if a directory holds any code, ``__pycache__`` aside."""
    return directory.is_dir() and any("__pycache__" not in q.parts for q in directory.rglob("*.py"))


def get_test_roots(base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """The python-bearing test homes: the flat ``tests`` dir plus each
    ``packages/<member>/tests`` home, named repo-relatively and sorted. Each
    home is first-class: named, never merely covered by a member root."""
    flat = ("tests",) if _holds_python(base / "tests") else ()
    member_homes = sorted(
        f"{member}/tests" for member in package_roots(base) if _holds_python(base / member / "tests")
    )
    return tuple(sorted(set(flat) | set(member_homes)))


def scan_roots(base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """Every python-bearing entry under ``base``: package and top-level roots,
    minus the member containers a member root already covers. Per-package
    test homes go to :func:`get_test_roots` (a member root covers them, #908)."""
    packages = set(package_roots()) if base == REPO_ROOT else set(package_roots(base))
    package_paths = {pathlib.PurePosixPath(p) for p in packages}
    containers = {
        root
        for root in python_bearing_roots(base)
        if (base / root).is_dir() and any(pathlib.PurePosixPath(root) in pkg.parents for pkg in package_paths)
    }
    return tuple(sorted(packages | (set(python_bearing_roots(base)) - containers)))


def own_code_roots(base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """Top-level python roots outside workspace members, test homes and root modules."""
    excluded = set(package_roots(base)) | set(get_test_roots(base)) | set(root_module_files(base))
    return tuple(root for root in scan_roots(base) if root not in excluded)


#: The ``allowed`` spelling of a row that exempts every value in one file.
WHOLE_FILE = "\x00whole-file\x00"


#: Every fnmatch wildcard: a segment carrying one is not a literal segment.
_WILDCARDS = frozenset("*?[]")


def _refuse_unmatchable(pattern: str, allowed: str, justification: str) -> None:
    """Refuse the row shapes that exempt nothing or everything: an empty substring, a
    whole-file sentinel spelled with padding or carrying a NUL, a pattern with no
    literal segment, an empty justification, and a pattern that names no path.
    """
    if allowed != WHOLE_FILE and not allowed.strip():
        raise ValueError(
            f"exemption row for {pattern!r} has an empty allowed substring, which matches "
            f"every value; spell it WHOLE_FILE to exempt the whole file on purpose"
        )
    if allowed != WHOLE_FILE and "\x00" in allowed:
        raise ValueError(
            f"exemption row for {pattern!r} carries a NUL in its match value, which no source "
            f"line can contain, so it exempts nothing; spell WHOLE_FILE exactly or name a value"
        )
    if not pattern.strip():
        raise ValueError(
            f"exemption row {pattern!r} names no path: match() refuses an empty pattern, "
            f"so the row can never exempt anything; name the path it is about"
        )
    if not any(segment and _WILDCARDS.isdisjoint(segment) for segment in pattern.split("/")):
        raise ValueError(
            f"exemption row {pattern!r} has no literal path segment, so it exempts the "
            f"whole tree; name the directory or file the row is about"
        )
    if not justification.strip():
        raise ValueError(
            f"exemption row {pattern!r} has an empty justification, which both call sites "
            f"read as 'not exempt'; state the reason the row exists"
        )


@cache
def _validated_rows(
    exemptions: tuple[tuple[str, str, str], ...],
) -> tuple[tuple[str, str, str], ...]:
    """The same table, refused whole: a bad row cannot hide behind a match."""
    for row in exemptions:
        _refuse_unmatchable(*row)
    return exemptions


def is_exempt(relative: str, value: str, exemptions: tuple[tuple[str, str, str], ...]) -> str | None:
    """The justification of the row that exempts ``value`` in ``relative``, or None.

    The table is validated once up front, so a malformed row is refused even when a
    matching row comes first; a match always carries its stated reason.
    """
    path = pathlib.PurePosixPath(relative)
    for pattern, allowed, justification in _validated_rows(exemptions):
        if path != pathlib.PurePosixPath(pattern) and not path.match(pattern):
            continue
        if allowed == WHOLE_FILE or allowed in value:
            return justification
    return None


def _import_root(name: str) -> pathlib.Path:
    """The src root of the uv member shipping import package ``name``."""
    hits = [REPO_ROOT / rel for rel in import_roots() if pathlib.PurePosixPath(rel).name == name]
    if len(hits) != 1:
        raise AssertionError(f"expected one uv member shipping {name!r}, got {hits}")
    return hits[0]


def _app_roots() -> tuple[pathlib.Path, ...]:
    """Every app-surface import root: the packages the gates govern behaviour on."""
    return (
        _import_root("crawlutron"),
        _import_root("crawlutron_admit"),
        _import_root("crawlutron_rest"),
        _import_root("crawlutron_mcp"),
        _import_root("safe_url"),
        # The CLI app is a client of the service, never a rest layer: it is an app
        # surface, so moving it out of packages/rest must not move it out of the gates.
        _import_root("crawlutron_cli"),
        # The service app is the deployable unit; its runtime contract is governed too.
        _import_root("crawlutron_service"),
        # The MCP app is a client of the service, never a rest layer: an app surface,
        # so the behaviour gates keep governing it now that it owns real code.
        _import_root("crawlutron_mcp_app"),
        # crawlutron-extract ships a real wheel (packages/extract) and is governed
        # like every other app surface through this root.
        _import_root("crawlutron_extract"),
    )


_DERIVATIONS: Mapping[str, Callable[[], object]] = MappingProxyType(
    {
        "PACKAGE_ROOTS": package_roots,
        "SCAN_ROOTS": scan_roots,
        "APP_ROOT": lambda: _app_roots()[0],
        "ADMISSION_ROOT": lambda: _app_roots()[1],
        "REST_ROOT": lambda: _app_roots()[2],
        "MCP_ROOT": lambda: _app_roots()[3],
        "SDK_ROOT": lambda: _import_root("crawlutron_sdk"),
        "SAFE_URL_ROOT": lambda: _app_roots()[4],
        "APP_ROOTS": _app_roots,
        "TRANSPORT_DIR": lambda: _app_roots()[0] / "transport",
    }
)


@cache
def _surface(name: str) -> object:
    """Derive a named surface once; the memo lives in the function, not module state."""
    return _DERIVATIONS[name]()


def __getattr__(name: str) -> object:
    """Serve every derived name through the same write-once cache."""
    if name not in _DERIVATIONS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return _surface(name)


_SEALED: dict[int, Mapping[str, object]] = {}


class _FrozenModule(ModuleType):
    """A module whose names are served from an immutable snapshot, not its dict."""

    def __getattribute__(self, name: str) -> object:
        sealed = _SEALED.get(id(self))
        if sealed is not None and name in sealed:
            return sealed[name]
        return super().__getattribute__(name)

    def __setattr__(self, name: str, value: object) -> None:
        if id(self) in _SEALED:
            raise AttributeError(f"{self.__name__}.{name} is immutable")
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if id(self) in _SEALED:
            raise AttributeError(f"{self.__name__}.{name} is immutable")
        super().__delattr__(name)


def freeze_module(module: ModuleType) -> None:
    """Seal a module's public names against dict writes, deletion, and class swaps."""
    sealed = MappingProxyType(
        {key: value for key, value in module.__dict__.items() if not key.startswith("__")}
    )
    _SEALED[id(module)] = sealed
    module.__dict__["_frozen"] = True
    module.__class__ = _FrozenModule


def path_components(expr: ast.expr) -> list[ast.expr]:
    """Flatten ``a / b``, ``os.path.join(a, b)``, and ``Path(a)`` to components.

    Components stay expressions: the caller classifies them, never this helper.
    """
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
        return [*path_components(expr.left), *path_components(expr.right)]
    if isinstance(expr, ast.Call):
        name = getattr(expr.func, "attr", None) or getattr(expr.func, "id", None)
        if name in {"Path", "PurePath"} and expr.args:
            return path_components(expr.args[0])
        if name == "join" and expr.args:
            return [part for arg in expr.args for part in path_components(arg)]
    return [expr]


def json_files_under(root: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """Every ``*.json`` under ``root``, sorted; the one walk the snapshot gates share."""
    if not root.is_dir():
        return ()
    return tuple(sorted(path for path in root.rglob("*.json") if "__pycache__" not in path.parts))


def files_matching(root: pathlib.Path, *patterns: str) -> tuple[pathlib.Path, ...]:
    """Every path under ``root`` matching one of ``patterns``, sorted by name."""
    return tuple(
        sorted((path for pattern in patterns for path in root.glob(pattern)), key=lambda path: path.name)
    )


def file_bytes(path: pathlib.Path) -> bytes:
    """The raw bytes of one file: the byte-read door shared by scripts."""
    return path.read_bytes()


def write_bytes(path: pathlib.Path, data: bytes) -> None:
    """Write raw bytes to one file: the byte-write door shared by scripts."""
    path.write_bytes(data)


def relative_posix(path: pathlib.Path) -> str:
    """The repo-relative path label a detector names a finding by."""
    return path.relative_to(REPO_ROOT).as_posix()


freeze_module(sys.modules[__name__])
