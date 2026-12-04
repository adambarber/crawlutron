"""The raw extractor has one door: an app module may not reach it itself.

A call to ``crawlutron_extract.extract`` regains an unbounded parse; a computed
``getattr`` name cannot be caught statically, so the rule states that limit.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Iterable

import pytest

from tests._walk_primitives import discovered_files, member_src_roots
from tests.chokepoint_paths import REPO_ROOT

#: The one module allowed to bind the raw extractor: the offload door itself.
_DOOR = REPO_ROOT / "packages/core/src/crawlutron/transport/extraction_offload.py"

#: The package whose raw ``extract`` must never be reached outside the door.
_PACKAGE = "crawlutron_extract"

#: The attribute a module must touch to reach the unbounded parse.
_RAW = "extract"


def _redirects(tree: ast.Module) -> tuple[set[str], set[str]]:
    """The module aliases and the local names a module binds ``extract`` under."""
    modules: set[str] = set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == _PACKAGE)
        elif isinstance(node, ast.ImportFrom) and node.module == _PACKAGE:
            names.update(alias.asname or alias.name for alias in node.names if alias.name == _RAW)
    return modules, names


def _call_shape(func: ast.expr, args: list[ast.expr], modules: set[str], names: set[str]) -> str | None:
    """How one call reaches the raw extractor, or ``None`` when it does not."""
    if (
        isinstance(func, ast.Attribute)
        and func.attr == _RAW
        and isinstance(func.value, ast.Name)
        and func.value.id in modules
    ):
        return f"calls {func.value.id}.{_RAW}"
    if isinstance(func, ast.Name) and func.id in names:
        return f"calls {func.id}"
    if (
        isinstance(func, ast.Name)
        and func.id == "getattr"
        and len(args) >= 2
        and isinstance(args[0], ast.Name)
        and args[0].id in modules
        and isinstance(args[1], ast.Constant)
        and args[1].value == _RAW
    ):
        return f"getattr's {args[0].id}.{_RAW}"
    return None


def _sites(path: pathlib.Path, tree: ast.Module) -> tuple[str, ...]:
    """Every binding or call of the raw extractor in one module, named by line.

    A bare ``import crawlutron_extract`` is innocent: a module importing the
    package for ``Extraction`` reaches nothing unbounded and stays quiet.
    """
    modules, names = _redirects(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == _PACKAGE:
            if any(alias.name == _RAW for alias in node.names):
                found.append(f"{path}:{node.lineno} imports {_PACKAGE}.{_RAW}")
            elif any(alias.name == "*" for alias in node.names):
                found.append(f"{path}:{node.lineno} imports {_PACKAGE}.*")
        elif isinstance(node, ast.Call):
            shape = _call_shape(node.func, node.args, modules, names)
            if shape is not None:
                found.append(f"{path}:{node.lineno} {shape}")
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


def test_only_the_offload_door_calls_the_raw_extractor():
    """A direct call anywhere outside the door reds, naming file and line."""
    sites = discover_raw_extract_sites(_app_modules())
    assert sites == (), "an unbounded extractor call bypasses the offload door:\n" + "\n".join(sites)


#: (source, expected (line, message) pairs): the rule's failure matrix, one row per shape.
_CALL_MATRIX = [
    ("import crawlutron_extract\n", ()),
    (
        "import crawlutron_extract\ncrawlutron_extract.extract(b'x', 'text/html')\n",
        ((2, "calls crawlutron_extract.extract"),),
    ),
    ("import crawlutron_extract as pkg\npkg.extract(b'x', 'text/html')\n", ((2, "calls pkg.extract"),)),
    (
        "import crawlutron_extract\ngetattr(crawlutron_extract, 'extract')(b'x', 'text/html')\n",
        ((2, "getattr's crawlutron_extract.extract"),),
    ),
    ("import crawlutron_extract\ncrawlutron_extract.Extraction()\n", ()),
    ("from crawlutron_extract import Extraction\n", ()),
    ("from crawlutron_extract import extract\n", ((1, "imports crawlutron_extract.extract"),)),
    (
        "from crawlutron_extract import extract as raw\nraw(b'x', 'text/html')\n",
        ((1, "imports crawlutron_extract.extract"), (2, "calls raw")),
    ),
    ("from crawlutron_extract import *\n", ((1, "imports crawlutron_extract.*"),)),
]


@pytest.mark.parametrize(("source", "expected"), _CALL_MATRIX)
def test_the_gate_bans_the_call_and_stays_quiet_on_an_import(source, expected):
    """An import for a sibling symbol is innocent; reaching ``extract`` is not."""
    synthetic = REPO_ROOT / "packages/core/src/crawlutron/service/_new_site.py"
    sites = discover_raw_extract_sites([(synthetic, ast.parse(source))])
    assert sites == tuple(f"{synthetic}:{line} {message}" for line, message in expected)


def test_the_door_itself_is_silent():
    """The offload door reaches the extractor by design; the gate never reports it."""
    assert discover_raw_extract_sites([(_DOOR, ast.parse("import crawlutron_extract\n"))]) == ()
