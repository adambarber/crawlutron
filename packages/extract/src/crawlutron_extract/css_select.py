"""CSS selector parser and evaluator for schema-driven extraction.

Supports type, class, id, attribute, combinator and pseudo selectors.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import cast

from crawlutron_extract._select_common import (
    SelectorError,
    _consume,
    _emit_char,
    _peek,
    _scan_ident,
    _skip_ws,
)
from crawlutron_extract.html_dom import DOMNode

# Tokenizer


def _scan_string(selector: str, i: int, n: int) -> int:
    """Scan a quoted string literal; raise on an unterminated (unmatched) quote."""
    quote = selector[i]
    j = i + 1
    while j < n and selector[j] != quote:
        j += 1
    if j >= n:
        raise SelectorError("Unterminated string literal", selector, quote)
    return j + 1


def _tokenize(selector: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(selector)
    while i < n:
        start = i
        c = selector[i]
        if c.isspace():
            _emit_char(tokens, "WS", " ")
            i += 1
        elif c == ".":
            _emit_char(tokens, "DOT", ".")
            i += 1
        elif c == "#":
            _emit_char(tokens, "HASH", "#")
            i += 1
        elif c == "[":
            _emit_char(tokens, "LBRACKET", "[")
            i += 1
        elif c == "]":
            _emit_char(tokens, "RBRACKET", "]")
            i += 1
        elif c == "(":
            _emit_char(tokens, "LPAREN", "(")
            i += 1
        elif c == ")":
            _emit_char(tokens, "RPAREN", ")")
            i += 1
        elif c == ",":
            _emit_char(tokens, "COMMA", ",")
            i += 1
        elif c == ">":
            _emit_char(tokens, "GREATER", ">")
            i += 1
        elif c == "+":
            _emit_char(tokens, "PLUS", "+")
            i += 1
        elif c in "^$*":
            if i + 1 < n and selector[i + 1] == "=":
                tokens.append(("ATTR_OP", c + "="))
                i += 2
            elif c == "*":
                tokens.append(("STAR", "*"))
                i += 1
            else:
                raise SelectorError("Untokenizable selector syntax", selector, selector[i])
        elif c == "=":
            if i + 1 < n and selector[i + 1] in "^$*":
                tokens.append(("ATTR_OP", selector[i : i + 2]))
                i += 2
            else:
                _emit_char(tokens, "ATTR_OP", "=")
                i += 1
        elif c in "'\"":
            j = _scan_string(selector, i, n)
            tokens.append(("STRING", selector[i:j]))
            i = j
        elif c == "/":
            tokens.append(("SLASH", "/"))
            i += 1
        elif c == ":":
            j = i + 1
            while j < n and (selector[j].isalnum() or selector[j] in "-_"):
                j += 1
            if j < n and selector[j] == "(":
                depth = 1
                j += 1
                while j < n and depth > 0:
                    if selector[j] == "(":
                        depth += 1
                    elif selector[j] == ")":
                        depth -= 1
                    j += 1
            tokens.append(("PSEUDO", selector[i:j]))
            i = j
        else:
            j = _scan_ident(selector, i, n, extra="-_")
            if j == i:
                raise SelectorError("Untokenizable selector syntax", selector, selector[i])
            tokens.append(("IDENT", selector[i:j]))
            i = j
        # Structural guard: every iteration must consume at least one character,
        # or the tokenizer spins forever on the character at the cursor.
        if i == start:
            raise SelectorError("Tokenizer stalled on token", selector, selector[start])
    return tokens


# Parser


def _parse_simple_selector(tokens: list[tuple[str, str]], pos: int) -> tuple[list[tuple], int]:
    """Parse a simple selector (type + optional class/id/attr/pseudo parts)."""
    parts: list[tuple] = []

    tok = _peek(tokens, pos)
    if tok and tok[0] == "IDENT":
        name_tok, pos = _consume(tokens, pos, "IDENT")
        parts.append(("TYPE", name_tok[1]))
    elif tok and tok[0] == "STAR":
        _consume(tokens, pos, "STAR")
        pos += 1
        parts.append(("UNIVERSAL",))

    while True:
        tok = _peek(tokens, pos)
        if tok is None:
            break
        if tok[0] == "DOT":
            _consume(tokens, pos, "DOT")
            pos += 1
            name_tok, pos = _consume(tokens, pos, "IDENT")
            parts.append(("CLASS", name_tok[1]))
        elif tok[0] == "HASH":
            _consume(tokens, pos, "HASH")
            pos += 1
            name_tok, pos = _consume(tokens, pos, "IDENT")
            parts.append(("ID", name_tok[1]))
        elif tok[0] == "LBRACKET":
            _consume(tokens, pos, "LBRACKET")
            pos += 1
            attr_name_tok, pos = _consume(tokens, pos, "IDENT")
            attr_name = attr_name_tok[1]
            op_tok = _peek(tokens, pos)
            if op_tok and op_tok[0] == "ATTR_OP":
                _consume(tokens, pos, "ATTR_OP")
                pos += 1
                op = op_tok[1]
                value_tok, pos = _consume(tokens, pos)
                value = value_tok[1].strip('"').strip("'")
                _consume(tokens, pos, "RBRACKET")
                pos += 1
                parts.append(("ATTR", attr_name, op, value))
            else:
                _consume(tokens, pos, "RBRACKET")
                pos += 1
                parts.append(("ATTR_EXISTS", attr_name))
        elif tok[0] == "PSEUDO":
            pseudo_tok, pos = _consume(tokens, pos, "PSEUDO")
            pseudo = pseudo_tok[1]
            if pseudo == ":first-child":
                parts.append(("PSEUDO_FIRST_CHILD",))
            elif pseudo == ":last-child":
                parts.append(("PSEUDO_LAST_CHILD",))
            elif pseudo.startswith(":nth-child("):
                inner = pseudo[len(":nth-child(") : -1]
                a, b = _parse_an_plus_b(inner)
                parts.append(("PSEUDO_NTH_CHILD", a, b))
            elif pseudo.startswith(":not("):
                inner = pseudo[len(":not(") : -1]
                inner_tokens = _tokenize(inner)
                inner_parts, inner_pos = _parse_simple_selector(inner_tokens, 0)
                if inner_pos < len(inner_tokens):
                    raise SelectorError(f"Invalid :not() selector: {inner}")
                parts.append(("PSEUDO_NOT", inner_parts))
            else:
                raise SelectorError(f"Unknown pseudo-class: {pseudo}")
        else:
            break

    return parts, pos


_AN_PLUS_B_RE = re.compile(r"^\s*([+-]?\d*)n(?:\s*([+-])\s*(\d+))?\s*$")
_INTEGER_RE = re.compile(r"^\s*([+-]?\d+)\s*$")


def _parse_an_plus_b(inner: str) -> tuple[int, int]:
    """Parse an :nth-child() An+B argument into (a, b); reject malformed input."""
    text = inner.strip()
    if text == "odd":
        return (2, 1)
    if text == "even":
        return (2, 2)
    integer = _INTEGER_RE.fullmatch(text)
    if integer:
        return (0, int(integer.group(1)))
    match = _AN_PLUS_B_RE.fullmatch(text)
    if match:
        a_text = match.group(1)
        if a_text in ("", "+"):
            a = 1
        elif a_text == "-":
            a = -1
        else:
            a = int(a_text)
        b_sign, b_digits = match.group(2), match.group(3)
        b = int(b_sign + b_digits) if b_sign is not None else 0
        return (a, b)
    raise SelectorError(f":nth-child() argument {inner!r} is not a valid An+B form")


def _parse_selector(
    tokens: list[tuple[str, str]], pos: int
) -> tuple[list[tuple[list[tuple[str, ...]], str | None]], int]:
    """Parse a single selector chain (simple selectors separated by combinators)."""
    chain: list[tuple[list[tuple[str, ...]], str | None]] = []
    while True:
        pos = _skip_ws(tokens, pos)
        simple, pos = _parse_simple_selector(tokens, pos)
        if not simple:
            break
        pos = _skip_ws(tokens, pos)
        combinator: str | None = None
        tok = _peek(tokens, pos)
        if tok and tok[0] == "GREATER":
            _consume(tokens, pos, "GREATER")
            pos += 1
            combinator = "child"
        elif tok and tok[0] == "PLUS":
            _consume(tokens, pos, "PLUS")
            pos += 1
            combinator = "adjacent"
        elif tok is not None and tok[0] != "COMMA":
            combinator = "descendant"
        chain.append((simple, combinator))
        if combinator is None:
            break
    return chain, pos


def parse_selector_list(selector: str) -> list[list[tuple[list[tuple[str, ...]], str | None]]]:
    """Parse a comma-separated selector list into selector chains.

    Each chain is a list of (simple_selector, combinator) pairs.
    The last pair in each chain has combinator None.
    """
    tokens = _tokenize(selector)
    pos = 0
    selectors: list[list[tuple[list[tuple[str, ...]], str | None]]] = []
    while pos < len(tokens):
        chain, pos = _parse_selector(tokens, pos)
        selectors.append(chain)
        tok = _peek(tokens, pos)
        if tok and tok[0] == "COMMA":
            _consume(tokens, pos, "COMMA")
            pos += 1
        else:
            break
    # Reject dangling combinators and any trailing junk.
    for chain in selectors:
        if chain and chain[-1][1] is not None:
            raise SelectorError("Dangling combinator", selector)
    if pos < len(tokens):
        raise SelectorError("Trailing tokens", selector, tokens[pos][1])
    return selectors


def validate_css(selector: str) -> None:
    """Validate a CSS selector; raise SelectorError if outside the supported subset."""
    parse_selector_list(selector)


# Matcher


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


def _chain_matches(
    node: DOMNode,
    chain: list[tuple[list[tuple[str, ...]], str | None]],
    ctx: _MatchContext,
) -> bool:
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


def matches_chain(node: DOMNode, chain: list[tuple[list[tuple[str, ...]], str | None]]) -> bool:
    """Check whether node matches a selector chain (right-to-left, backtracking)."""
    return _chain_matches(node, chain, _MatchContext())


def _walk(root: DOMNode) -> Iterator[DOMNode]:
    """Descendant-or-self pre-order walk."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def _matching_descendants(
    root: DOMNode, chains: Iterable[list[tuple[list[tuple[str, ...]], str | None]]]
) -> list[DOMNode]:
    """Every descendant-or-self node matching any chain, in document order."""
    ctx = _MatchContext()
    return [node for node in _walk(root) if any(_chain_matches(node, c, ctx) for c in chains)]


def find_all(root: DOMNode, selector_chain: list) -> list[DOMNode]:
    """Find all descendant-or-self nodes matching the selector chain."""
    return _matching_descendants(root, (selector_chain,))


def matches_any(node: DOMNode, selector_list: list) -> bool:
    """Check if node matches any selector in a comma-separated list."""
    ctx = _MatchContext()
    return any(_chain_matches(node, chain, ctx) for chain in selector_list)


def find_all_any(root: DOMNode, selector_list: list) -> list[DOMNode]:
    """Find all descendant-or-self nodes matching any selector in the list."""
    return _matching_descendants(root, selector_list)
