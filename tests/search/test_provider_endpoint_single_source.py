"""Every provider endpoint URL lives in ``providers.py``: the one registry home (#386).

The module sweep is DERIVED from the workspace members and compared with a declared
admission table, so a new provider module reds until a human admits it deliberately.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from crawlutron.search.providers import PROVIDER_ENDPOINTS
from tests._walk_primitives import workspace_package_dirs
from tests.chokepoint_walks import canonical_tree, lineno, nodes_of

#: Every ``providers*.py`` module, and whether it MAY restate a registry endpoint.
#: The derived module set must EQUAL these keys (#1818): a roster is allowed only beside its derivation.
_ADMITTED_SWEEP = {
    "providers.py": True,
    "providers_api.py": False,
    "providers_html.py": False,
}


def _search_package() -> Path:
    """The one workspace member directory that holds ``crawlutron/search``."""
    candidates = [d / "src" / "crawlutron" / "search" for d in workspace_package_dirs().values()]
    found = [path for path in candidates if path.is_dir()]
    assert len(found) == 1, f"crawlutron/search must live in one workspace member: {found}"
    return found[0]


def _provider_modules() -> tuple[Path, ...]:
    """Every provider module, DERIVED from the workspace members, never listed."""
    return tuple(sorted(_search_package().glob("providers*.py")))


def _literal_text(node: ast.AST) -> str | None:
    """A string constant's text, or an adjacent/``+``-joined run folded as Python sews it."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal_text(node.left), _literal_text(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _module_literals(path: Path) -> dict[str, int]:
    """Every string literal in the module as ``text -> line``, read from the AST.

    A runtime-assembled endpoint (``BASE + suffix`` over names) has no literal and
    is invisible here; the declared table is what makes that absence visible.
    """
    found: dict[str, int] = {}
    for node in nodes_of(canonical_tree(path)):
        text = _literal_text(node)
        if text is not None:
            found.setdefault(text, lineno(node))
    return found


def _registry_literals(path: Path) -> dict[str, int]:
    """The module's literals that name a registry endpoint, with their lines."""
    return {text: line for text, line in _module_literals(path).items() if text in PROVIDER_ENDPOINTS}


def test_registry_matches_declared_urls() -> None:
    """The home module still spells every registry endpoint: an empty read reds here."""
    declared = _registry_literals(_search_package() / "providers.py")
    missing = PROVIDER_ENDPOINTS - set(declared)
    assert not missing, f"the registry names endpoints providers.py does not declare: {sorted(missing)}"


def test_every_provider_module_is_admitted_to_the_gate() -> None:
    """The derived sweep equals the admission table, so a fourth module cannot slip in unseen."""
    derived = {path.name for path in _provider_modules()}
    assert derived == set(_ADMITTED_SWEEP), (
        "the provider module set moved; admit or retire it in _ADMITTED_SWEEP: "
        f"derived={sorted(derived)}, admitted={sorted(_ADMITTED_SWEEP)}"
    )


def test_the_endpoint_census_is_live_in_both_directions() -> None:
    """Each module's endpoint-bearing status equals its admitted row.

    A module whose sweep goes blind and one that newly carries an endpoint both red
    here, rather than either being silently read as clean.
    """
    actual = {path.name: bool(_registry_literals(path)) for path in _provider_modules()}
    assert actual == _ADMITTED_SWEEP, (
        f"endpoint-bearing status drifted: derived={actual}, admitted={_ADMITTED_SWEEP}"
    )


@pytest.mark.parametrize(
    "module",
    [path for path in _provider_modules() if not _ADMITTED_SWEEP.get(path.name, False)],
    ids=lambda path: path.name,
)
def test_no_endpoint_literal_outside_providers(module: Path) -> None:
    leaked = _registry_literals(module)
    lines = sorted(leaked.items(), key=lambda pair: pair[1])
    assert not leaked, f"{module.name} restates registry endpoints: {[f'{t!r} at {n}' for t, n in lines]}"
