"""Exact finite-scanner, content-pin and planted-guard rows for the SSRF doc gates."""

from __future__ import annotations

import ast
from typing import SupportsIndex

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
from scripts.gen_ssrf_symbol_index import defects
from tests._walk_primitives import canonical_tree, read_file_text
from tests.chokepoint_paths import REPO_ROOT

_SCANNER_MODULES = (
    "scripts/gen_ssrf_symbol_index.py",
    "scripts/doc_blocks.py",
)


def _dynamic_regex_import(node: ast.Call) -> bool:
    """Whether a direct __import__/import_module call targets the re module."""
    func = node.func
    if isinstance(func, ast.Name):
        is_import = func.id == "__import__"
    elif isinstance(func, ast.Attribute):
        is_import = func.attr == "import_module"
    else:
        is_import = False
    if not is_import:
        return False
    values = [*node.args, *(keyword.value for keyword in node.keywords if keyword.arg == "name")]
    return any(
        isinstance(value, ast.Constant) and isinstance(value.value, str) and value.value.split(".")[0] == "re"
        for value in values
    )


def _regex_import_lines(tree: ast.AST) -> list[int]:
    """Static re imports, re.<member> attrs, and __import__/import_module("re").

    Other reflection shapes, such as getattr(__builtins__, "__import__"), stay outside this AST guard.
    """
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
        elif isinstance(node, ast.Call) and _dynamic_regex_import(node):
            found.append(node.lineno)
    return sorted(found)


@pytest.mark.parametrize("relative", _SCANNER_MODULES)
def test_ssrf_scanner_modules_have_no_regex_imports_or_uses(relative: str) -> None:
    """The generator and finite scanner carry no regex module import or use."""
    assert _regex_import_lines(canonical_tree(REPO_ROOT / relative)) == [], relative


@pytest.mark.parametrize(
    ("source", "expected"),
    (
        ("import re\n", [1]),
        ("import re as _r\n", [1]),
        ("from re import compile\n", [1]),
        ('x = re.compile("a")\n', [1]),
        ('__import__("re")\n', [1]),
        ('importlib.import_module("re")\n', [1]),
        ("x = 1\nfrom re import compile\n", [2]),
        ("import regex\n", []),
        ("from x import re\n", []),
        ("obj.re\n", []),
        ('importlib.import_module("regex")\n', []),
        ('__import__("os")\n', []),
        ("__import__(1)\n", []),
        ("__import__(x)\n", []),
        ('getattr(x, "f")("re")\n', []),
        ('importlib.import_module(name="re")\n', [1]),
        ('x.other("re")\n', []),
        ("from . import x\n", []),
    ),
)
def test_regex_import_shapes_are_exact(source: str, expected: list[int]) -> None:
    """Static, attribute and direct dynamic regex import shapes report exact lines."""
    assert _regex_import_lines(ast.parse(source)) == expected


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
        ("`foo` (`a.py:x`)\n", []),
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


def test_adjacent_tokens_window_boundaries_and_blockers_are_exact() -> None:
    """The 16-char window edge and =, /, . boundary blockers are exact."""
    before16 = "sym" + " " * 16
    assert before_path_token(before16) == AdjacentToken(before16, "sym", False)
    assert before_path_token("sym" + " " * 17) is None
    after16 = " " * 16 + "sym"
    assert after_path_token(after16) == AdjacentToken(after16, "sym", False)
    assert after_path_token(" " * 17 + "sym") is None
    for source in ("sym= ", "sym/ ", "sym. "):
        assert before_path_token(source) is None
    for source in ("sym=", "sym/", "sym."):
        assert after_path_token(source) is None


def test_index_symbols_extracts_exact_table_cells() -> None:
    """Index symbol scanner extracts the first backticked cell of each row."""
    text = "| `ghost_symbol` | `ghost.py` |\n| `other` | x |\n"
    assert index_symbols(text) == {"ghost_symbol", "other"}
    assert index_symbols("| `a\nb` | x |") == {"a\nb"}
    assert index_symbols("| `a | `b` |") == {"b"}


def test_content_pin_reports_second_pinned_line_in_a_span(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin drift on a later cited line reports that exact line, not the first."""
    relative = "tests/transport/test_dns_cache.py"
    lines = read_file_text(REPO_ROOT / relative).splitlines()
    bad_pin = "NOT PRESENT"
    monkeypatch.setattr(
        "scripts.gen_ssrf_symbol_index._CONTENT_PINS",
        {(relative, 31): "def test_resolve_pin_host", (relative, 40): bad_pin},
    )
    document = f"Proof (`{relative}:31-41`)\n"
    expected = f"{relative}:40 content {lines[39]!r} does not contain pinned {bad_pin!r}"
    assert defects(document) == [expected]


class _CountingText(str):
    """A str that counts __getitem__ calls for deterministic work measurement."""

    reads: int

    def __new__(cls, value: str) -> _CountingText:
        instance = super().__new__(cls, value)
        instance.reads = 0
        return instance

    def __getitem__(
        self, key: SupportsIndex | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None]
    ) -> str:
        self.reads += 1
        return super().__getitem__(key)


def test_scan_mentions_work_is_linear_on_long_non_matching_runs() -> None:
    """Doubling a long path-char run nearly doubles character reads with zero matches."""
    small = _CountingText("a" * 1000)
    large = _CountingText("a" * 2000)
    assert scan_mentions(small) == []
    assert scan_mentions(large) == []
    ratio = large.reads / small.reads
    assert 1.8 <= ratio <= 2.2, (small.reads, large.reads, ratio)
