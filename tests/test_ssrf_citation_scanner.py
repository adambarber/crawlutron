"""Exact finite-scanner rows for SSRF citations, mentions, adjacent tokens and index cells."""

from __future__ import annotations

import ast

import pytest

from scripts.doc_blocks import (
    AdjacentToken,
    after_path_token,
    before_path_token,
    index_symbols,
    mention_findall,
    scan_citations,
    scan_mentions,
)
from tests._walk_primitives import canonical_tree
from tests.chokepoint_paths import REPO_ROOT

_SCANNER_MODULES = (
    "scripts/gen_ssrf_symbol_index.py",
    "scripts/doc_blocks.py",
)


def _regex_import_lines(tree: ast.AST) -> list[int]:
    """Every regex module import or ``re.<member>`` use in one AST."""
    found: list[int] = []
    nodes = tuple(ast.walk(tree))
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "re":
                    found.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            if node.module is not None and node.module.split(".")[0] == "re":
                found.append(node.lineno)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "re":
            found.append(node.lineno)
    return sorted(found)


@pytest.mark.parametrize("relative", _SCANNER_MODULES)
def test_ssrf_scanner_modules_have_no_regex_imports_or_uses(relative: str) -> None:
    """The generator and finite scanner carry no regex module import or use."""
    assert _regex_import_lines(canonical_tree(REPO_ROOT / relative)) == [], relative


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        ("`foo` (`a.py:1`)\n", [("foo", "a.py", (1,))]),
        ("`foo`  \t\n (`a.py:1-2`)\n", [("foo", "a.py", (1, 2))]),
        ("`foo` (`a-b.c_d/e.py:5`)\n", [("foo", "a-b.c_d/e.py", (5,))]),
        ("`foo` (`a.py:1`)\n`bar` (`b.py:7-9`)\n", [("foo", "a.py", (1,)), ("bar", "b.py", (7, 9))]),
        ("`foo`(`a.py:1`)\n", []),
        ("`foo` (`a.py`)\n", []),
        ("`foo` (`a.py:1-`)\n", []),
        ("`foo` (`a.py:1-x`)\n", []),
        ("foo (`a.py:1`)\n", []),
    ),
)
def test_citations_accept_exactly_one_form(
    text: str, expected: list[tuple[str, str, tuple[int, ...]]]
) -> None:
    """Only exact backticked symbol then whitespace then parenthesized path:line matches."""
    assert [(match.symbol, match.location, match.span) for match in scan_citations(text)] == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        ("`path.py:1-2`", [("path.py", "1", "2")]),
        ("path.py", [("path.py", "", "")]),
        ("x `a/b.py:3` y", [("a/b.py", "3", "")]),
        ("foo.py:1-x", [("foo.py", "1", "")]),
        ("foo.py:abc", [("foo.py", "", "")]),
        ("foo.pybar", [("foo.py", "", "")]),
        ("foo.py.py:1-2", [("foo.py.py", "1", "2")]),
        ("``foo.py``", [("foo.py", "", "")]),
        ("foo.py:١٢", [("foo.py", "١٢", "")]),
    ),
)
def test_mentions_exact_findall_wording(text: str, expected: list[tuple[str, str, str]]) -> None:
    """Path mention extraction matches the exact documented tuple wording."""
    assert mention_findall(text) == expected
    assert [(m.location, m.start_line, m.end_line) for m in scan_mentions(text)] == expected


def test_adjacent_tokens_keep_exact_group_text() -> None:
    """Adjacent token text, name and backtick flag match the exact citation-form wording."""
    assert before_path_token("`sym` in ") == AdjacentToken("`sym` in ", "sym", True)
    assert before_path_token("sym (") == AdjacentToken("sym (", "sym", False)
    assert after_path_token(" `sym`)") == AdjacentToken(" `sym`", "sym", True)
    assert after_path_token(" sym)") == AdjacentToken(" sym", "sym", False)
    assert after_path_token("\n`sym`") is None


def test_index_symbols_extracts_exact_table_cells() -> None:
    """Index symbol scanner extracts the first backticked cell of each row."""
    text = "| `ghost_symbol` | `ghost.py` |\n| `other` | x |\n"
    assert index_symbols(text) == {"ghost_symbol", "other"}
    assert index_symbols("| `a\nb` | x |") == {"a\nb"}
