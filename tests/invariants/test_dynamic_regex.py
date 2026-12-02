"""No production module may construct or match a regex except through safe_regex:
the hazard is untrusted INPUT against any pattern -- literal or built at runtime.
``re.<method>`` calls are the door; companions close the alias and pre-bound-``compile`` bypasses.
"""

from __future__ import annotations

import ast
import pathlib

from tests.chokepoint_walks import app_trees, call_nodes, nodes_of, offender, offender_at
from tests.invariants._shared import assert_trees_clean

# Any re.* call builds or matches a regex; the input may be hostile, so every
# re.* call site must route through crawlutron.safety.safe_regex.
_RE_METHODS = frozenset({"compile", "search", "match", "fullmatch", "sub", "findall", "split"})


def _re_any_offenders(methods: frozenset[str]):
    """Build the detector for ``re.<method>(...)``: any pattern, literal or not,
    is a regex construction/match site that must go through safe_regex.
    """

    def detector(tree: ast.AST, path: pathlib.Path) -> list[str]:
        return [
            offender_at(path, node, f"re.{node.func.attr}(<any pattern>)")
            for node in call_nodes(tree)
            if isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "re"
            and node.func.attr in methods
        ]

    return detector


_re_any_calls = _re_any_offenders(_RE_METHODS)


def test_no_re_calls_outside_safe_regex():
    """Any re.* call in production code must go through crawlutron.safety.safe_regex."""
    assert_trees_clean(
        _re_any_calls,
        "Use crawlutron.safety.safe_regex.compile_bounded/compile_untrusted/match_bounded",
        trees=app_trees(),
    )


def test_no_direct_regex_engine_import():
    """Only safe_regex.py may import the third-party `regex` engine."""
    from tests.chokepoint_walks import SANCTIONED

    offenders: list[str] = []
    for path, tree in app_trees(exclude=SANCTIONED):  # only safe_regex legitimately imports `regex`
        for node in nodes_of(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "regex":
                        offenders.append(offender(path, node.lineno))
            elif isinstance(node, ast.ImportFrom):
                if node.module == "regex":
                    offenders.append(offender(path, node.lineno))
    assert not offenders, "Only crawlutron.safety.safe_regex may import the regex engine: " + ", ".join(
        offenders
    )


def test_no_bare_re_compile_on_nonliteral():
    """Non-literal re.compile must go through crawlutron.safety.safe_regex.compile_untrusted."""
    assert_trees_clean(
        _re_any_offenders(frozenset({"compile"})),
        "Use crawlutron.safety.safe_regex.compile_bounded/compile_untrusted for re.compile call sites",
        trees=app_trees(),
    )
