"""Helper for computing a module's owned public symbols."""

from __future__ import annotations

import ast

from tests.chokepoint_walks import assignment_targets


def _owned_public_symbols(tree: ast.Module) -> set[str]:
    """Public (non-underscore) symbols bound at module level of ``tree``."""
    public: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                public.add(node.name)
        elif isinstance(node, ast.TypeAlias):
            if not node.name.id.startswith("_"):
                public.add(node.name.id)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = assignment_targets(node)
            public.update(
                target.id
                for target in targets
                if isinstance(target, ast.Name) and not target.id.startswith("_")
            )
    return public
