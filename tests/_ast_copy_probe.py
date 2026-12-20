"""Shared assertion that two parsed copies are mutation-isolated."""

from __future__ import annotations

import ast
from collections.abc import Callable


def assert_copies_mutation_isolated(read: Callable[[], ast.Module]) -> None:
    """Mutating one caller's tree must not affect another caller's tree."""
    tree1, tree2 = read(), read()
    initial_dump1, initial_dump2 = ast.dump(tree1), ast.dump(tree2)
    bogus_node = ast.Expr(value=ast.Constant(value="MUTATED", lineno=99999))
    tree1.body.append(bogus_node)
    assert ast.dump(tree2) == initial_dump2, "tree2 was corrupted by tree1's mutation"
    assert ast.dump(tree1) != initial_dump1, "tree1 mutation not reflected"
