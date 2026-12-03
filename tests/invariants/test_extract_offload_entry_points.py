"""The raw extractor has one door: an app module may not bind it itself.

A module importing ``crawlutron_extract.extract`` directly regains an unbounded
parse, so this gate names every such binding except the offload door's own.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Iterable

from tests._walk_primitives import discovered_files, member_src_roots
from tests.chokepoint_paths import REPO_ROOT

#: The one module allowed to bind the raw extractor: the offload door itself.
_DOOR = REPO_ROOT / "packages/core/src/crawlutron/transport/extraction_offload.py"

#: The package whose raw ``extract`` must never be bound outside the door.
_PACKAGE = "crawlutron_extract"


def _redirects(tree: ast.Module) -> tuple[set[str], set[str]]:
    """The module aliases and the local names a module binds ``extract`` under."""
    modules: set[str] = set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == _PACKAGE)
        elif isinstance(node, ast.ImportFrom) and node.module == _PACKAGE:
            names.update(alias.asname or alias.name for alias in node.names if alias.name == "extract")
    return modules, names


def _sites(path: pathlib.Path, tree: ast.Module) -> tuple[str, ...]:
    """Every binding or call of the raw extractor in one module, named by line."""
    modules, names = _redirects(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == _PACKAGE:
            if any(alias.name == "extract" for alias in node.names):
                found.append(f"{path}:{node.lineno} imports {_PACKAGE}.extract")
        elif isinstance(node, ast.Import):
            found.extend(
                f"{path}:{node.lineno} imports {alias.name}" for alias in node.names if alias.name == _PACKAGE
            )
        elif isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "extract"
                and isinstance(func.value, ast.Name)
                and func.value.id in modules
            ):
                found.append(f"{path}:{node.lineno} calls {func.value.id}.extract")
            elif isinstance(func, ast.Name) and func.id in names:
                found.append(f"{path}:{node.lineno} calls {func.id}")
    return tuple(found)


def discover_raw_extract_sites(
    modules: Iterable[tuple[pathlib.Path, ast.Module]],
) -> tuple[str, ...]:
    """Every ungoverned binding of the raw extractor in the given modules."""
    found: list[str] = []
    for path, tree in modules:
        if path == _DOOR:
            continue
        found.extend(_sites(path, tree))
    return tuple(found)


def _app_modules() -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """Every module under a member's ``src``, parsed: the shipped app surface."""
    return tuple(
        (path, ast.parse(text))
        for root in member_src_roots()
        for path, text in discovered_files(root, "*.py", include_content=True).items()
    )


def test_only_the_offload_door_binds_the_raw_extractor():
    """A direct binding anywhere outside the door reds, naming file and line."""
    sites = discover_raw_extract_sites(_app_modules())
    assert sites == (), "an unbounded extractor binding bypasses the offload door:\n" + "\n".join(sites)


def test_the_gate_is_silent_for_the_door_and_for_other_package_symbols():
    """Non-vacuity: the door and a sibling symbol stay quiet, a new binding reds."""
    synthetic = REPO_ROOT / "packages/core/src/crawlutron/service/_new_site.py"
    offending = ast.parse(
        "from crawlutron_extract import extract as _package_extract\n"
        "def shape():\n    return _package_extract(b'body', 'text/html')\n"
    )
    sibling = ast.parse("from crawlutron_extract import DEFAULT_LIMITS\n")
    module_alias = ast.parse(
        "import crawlutron_extract\n"
        "def shape():\n    return crawlutron_extract.extract(b'body', 'text/html')\n"
    )
    sites = discover_raw_extract_sites(
        [
            (_DOOR, ast.parse("import crawlutron_extract\n")),
            (synthetic, offending),
            (synthetic, sibling),
            (synthetic, module_alias),
        ]
    )
    assert set(sites) == {
        f"{synthetic}:1 imports {_PACKAGE}.extract",
        f"{synthetic}:3 calls _package_extract",
        f"{synthetic}:1 imports {_PACKAGE}",
        f"{synthetic}:3 calls crawlutron_extract.extract",
    }, sites
