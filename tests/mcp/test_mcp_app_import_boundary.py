"""#1543 Wave 3: the MCP app is a client of the service, never a second implementation.

The library owns the tool contract and its in-process call sites; the app owns the
transport, so this gate measures the app's boundary and finds no service import there.
"""

from __future__ import annotations

import ast
import pathlib

from tests._walk_primitives import canonical_tree
from tests.chokepoint_paths import APP_ROOTS, MCP_ROOT, relative_posix

#: The service's own implementation layers. An MCP app module importing either is a
#: second copy of the service, not a client of it.
_FORBIDDEN_PREFIXES = (
    "crawlutron.service",
    "crawlutron.storage",
    "crawlutron.search",
    "crawlutron.transport",
)

#: The app package whose boundary is governed, and the library's protocol surface,
#: which must stay a pure library (no service import of its own).
_APP_PACKAGE = "crawlutron_mcp_app"
_SEALED_LIBRARY_MODULES = frozenset(
    {
        "__init__.py",
        "constants.py",
        "crawl_shaping.py",
        "protocol.py",
        "transport.py",
    }
)


def _app_root() -> pathlib.Path:
    """The MCP app's import root, derived from the same ``APP_ROOTS`` the gates walk."""
    roots = [root for root in APP_ROOTS if root.name == _APP_PACKAGE]
    assert len(roots) == 1, f"expected exactly one {_APP_PACKAGE} app root, got {roots}"
    return roots[0]


def _forbidden_imports(tree: ast.AST) -> frozenset[str]:
    """Every forbidden module a parsed module imports, at any nesting depth."""
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            if node.module.startswith(_FORBIDDEN_PREFIXES):
                imported.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(_FORBIDDEN_PREFIXES):
                    imported.add(alias.name)
    return frozenset(imported)


def _imported_modules(path: pathlib.Path) -> frozenset[str]:
    """Every forbidden module a source file imports, through the canonical parser."""
    return _forbidden_imports(canonical_tree(path))


def _app_modules() -> tuple[pathlib.Path, ...]:
    """Every Python module the app ships (``__pycache__`` carries no source)."""
    return tuple(sorted(path for path in _app_root().rglob("*.py") if "__pycache__" not in path.parts))


def test_the_app_imports_no_service_implementation() -> None:
    """The app reaches the service over the wire only: zero in-process service imports."""
    offenders = {relative_posix(path): sorted(_imported_modules(path)) for path in _app_modules()}
    named = {name: modules for name, modules in offenders.items() if modules}
    assert not named, (
        "the MCP app imports the service's own implementation layers; the HTTP transport "
        "port is the only allowed seam:\n"
        + "\n".join(f"{name}: {modules}" for name, modules in named.items())
    )


def test_the_library_protocol_surface_stays_a_pure_library() -> None:
    """The protocol/port/shaping surface imports no service implementation either."""
    offenders = {
        name: sorted(_imported_modules(MCP_ROOT / name))
        for name in _SEALED_LIBRARY_MODULES
        if _imported_modules(MCP_ROOT / name)
    }
    assert not offenders, (
        "these library modules import the service's implementation; the port is the seam:\n"
        + "\n".join(f"{name}: {modules}" for name, modules in offenders.items())
    )


def test_the_app_scope_is_the_whole_app_and_nothing_else() -> None:
    """A near-empty scope would green over everything, so the walk is pinned as total."""
    modules = _app_modules()
    names = {path.name for path in modules}
    assert {"__main__.py", "http_transport.py", "server.py", "service_url.py"} <= names, sorted(names)
    assert all(relative_posix(path).startswith(f"apps/mcp/src/{_APP_PACKAGE}/") for path in modules), modules


def test_the_detector_names_every_forbidden_import_shape() -> None:
    """An in-memory module proves both import shapes are detected, and the library is spared."""
    tree = ast.parse(
        "import crawlutron.storage.job_store\n"
        "from crawlutron.service.job_cores import claim\n"
        "from crawlutron_mcp.registry import TOOLS_BY_NAME\n"
    )
    assert _forbidden_imports(tree) == frozenset(
        {"crawlutron.storage.job_store", "crawlutron.service.job_cores"}
    )


def test_the_library_keeps_its_in_process_implementation() -> None:
    """The detector is not vacuous: the library's handler layer really does import the service.

    That layer is the service's own MCP implementation and stays; this test pins that the
    gate's mechanical scope finds such imports where they legitimately live.
    """
    importers = {
        name: sorted(_imported_modules(MCP_ROOT / name))
        for name in ("handlers.py", "registry.py", "tool_results.py", "server.py")
        if _imported_modules(MCP_ROOT / name)
    }
    assert importers, "the in-process implementation vanished: the app-scope gate proves nothing"
