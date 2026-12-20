"""The walk helpers' public door; definitions live in ``tests/_walk_*.py``.

Every ``from tests.chokepoint_walks import ...`` in the tree resolves here.
"""

import ast
import pathlib
from collections.abc import Iterable

from tests._walk_assertions import (
    assert_detector,
    assert_fires_once,
    assert_stays_clean,
)
from tests._walk_membership import (
    literal_keyword_membership_offenders,
    non_member_literals,
    real_members,
)
from tests._walk_primitives import (
    attribute_call_on,
    canonical_tree,
    canonical_tree_from_source,
    clear_discovery_cache,
    discovered_files,
    enclosing_function,
    file_tree,
    lineno,
    nodes_of,
    offender,
    offender_at,
    parent_map,
    parsed_source,
    read_file_text,
    tree_paths_under,
    trees_under,
)
from tests._walk_readers import (
    annotated_args,
    assignment_calls,
    assignment_targets,
    assignments,
    async_function_defs,
    attribute_calls,
    attribute_reads,
    bare_call_names,
    call_nodes,
    callable_defs,
    class_defs,
    comprehensions,
    dict_displays,
    f_strings,
    from_imports,
    import_statements,
    imported_module_names,
    local_nodes,
    local_subtree,
    name_reads,
    or_nodes,
    plain_imports,
    returns,
    string_literals,
    subscript_reads,
    target_names,
    try_blocks,
    unannotated_writes,
    unary_ops,
    with_blocks,
    writes,
)
from tests._walk_resolution import (
    bare_callee,
    call_keyword_arguments,
    call_keyword_values,
    call_leaf_name,
    calls_named,
    calls_named_leaf,
    calls_to_any,
    has_method_call,
    literal_text,
    local_call_leaf_names,
    module_name,
    named_calls_to_any,
    numbered_lines,
    resolved_call_name,
    resolved_calls_named,
    resolved_expr_name,
    single_target_name_assignments,
    string_argument,
    string_argument_node,
    string_constant,
)
from tests._walk_trees import (
    SANCTIONED,
    app_offenders,
    app_python_files,
    app_trees,
    functions,
    offenders_over_functions,
    trees_excluding,
)

__all__ = [
    "SANCTIONED",
    "annotated_args",
    "app_offenders",
    "app_python_files",
    "app_trees",
    "assert_detector",
    "assert_fires_once",
    "assert_stays_clean",
    "assignment_calls",
    "assignment_targets",
    "assignments",
    "async_function_defs",
    "attribute_call_on",
    "attribute_calls",
    "attribute_reads",
    "bare_call_names",
    "bare_callee",
    "call_keyword_arguments",
    "call_keyword_values",
    "call_leaf_name",
    "call_nodes",
    "call_offenders",
    "callable_defs",
    "calls_named",
    "calls_named_leaf",
    "calls_to_any",
    "canonical_tree",
    "canonical_tree_from_source",
    "class_defs",
    "clear_discovery_cache",
    "comprehensions",
    "dict_displays",
    "discovered_files",
    "enclosing_function",
    "f_strings",
    "file_tree",
    "from_imports",
    "functions",
    "has_method_call",
    "import_statements",
    "imported_module_names",
    "lineno",
    "literal_keyword_membership_offenders",
    "literal_text",
    "local_call_leaf_names",
    "local_nodes",
    "local_subtree",
    "module_name",
    "name_reads",
    "named_calls_to_any",
    "nodes_of",
    "non_member_literals",
    "numbered_lines",
    "offender",
    "offender_at",
    "offender_list",
    "offenders_over_functions",
    "or_nodes",
    "parent_map",
    "parsed_source",
    "plain_imports",
    "read_file_text",
    "real_members",
    "resolved_call_name",
    "resolved_calls_named",
    "resolved_expr_name",
    "returns",
    "single_target_name_assignments",
    "stmt_offenders",
    "string_argument",
    "string_argument_node",
    "string_constant",
    "string_literals",
    "subscript_reads",
    "target_names",
    "tree_paths_under",
    "trees_excluding",
    "trees_under",
    "try_blocks",
    "unannotated_writes",
    "unary_ops",
    "with_blocks",
    "writes",
]


def call_offenders(tree: ast.Module, path: pathlib.Path, predicate, message: str) -> list[str]:
    """Offender strings for every ``ast.Call`` in ``tree`` that ``predicate`` accepts."""
    return [
        offender_at(path, node, message)
        for node in nodes_of(tree)
        if isinstance(node, ast.Call) and predicate(node)
    ]


def offender_list(path: pathlib.Path, found: Iterable[tuple[ast.AST, str]]) -> list[str]:
    """Render every ``(node, detail)`` pair as one offender line, in order."""
    return [offender_at(path, node, detail) for node, detail in found]


def stmt_offenders(
    tree: ast.Module,
    path: pathlib.Path,
    outer_match,
    stmt_match,
    message: str,
) -> list[str]:
    """Offender strings for statements matching ``stmt_match`` inside nodes matching ``outer_match``."""
    out: list[str] = []
    for node in nodes_of(tree):
        if not outer_match(node):
            continue
        for stmt in ast.walk(node):
            if stmt_match(stmt):
                out.append(offender_at(path, stmt, message))
    return out
