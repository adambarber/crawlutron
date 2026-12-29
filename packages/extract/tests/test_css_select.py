"""CSS tokenizer/validator: every input validates or raises, never hangs.

Refused inputs name the offending token; the cursor advances each iteration.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import get_args, get_type_hints

import pytest

import crawlutron_extract
from crawlutron_extract.css_match import find_all, matches_chain
from crawlutron_extract.css_select import (
    SelectorError,
    parse_selector_list,
    validate_css,
)
from crawlutron_extract.html_dom import DOMNode
from tests._walk_primitives import discovered_files

_CHAIN_SHAPE = "list[tuple[list[tuple[str, ...]], str | None]]"

REFUSED = ["", "   ", "//a[", "'unmatched", '"unmatched']
ACCEPTED = ["[a^='v']", "[a$='v']", "[a*='v']", "[a='v']", '[a="v"]', "[a=v]", "[a]"]


@pytest.mark.parametrize("selector", REFUSED)
def test_refused_selector_never_hangs(selector: str) -> None:
    """Every refused input raises SelectorError; the cursor always advances."""
    with pytest.raises(SelectorError):
        validate_css(selector)


def test_unmatched_quote_names_itself() -> None:
    """An unmatched quote names itself as the offending token."""
    with pytest.raises(SelectorError) as exc:
        validate_css("'unmatched")
    assert "'" in str(exc.value)


def test_attribute_operators_accepted() -> None:
    """Equality, prefix, suffix and contains operators all validate."""
    for selector in ACCEPTED:
        validate_css(selector)


def test_compound_selector_splits_type_and_class() -> None:
    """``span.price`` tokenizes as type + class, not one fused ident."""
    for selector, type_name, class_name in [
        ("span.price", "span", "price"),
        ("article.product", "article", "product"),
    ]:
        chains = parse_selector_list(selector)
        parts = chains[0][0][0]
        assert ("TYPE", type_name) in parts
        assert ("CLASS", class_name) in parts


def _chain(selector: str):
    return parse_selector_list(selector)[0]


def _nested_dom() -> DOMNode:
    div = DOMNode("div", {}, None)
    article = DOMNode("article", {}, div)
    div.add_child(article)
    section = DOMNode("section", {}, article)
    article.add_child(section)
    p = DOMNode("p", {}, section)
    section.add_child(p)
    return div


def _five_ps() -> DOMNode:
    parent = DOMNode("div", {}, None)
    for _ in range(5):
        child = DOMNode("p", {}, parent)
        parent.add_child(child)
    return parent


def _nth_matched_indices(parent: DOMNode, an_b: str) -> list[int]:
    chain = _chain(f"p:nth-child({an_b})")
    return [index for index, child in enumerate(parent.children, start=1) if matches_chain(child, chain)]


@pytest.mark.parametrize(
    "selector,expected",
    [
        ("article p", {"p"}),
        ("article section p", {"p"}),
        ("div  p", {"p"}),
        ("div p ", {"p"}),
        ("article > p", set()),
        ("p article", set()),
    ],
)
def test_descendant_combinator(selector: str, expected: set[str]) -> None:
    """Whitespace is a descendant combinator; child and inverted forms do not match."""
    matched = {node.tag for node in find_all(_nested_dom(), _chain(selector))}
    assert matched == expected


def test_descendant_validates() -> None:
    """Whitespace-separated chains validate instead of raising 'Trailing tokens'."""
    validate_css("div p")
    validate_css("article section p")
    validate_css("div  p ")


@pytest.mark.parametrize(
    "an_b,expected",
    [
        ("odd", [1, 3, 5]),
        ("even", [2, 4]),
        ("2n+1", [1, 3, 5]),
        ("2n", [2, 4]),
        ("3", [3]),
        ("1", [1]),
        ("-n+3", [1, 2, 3]),
        ("n", [1, 2, 3, 4, 5]),
    ],
)
def test_nth_child_an_plus_b(an_b: str, expected: list[int]) -> None:
    """An+B forms map to the right 1-based child indices."""
    assert _nth_matched_indices(_five_ps(), an_b) == expected


def test_nth_child_plain_integer_preserved() -> None:
    """The existing plain-integer :nth-child(2) still matches the second child."""
    assert _nth_matched_indices(_five_ps(), "2") == [2]


@pytest.mark.parametrize("an_b", ["2n+", "n+", "abc", "", "+", "-"])
def test_nth_child_malformed_raises(an_b: str) -> None:
    """Malformed An+B raises SelectorError, never a raw ValueError or IndexError."""
    with pytest.raises(SelectorError):
        parse_selector_list(f"p:nth-child({an_b})")


@pytest.mark.parametrize(
    "selector",
    ["p:nth-child(odd)", "p:nth-child(2n+1)", "p:nth-child(-n+3)", "p:nth-child(3)"],
)
def test_nth_child_validates(selector: str) -> None:
    """Well-formed An+B arguments validate through the public entry point."""
    validate_css(selector)


@pytest.mark.parametrize("selector", ["p:nth-child(2n+)", "p:nth-child(abc)", "p:nth-child()"])
def test_nth_child_refused(selector: str) -> None:
    """Malformed :nth-child() arguments are refused as SelectorError."""
    with pytest.raises(SelectorError):
        validate_css(selector)


def test_an_plus_b_parsing_does_not_call_bounded_regex(monkeypatch: pytest.MonkeyPatch) -> None:
    """#2408: An+B parsing is a linear scan; bounded regex must not be used.

    Mutant: reintroduce compile_bounded/match_bounded scan -> this test fails.
    """
    import crawlutron_extract.css_select as mod
    import safe_url.safe_regex as sr

    def boom(*args: object, **kwargs: object) -> object:
        raise AssertionError("bounded regex scan used in nth-child parsing")

    monkeypatch.setattr(sr, "match_bounded", boom)
    monkeypatch.setattr(sr, "compile_bounded", boom)
    if hasattr(mod, "match_bounded"):
        monkeypatch.setattr(mod, "match_bounded", boom)
    if hasattr(mod, "compile_bounded"):
        monkeypatch.setattr(mod, "compile_bounded", boom)

    # integer path
    assert _nth_matched_indices(_five_ps(), "3") == [3]
    # an+b path
    assert _nth_matched_indices(_five_ps(), "2n+1") == [1, 3, 5]
    # negative / whitespace-tolerant forms
    assert _nth_matched_indices(_five_ps(), "-n+3") == [1, 2, 3]
    assert _nth_matched_indices(_five_ps(), " n + 2 ") == [2, 3, 4, 5]


@pytest.mark.parametrize(
    "an_b,expected",
    [
        ("+n", [1, 2, 3, 4, 5]),
        ("+2n+1", [1, 3, 5]),
        ("-n", []),
        ("0n+0", []),
        ("0n+2", [2]),
        (" 2n + 1 ", [1, 3, 5]),
        ("n+0", [1, 2, 3, 4, 5]),
        ("-0n+1", [1]),
    ],
)
def test_nth_child_an_plus_b_parity_forms(an_b: str, expected: list[int]) -> None:
    """#2408 parity: linear scanner preserves accepted An+B forms."""
    assert _nth_matched_indices(_five_ps(), an_b) == expected


@pytest.mark.parametrize("an_b", ["2N+1", "N", "2n+1.0", "1e2", "++1", "--n", "n+-1", "2 n + 1"])
def test_nth_child_rejects_invalid_forms(an_b: str) -> None:
    """#2408 parity: invalid forms remain refused (no regex)."""
    with pytest.raises(SelectorError):
        parse_selector_list(f"p:nth-child({an_b})")


class _CountingChildren(list[DOMNode]):
    """A children list that counts the element reads it serves.

    Child-position matching must index a parent's children once; counting reads
    turns that claim into an observable number instead of a wall-clock guess.
    """

    def __init__(self, items: list[DOMNode]) -> None:
        super().__init__(items)
        self.reads = 0

    def __iter__(self) -> Iterator[DOMNode]:
        for item in super().__iter__():
            self.reads += 1
            yield item


def _nested_b_dom() -> DOMNode:
    """.a > .b (outer) > .b (inner) > .c: only the OUTER .b satisfies the chain."""
    root = DOMNode("div", {"class": "a"}, None)
    outer_b = DOMNode("div", {"class": "b"}, root)
    root.add_child(outer_b)
    inner_b = DOMNode("div", {"class": "b"}, outer_b)
    outer_b.add_child(inner_b)
    inner_b.add_child(DOMNode("span", {"class": "c"}, inner_b))
    return root


def test_mixed_child_descendant_backtracks_past_the_nearest_ancestor() -> None:
    """``.a > .b .c`` over nested ``.b`` matches through the outer ``.b``: 1 result.

    Kills the greedy-nearest-ancestor mutant: it stops at the inner ``.b``, whose
    parent is not ``.a``, and reports zero."""
    matches = find_all(_nested_b_dom(), _chain(".a > .b .c"))
    assert len(matches) == 1
    assert matches[0].get_attribute("class") == "c"


def test_farthest_matching_ancestor_satisfies_the_chain() -> None:
    """Only the outermost ``.x`` reaches a ``.a`` parent: the walk must backtrack to it."""
    root = DOMNode("div", {"class": "a"}, None)
    outer_x = DOMNode("div", {"class": "x"}, root)
    root.add_child(outer_x)
    inner_x = DOMNode("div", {"class": "x"}, outer_x)
    outer_x.add_child(inner_x)
    b = DOMNode("div", {"class": "b"}, inner_x)
    inner_x.add_child(b)
    b.add_child(DOMNode("span", {"class": "c"}, b))
    matches = find_all(root, _chain(".a > .x .b .c"))
    assert len(matches) == 1
    assert matches[0].get_attribute("class") == "c"


def test_no_matching_ancestor_yields_nothing() -> None:
    """No ancestor satisfies the chain: an empty result, not a backtrack into failure."""
    root = DOMNode("div", {"class": "a"}, None)
    only_b = DOMNode("div", {"class": "b"}, root)
    root.add_child(only_b)
    assert find_all(root, _chain(".a > .b .c")) == []


@pytest.mark.parametrize(
    "selector,matched_classes",
    [
        ("div > .b", {"b"}),
        (".a .c", {"c"}),
        (".b + .b", set()),
        (".a > .b .c + .c", set()),
    ],
)
def test_combinator_semantics_survive_backtracking(selector: str, matched_classes: set[str]) -> None:
    """``>``, descendant and ``+`` still agree with the chain they were given."""
    matched = {node.get_attribute("class") or "" for node in find_all(_nested_b_dom(), _chain(selector))}
    assert matched == matched_classes


def test_sibling_chain_uses_the_immediately_previous_sibling() -> None:
    """``.x + .y`` matches a ``.y`` directly after a ``.x``, never a farther ``.x``."""
    root = DOMNode("div", {}, None)
    for classes in ("x", "y", "z", "x", "q", "y"):
        root.add_child(DOMNode("span", {"class": classes}, root))
    adjacent = find_all(root, _chain(".x + .y"))
    assert [child.get_attribute("class") for child in adjacent] == ["y"]
    assert adjacent[0] is root.children[1]


def _flat_siblings(count: int) -> tuple[DOMNode, _CountingChildren]:
    """A root holding ``count`` ``li`` children, with their reads counted."""
    root = DOMNode("ul", {}, None)
    for _ in range(count):
        root.add_child(DOMNode("li", {"class": "item"}, root))
    tracked = _CountingChildren(root.children)
    root.children = tracked
    return root, tracked


@pytest.mark.parametrize("count", [1, 2, 3, 8000])
def test_nth_child_indexes_siblings_once_per_parent(count: int) -> None:
    """A sibling index is built once per parent, so reads stay linear in child count.

    Kills the per-node preceding-sibling rescan: that shape reads ~count**2/2 slots."""
    root, tracked = _flat_siblings(count)
    matches = find_all(root, _chain("li:nth-child(2)"))
    assert len(matches) == (1 if count >= 2 else 0)
    assert tracked.reads <= 4 * count


def test_child_position_pseudos_keep_their_meaning() -> None:
    """``:first-child``/``:last-child`` agree with real sibling position, tags skipped."""
    root = DOMNode("ul", {}, None)
    for tag in ("li", "li", "li"):
        root.add_child(DOMNode(tag, {"class": "item"}, root))
    text_only = DOMNode("", {}, root)
    root.add_child(text_only)
    assert len(find_all(root, _chain("li:first-child"))) == 1
    assert len(find_all(root, _chain("li:last-child"))) == 1
    assert len(find_all(root, _chain("li:nth-child(3)"))) == 1
    assert len(find_all(root, _chain("li:nth-child(4)"))) == 0


def test_chain_deeper_than_the_recursion_limit_still_matches() -> None:
    """A 2000-link chain matches without RecursionError: matching is iterative, not recursive."""
    depth = 2000
    root = DOMNode("div", {"class": "a"}, None)
    current = root
    for _ in range(depth):
        child = DOMNode("div", {"class": "x"}, current)
        current.add_child(child)
        current = child
    current.add_child(DOMNode("span", {"class": "c"}, current))
    chain = _chain(" > ".join([".a"] + [".x"] * depth) + " .c")
    assert len(find_all(root, chain)) == 1


def test_unsatisfiable_chain_over_a_deep_dom_terminates() -> None:
    """A deep DOM whose chain cannot match returns empty with no stack overflow."""
    root = DOMNode("div", {}, None)
    current = root
    for _ in range(1500):
        child = DOMNode("div", {"class": "x"}, current)
        current.add_child(child)
        current = child
    assert find_all(root, _chain(".absent .absent .absent")) == []


def test_selector_chain_is_one_public_alias_of_the_parser_return() -> None:
    """The parser's chain type is exported once, so callers cannot drift from it."""
    from crawlutron_extract import schema

    assert "SelectorChain" in crawlutron_extract.__all__
    parser_return = get_type_hints(parse_selector_list)["return"]
    # Identity, not equality: a re-spelled literal is structurally equal but a different alias.
    assert get_args(parser_return)[0] is crawlutron_extract.SelectorChain
    assert schema._Chain is crawlutron_extract.SelectorChain, "schema re-declared the chain type"
    package = Path(crawlutron_extract.__file__).resolve().parent
    sources = discovered_files(package, "*.py", include_content=True)
    declaring = sorted(path.name for path, text in sources.items() if _CHAIN_SHAPE in text)
    assert declaring == ["css_select.py"], f"the chain shape is re-declared in {declaring}"
