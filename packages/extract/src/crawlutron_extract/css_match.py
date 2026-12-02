"""CSS selector matching against a parsed DOM.

Right-to-left chain matching with backtracking, plus descendant searches for
one chain or a comma-separated list; chains come from ``css_select``.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import cast

from crawlutron_extract.css_select import SelectorChain
from crawlutron_extract.html_dom import DOMNode


class _MatchContext:
    """Per-search child ranks: a child-position pseudo reads one index per parent.

    Every rank depends only on the parent's child list, so one pass per parent
    replaces the per-node sibling rescan that made those pseudos quadratic.
    """

    def __init__(self) -> None:
        self._ranks: dict[int, dict[int, int]] = {}
        self._last_tagged: dict[int, int | None] = {}

    def preceding_elements(self, node: DOMNode) -> int:
        """How many tag-bearing siblings precede ``node``; -1 when it has no parent."""
        parent = node.parent
        if parent is None:
            return -1
        return self._index(parent).get(id(node), 0)

    def is_last_element(self, node: DOMNode) -> bool:
        """Whether ``node`` is the last tag-bearing child of its parent."""
        parent = node.parent
        if parent is None:
            return False
        self._index(parent)
        return self._last_tagged.get(id(parent)) == id(node)

    def _index(self, parent: DOMNode) -> dict[int, int]:
        """Each child of ``parent`` against its preceding-element count, built once."""
        ranks = self._ranks.get(id(parent))
        if ranks is None:
            ranks = {}
            preceding = 0
            last_tagged: int | None = None
            for child in parent.children:
                ranks[id(child)] = preceding
                if child.tag:
                    preceding += 1
                    last_tagged = id(child)
            self._ranks[id(parent)] = ranks
            self._last_tagged[id(parent)] = last_tagged
        return ranks


def _matches_simple(node: DOMNode, parts: list[tuple[str, ...]], ctx: _MatchContext) -> bool:
    for part in parts:
        kind = part[0]
        if kind == "TYPE":
            if not _matches_type(node, part):
                return False
        elif kind == "UNIVERSAL":
            pass
        elif kind == "CLASS":
            if not _matches_class(node, part):
                return False
        elif kind == "ID":
            if not _matches_id(node, part):
                return False
        elif kind == "ATTR_EXISTS":
            if not _matches_attr_exists(node, part):
                return False
        elif kind == "ATTR":
            if not _matches_attr(node, part):
                return False
        elif kind == "PSEUDO_FIRST_CHILD":
            if ctx.preceding_elements(node) != 0:
                return False
        elif kind == "PSEUDO_LAST_CHILD":
            if not ctx.is_last_element(node):
                return False
        elif kind == "PSEUDO_NTH_CHILD":
            if not _matches_pseudo_nth_child(node, part, ctx):
                return False
        elif kind == "PSEUDO_NOT":
            if _matches_simple(node, cast(list[tuple[str, ...]], part[1]), ctx):
                return False
    return True


def _matches_type(node: DOMNode, part: tuple[str, ...]) -> bool:
    return node.tag == part[1]


def _matches_class(node: DOMNode, part: tuple[str, ...]) -> bool:
    classes = node.get_attribute("class") or ""
    return part[1] in classes.split()


def _matches_id(node: DOMNode, part: tuple[str, ...]) -> bool:
    return node.get_attribute("id") == part[1]


def _matches_attr_exists(node: DOMNode, part: tuple[str, ...]) -> bool:
    return node.get_attribute(part[1]) is not None


def _matches_attr(node: DOMNode, part: tuple[str, ...]) -> bool:
    attr_name, op, value = part[1], part[2], part[3]
    attr_val = node.get_attribute(attr_name)
    if attr_val is None:
        return False
    if op == "=":
        return attr_val == value
    if op == "^=":
        return attr_val.startswith(value)
    if op == "$=":
        return attr_val.endswith(value)
    if op == "*=":
        return value in attr_val
    return False


def _matches_pseudo_nth_child(node: DOMNode, part: tuple[str, ...], ctx: _MatchContext) -> bool:
    a, b = cast(int, part[1]), cast(int, part[2])
    preceding = ctx.preceding_elements(node)
    if preceding < 0:
        return False
    index = preceding + 1
    if a == 0:
        return index == b
    diff = index - b
    return diff % a == 0 and (diff // a) >= 0


def _ancestors(node: DOMNode) -> Iterator[DOMNode]:
    """Every ancestor of ``node``, nearest first."""
    parent = node.parent
    while parent is not None:
        yield parent
        parent = parent.parent


def _match_candidates(node: DOMNode, combinator: str | None) -> Iterable[DOMNode]:
    """The nodes the chain's next-left simple selector may match, nearest first."""
    if combinator == "descendant":
        return _ancestors(node)
    if combinator == "child":
        return (node.parent,) if node.parent is not None else ()
    siblings: list[DOMNode] = node.parent.children if node.parent is not None else []
    index = next((i for i, child in enumerate(siblings) if child is node), -1)
    return (siblings[index - 1],) if combinator == "adjacent" and index > 0 else ()


def _chain_matches(node: DOMNode, chain: SelectorChain, ctx: _MatchContext) -> bool:
    """Right-to-left match that backtracks through EVERY candidate ancestor.

    A pending stack replaces recursion, so depth cannot overflow the interpreter
    stack: an unsatisfiable chain is a False, never a RecursionError.
    """
    top = len(chain) - 1
    if not _matches_simple(node, chain[top][0], ctx):
        return False
    pending: list[tuple[int, DOMNode]] = [(top, node)]
    seen: set[tuple[int, int]] = {(top, id(node))}
    while pending:
        index, current = pending.pop()
        if index == 0:
            return True
        combinator = chain[index - 1][1]
        for candidate in _match_candidates(current, combinator):
            state = (index - 1, id(candidate))
            if state in seen:
                continue
            seen.add(state)
            if _matches_simple(candidate, chain[index - 1][0], ctx):
                pending.append((index - 1, candidate))
    return False


def matches_chain(node: DOMNode, chain: SelectorChain) -> bool:
    """Check whether node matches a selector chain (right-to-left, backtracking)."""
    return _chain_matches(node, chain, _MatchContext())


def _walk(root: DOMNode) -> Iterator[DOMNode]:
    """Descendant-or-self pre-order walk."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def _matching_descendants(root: DOMNode, chains: Iterable[SelectorChain]) -> list[DOMNode]:
    """Every descendant-or-self node matching any chain, in document order."""
    ctx = _MatchContext()
    return [node for node in _walk(root) if any(_chain_matches(node, c, ctx) for c in chains)]


def find_all(root: DOMNode, selector_chain: SelectorChain) -> list[DOMNode]:
    """Find all descendant-or-self nodes matching the selector chain."""
    return _matching_descendants(root, (selector_chain,))


def matches_any(node: DOMNode, selector_list: list[SelectorChain]) -> bool:
    """Check if node matches any selector in a comma-separated list."""
    ctx = _MatchContext()
    return any(_chain_matches(node, chain, ctx) for chain in selector_list)


def find_all_any(root: DOMNode, selector_list: list[SelectorChain]) -> list[DOMNode]:
    """Find all descendant-or-self nodes matching any selector in the list."""
    return _matching_descendants(root, selector_list)
