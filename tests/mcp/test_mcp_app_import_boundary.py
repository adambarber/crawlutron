"""#1543 Wave 3: the MCP app is a client of the service, never a second implementation.

The library owns the tool contract and its in-process call sites; the app owns the
transport, so this gate measures the app's boundary and finds no service import there.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from tests._walk_primitives import canonical_tree
from tests.chokepoint_paths import APP_ROOTS, MCP_ROOT, relative_posix

#: The service's own implementation layers: a library protocol module importing one is a
#: second implementation, and an app module importing one is the boundary defect.
_IMPLEMENTATION_PREFIXES = (
    "crawlutron.config",
    "crawlutron.search",
    "crawlutron.service",
    "crawlutron.storage",
    "crawlutron.transport",
)

#: The ``crawlutron`` modules the app may import: the values it renders and the default
#: address it dials. A positive allow-list, because a prefix list admits every unnamed module.
_PERMITTED_CRAWLUTRON_MODULES = frozenset(
    {
        # The one caller-side console door (#1003): the parser builder and the
        # endpoint/key ladder -- values, not service implementation.
        "crawlutron.console",
        "crawlutron.deployment",
        # #2275: the one environment census every entry point runs before it serves;
        # a manifest reader, not a service implementation.
        "crawlutron.config.env_census",
        "crawlutron.models.json_value",
        "crawlutron.safety.json_safe",
    }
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
        "running_state.py",
        "transport.py",
    }
)

#: The roster table and the discover/list answers: in-process, yet the app reads them,
#: so they are the two library modules admitted beyond the sealed surface.
_IMPORTABLE_LIBRARY_MODULES = _SEALED_LIBRARY_MODULES | {"registry.py", "server.py"}

#: The library modules that ARE the service's in-process implementation, named one per
#: entry, so a new library file is a red until someone classifies it.
_IN_PROCESS_LIBRARY_MODULES = frozenset({"handlers.py", "registry.py", "server.py", "tool_results.py"})


def _app_root() -> pathlib.Path:
    """The MCP app's import root, derived from the same ``APP_ROOTS`` the gates walk."""
    roots = [root for root in APP_ROOTS if root.name == _APP_PACKAGE]
    assert len(roots) == 1, f"expected exactly one {_APP_PACKAGE} app root, got {roots}"
    return roots[0]


def _library_modules() -> frozenset[str]:
    """Every library module on disk: totality is a walk here, never a hand-kept roster."""
    return frozenset(path.name for path in MCP_ROOT.glob("*.py"))


def _unimportable_stems() -> frozenset[str]:
    """The library module stems the app may not import: the walk minus its allow-list."""
    return frozenset(name.removesuffix(".py") for name in _library_modules() - _IMPORTABLE_LIBRARY_MODULES)


def _refused(dotted: str) -> bool:
    """Whether one imported module name crosses the boundary.

    ``crawlutron`` is admitted only by exact allow-list entry, so ``crawlutron.config``
    is a red without being enumerated; a library module is refused by its stem.
    """
    if dotted == "crawlutron" or dotted.startswith("crawlutron."):
        return not any(dotted == ok or dotted.startswith(f"{ok}.") for ok in _PERMITTED_CRAWLUTRON_MODULES)
    if dotted.startswith("crawlutron_mcp."):
        return dotted.split(".")[1] in _unimportable_stems()
    return False


def _forbidden_imports(tree: ast.AST) -> frozenset[str]:
    """Every refused import a parsed module carries, at any nesting depth."""
    refused: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module is not None and not node.level:
            if _refused(node.module):
                refused.add(node.module)
            if node.module == "crawlutron_mcp":
                refused.update(
                    f"crawlutron_mcp.{alias.name}"
                    for alias in node.names
                    if alias.name in _unimportable_stems()
                )
        elif isinstance(node, ast.Import):
            refused.update(alias.name for alias in node.names if _refused(alias.name))
    return frozenset(refused)


def _import_names(tree: ast.AST) -> frozenset[str]:
    """Every absolute dotted module a parsed module imports, refused or not."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module is not None and not node.level:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return frozenset(names)


def _imported_modules(path: pathlib.Path) -> frozenset[str]:
    """Every refused module a source file imports, through the canonical parser."""
    return _forbidden_imports(canonical_tree(path))


def _service_imports(path: pathlib.Path) -> frozenset[str]:
    """Every implementation-layer module a source file imports (the library's own rule)."""
    names = _import_names(canonical_tree(path))
    return frozenset(name for name in names if name.startswith(_IMPLEMENTATION_PREFIXES))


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
        name: sorted(_service_imports(MCP_ROOT / name))
        for name in sorted(_SEALED_LIBRARY_MODULES)
        if _service_imports(MCP_ROOT / name)
    }
    assert not offenders, (
        "these library modules import the service's implementation; the port is the seam:\n"
        + "\n".join(f"{name}: {modules}" for name, modules in offenders.items())
    )


def test_the_app_scope_is_the_whole_app_and_nothing_else() -> None:
    """A near-empty scope would green over everything, so the walk is pinned as total."""
    modules = _app_modules()
    names = {path.name for path in modules}
    assert {"__main__.py", "http_transport.py", "server.py"} <= names, sorted(names)
    assert all(relative_posix(path).startswith(f"apps/mcp/src/{_APP_PACKAGE}/") for path in modules), modules


def test_every_library_module_is_classified() -> None:
    """A new library file cannot slip in uncounted: present minus sealed/in-process is empty."""
    classified = _SEALED_LIBRARY_MODULES | _IN_PROCESS_LIBRARY_MODULES
    unclassified = _library_modules() - classified
    assert not unclassified, (
        "a library module is unclassified: seal it, or name it in the in-process ledger "
        f"(and the app's import allow-list when the app may import it): {sorted(unclassified)}"
    )


def test_the_classification_rule_refuses_an_unnamed_module() -> None:
    """The totality rule's own bite: a relay module planted beside the surface is not admitted."""
    planted = _library_modules() | {"relay_bridge.py"}
    assert planted - (_SEALED_LIBRARY_MODULES | _IN_PROCESS_LIBRARY_MODULES) == frozenset({"relay_bridge.py"})


def test_the_in_process_ledger_names_real_importers() -> None:
    """The ledger is not decoration: every entry really does import the service implementation."""
    importers = {
        name: sorted(_service_imports(MCP_ROOT / name)) for name in sorted(_IN_PROCESS_LIBRARY_MODULES)
    }
    silent = [name for name, modules in importers.items() if not modules]
    assert not silent, f"these ledger entries import no service implementation: {silent}\n{importers}"


def test_the_permitted_surfaces_are_exactly_what_the_app_imports() -> None:
    """A widening allow-list would admit a module nothing imports, so both lists are pinned."""
    imported = {name for path in _app_modules() for name in _import_names(canonical_tree(path))}
    crawled = {name for name in imported if name == "crawlutron" or name.startswith("crawlutron.")}
    assert crawled == set(_PERMITTED_CRAWLUTRON_MODULES), sorted(crawled)
    library = {f"{name.split('.')[1]}.py" for name in imported if name.startswith("crawlutron_mcp.")}
    assert library <= _IMPORTABLE_LIBRARY_MODULES, sorted(library - _IMPORTABLE_LIBRARY_MODULES)
    unimported = {"__init__.py", "crawl_shaping.py", "running_state.py"}
    assert _IMPORTABLE_LIBRARY_MODULES - library == unimported, sorted(library)


@pytest.mark.parametrize(
    ("source", "refused"),
    [
        ("import crawlutron.storage.job_store\n", {"crawlutron.storage.job_store"}),
        ("from crawlutron.service.job_cores import claim\n", {"crawlutron.service.job_cores"}),
        ("from crawlutron.config.settings import Settings\n", {"crawlutron.config.settings"}),
        ("from crawlutron import config\n", {"crawlutron"}),
        ("from crawlutron_mcp.handlers import dispatch\n", {"crawlutron_mcp.handlers"}),
        ("from crawlutron_mcp import handlers\n", {"crawlutron_mcp.handlers"}),
        ("import crawlutron_mcp.tool_results\n", {"crawlutron_mcp.tool_results"}),
        ("from crawlutron.models.json_value import JsonValue\n", frozenset()),
        ("from crawlutron_mcp.registry import TOOLS_BY_NAME\n", frozenset()),
        ("from crawlutron_mcp.server import discover_result\n", frozenset()),
        ("from .http_transport import HttpServiceTransport\nfrom . import server\n", frozenset()),
    ],
)
def test_each_boundary_class_bites_by_module_name(source, refused) -> None:
    """Each named class is a red; the app's own imports and its relative doors are spared."""
    assert _forbidden_imports(ast.parse(source)) == frozenset(refused)
