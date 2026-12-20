"""Helper for computing a module's owned public symbols."""

from __future__ import annotations

import ast

from tests.invariants._shared import top_level_bindings


def _owned_public_symbols(tree: ast.Module) -> set[str]:
    """Public (non-underscore) symbols bound at module level of ``tree``."""
    return {name for name in top_level_bindings(tree, include_imports=False) if not name.startswith("_")}
