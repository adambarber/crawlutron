"""Exact finite-scanner, content-pin and planted-guard rows for the SSRF doc gates."""

from __future__ import annotations

import ast
from collections.abc import Callable
from typing import SupportsIndex, cast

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
from tests._guard_helper_ledger import _assert_predicate_ledger, _GuardPredicate, _plant_params
from tests._walk_primitives import canonical_tree, read_file_text
from tests.chokepoint_paths import REPO_ROOT

_SCANNER_MODULES = (
    "scripts/gen_ssrf_symbol_index.py",
    "scripts/doc_blocks.py",
)


_RE_NAME_DUMP = ast.dump(ast.parse("re", mode="eval").body)
_DYNAMIC_IMPORT_NAME_KEYWORDS: dict[str, frozenset[str]] = {
    ast.dump(ast.parse("__import__", mode="eval").body): frozenset({"name"}),
    ast.dump(ast.parse("importlib.import_module", mode="eval").body): frozenset({"name"}),
}


def _is_regex_module(name: str) -> bool:
    """Whether a dotted module name's root is the re module."""
    return name.split(".")[0] == "re"


def _is_regex_import(node: ast.AST) -> bool:
    """Whether an Import statement names the re module."""
    imported = cast(ast.Import, node)
    return any(_is_regex_module(alias.name) for alias in imported.names)


def _is_regex_import_from(node: ast.AST) -> bool:
    """Whether an ImportFrom statement names the re module."""
    imported = cast(ast.ImportFrom, node)
    module = imported.module
    return module is not None and _is_regex_module(module)


def _is_regex_attribute(node: ast.AST) -> bool:
    """Whether an attribute expression's receiver is exactly Name re."""
    attribute = cast(ast.Attribute, node)
    return ast.dump(attribute.value) == _RE_NAME_DUMP


def _targets_regex_module(value: ast.expr) -> bool:
    """Whether a dynamic import argument is a literal naming the re module."""
    return isinstance(value, ast.Constant) and isinstance(value.value, str) and _is_regex_module(value.value)


def _dynamic_regex_import(node: ast.AST) -> bool:
    """Whether a closed direct __import__/import_module call targets the re module."""
    call = cast(ast.Call, node)
    keywords = _DYNAMIC_IMPORT_NAME_KEYWORDS.get(ast.dump(call.func))
    if keywords is None:
        return False
    values = [*call.args, *(kw.value for kw in call.keywords if kw.arg in keywords)]
    return any(_targets_regex_module(value) for value in values)


_NODE_DETECTORS: dict[type[ast.AST], Callable[[ast.AST], bool]] = {
    ast.Import: _is_regex_import,
    ast.ImportFrom: _is_regex_import_from,
    ast.Attribute: _is_regex_attribute,
    ast.Call: _dynamic_regex_import,
}


def _regex_import_lines(tree: ast.AST) -> list[int]:
    """Static re imports, re.<member> attrs, and direct __import__/import_module("re").

    Other reflection shapes, such as getattr(__builtins__, "__import__"), stay outside this AST guard.
    """
    found: list[int] = []
    for node in ast.walk(tree):
        detector = _NODE_DETECTORS.get(type(node))
        if detector is not None and detector(node):
            found.append(cast(ast.stmt | ast.expr, node).lineno)
    return sorted(found)


@pytest.mark.parametrize("relative", _SCANNER_MODULES)
def test_ssrf_scanner_modules_have_no_regex_imports_or_uses(relative: str) -> None:
    """The generator and finite scanner carry no regex module import or use."""
    assert _regex_import_lines(canonical_tree(REPO_ROOT / relative)) == [], relative


_REGEX_IMPORT_PLANTS: tuple[tuple[str, str, list[int]], ...] = (
    ("import_re", "import re\n", [1]),
    ("import_re_alias", "import re as _r\n", [1]),
    ("from_re_import", "from re import compile\n", [1]),
    ("attribute_re_compile", 'x = re.compile("a")\n', [1]),
    ("dunder_import_re", '__import__("re")\n', [1]),
    ("importlib_import_module_re", 'importlib.import_module("re")\n', [1]),
    ("second_line_from_re", "x = 1\nfrom re import compile\n", [2]),
    ("import_regex_quiet", "import regex\n", []),
    ("from_x_import_re_quiet", "from x import re\n", []),
    ("obj_re_quiet", "obj.re\n", []),
    ("nested_attribute_re_quiet", "foo.bar.re\n", []),
    ("importlib_regex_quiet", 'importlib.import_module("regex")\n', []),
    ("dunder_import_os_quiet", '__import__("os")\n', []),
    ("dunder_import_int_quiet", "__import__(1)\n", []),
    ("dunder_import_name_quiet", "__import__(x)\n", []),
    ("getattr_call_quiet", 'getattr(x, "f")("re")\n', []),
    ("importlib_keyword_re", 'importlib.import_module(name="re")\n', [1]),
    ("dunder_import_keyword_re", '__import__(name="re")\n', [1]),
    ("importlib_module_keyword_quiet", 'importlib.import_module(module="re")\n', []),
    ("plain_call_re_quiet", 'plain("re")\n', []),
    ("other_call_re_quiet", 'x.other("re")\n', []),
    ("relative_import_quiet", "from . import x\n", []),
    ("importlib_keyword_regex_quiet", 'importlib.import_module(name="regex")\n', []),
)
_REGEX_IMPORT_ROW_NAMES = frozenset(row for row, _, _ in _REGEX_IMPORT_PLANTS)


@pytest.mark.parametrize(("source", "expected"), _plant_params(_REGEX_IMPORT_PLANTS))
def test_regex_import_shapes_are_exact(source: str, expected: list[int]) -> None:
    """Static, attribute and direct dynamic regex import shapes report exact lines."""
    assert _regex_import_lines(ast.parse(source)) == expected


_SCANNER_HELPER_FUNCTIONS = (
    "_is_regex_module",
    "_is_regex_import",
    "_is_regex_import_from",
    "_is_regex_attribute",
    "_targets_regex_module",
    "_dynamic_regex_import",
    "_regex_import_lines",
)

_SCANNER_HELPER_LEDGER = (
    _GuardPredicate(
        "_is_regex_module",
        "name.split('.')[0] == 're'",
        ("import_re", "import_regex_quiet"),
    ),
    _GuardPredicate(
        "_is_regex_import",
        "any((_is_regex_module(alias.name) for alias in imported.names))",
        ("import_re", "import_regex_quiet"),
    ),
    _GuardPredicate(
        "_is_regex_import_from",
        "module is not None and _is_regex_module(module)",
        ("from_re_import", "from_x_import_re_quiet", "relative_import_quiet"),
    ),
    _GuardPredicate(
        "_is_regex_import_from",
        "module is not None",
        ("from_re_import", "relative_import_quiet"),
    ),
    _GuardPredicate(
        "_is_regex_attribute",
        "ast.dump(attribute.value) == _RE_NAME_DUMP",
        ("attribute_re_compile", "obj_re_quiet"),
    ),
    _GuardPredicate(
        "_targets_regex_module",
        "isinstance(value, ast.Constant) and isinstance(value.value, str) and _is_regex_module(value.value)",
        (
            "dunder_import_re",
            "dunder_import_os_quiet",
            "dunder_import_int_quiet",
            "dunder_import_name_quiet",
        ),
    ),
    _GuardPredicate(
        "_targets_regex_module",
        "isinstance(value, ast.Constant)",
        ("dunder_import_re", "dunder_import_name_quiet"),
    ),
    _GuardPredicate(
        "_targets_regex_module",
        "isinstance(value.value, str)",
        ("dunder_import_re", "dunder_import_int_quiet"),
    ),
    _GuardPredicate(
        "_dynamic_regex_import",
        "keywords is None",
        ("importlib_import_module_re", "plain_call_re_quiet"),
    ),
    _GuardPredicate(
        "_dynamic_regex_import",
        "kw.arg in keywords",
        ("importlib_keyword_re", "importlib_module_keyword_quiet"),
    ),
    _GuardPredicate(
        "_dynamic_regex_import",
        "any((_targets_regex_module(value) for value in values))",
        ("dunder_import_re", "importlib_regex_quiet"),
    ),
    _GuardPredicate(
        "_regex_import_lines",
        "detector is not None and detector(node)",
        ("import_re", "import_regex_quiet", "plain_call_re_quiet"),
    ),
    _GuardPredicate(
        "_regex_import_lines",
        "detector is not None",
        ("import_re", "plain_call_re_quiet"),
    ),
)


def test_scanner_helper_predicates_map_to_named_killing_rows() -> None:
    """Every scanner-helper predicate site maps to named plant rows that kill it."""
    source = read_file_text(REPO_ROOT / "tests" / "test_ssrf_citation_scanner.py")
    _assert_predicate_ledger(
        source, _SCANNER_HELPER_FUNCTIONS, _SCANNER_HELPER_LEDGER, _REGEX_IMPORT_ROW_NAMES
    )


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
