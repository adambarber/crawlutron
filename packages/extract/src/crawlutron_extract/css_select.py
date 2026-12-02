"""CSS selector parser for schema-driven extraction.

Turns the supported selector subset (type, class, id, attribute, combinator and
pseudo selectors) into ``SelectorChain`` parts; matching lives in ``css_match``.
"""

from __future__ import annotations

from crawlutron_extract._select_common import (
    SelectorError,
    consume,
    emit_char,
    peek,
    scan_ident,
    skip_ws,
)
from safe_url.safe_regex import compile_bounded, match_bounded

#: One parsed selector chain: simple selectors paired with the following combinator.
#: A chain's last pair carries ``None``; a declaration may hold several chains.
SelectorChain = list[tuple[list[tuple[str, ...]], str | None]]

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


def _tokenize_attr_op_star(c: str, selector: str, i: int, n: int, tokens: list) -> int:
    """Handle ^ $ * attribute operators; return next index."""
    if i + 1 < n and selector[i + 1] == "=":
        tokens.append(("ATTR_OP", c + "="))
        return i + 2
    if c == "*":
        tokens.append(("STAR", "*"))
        return i + 1
    raise SelectorError("Untokenizable selector syntax", selector, selector[i])


def _tokenize_attr_op_eq(c: str, selector: str, i: int, n: int, tokens: list) -> int:
    """Handle = attribute operator; return next index."""
    if i + 1 < n and selector[i + 1] in "^$*":
        tokens.append(("ATTR_OP", selector[i : i + 2]))
        return i + 2
    emit_char(tokens, "ATTR_OP", c)
    return i + 1


def _tokenize_pseudo(selector: str, i: int, n: int, tokens: list) -> int:
    """Handle : pseudo-class selector; return next index."""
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
    return j


def _tokenize_char(selector: str, i: int, n: int, tokens: list) -> int:
    """Handle one selector character at index i; return the next index."""
    c = selector[i]
    if c.isspace():
        emit_char(tokens, "WS", " ")
        return i + 1
    if c == ".":
        emit_char(tokens, "DOT", ".")
        return i + 1
    if c == "#":
        emit_char(tokens, "HASH", "#")
        return i + 1
    if c == "[":
        emit_char(tokens, "LBRACKET", "[")
        return i + 1
    if c == "]":
        emit_char(tokens, "RBRACKET", "]")
        return i + 1
    if c == "(":
        emit_char(tokens, "LPAREN", "(")
        return i + 1
    if c == ")":
        emit_char(tokens, "RPAREN", ")")
        return i + 1
    if c == ",":
        emit_char(tokens, "COMMA", ",")
        return i + 1
    if c == ">":
        emit_char(tokens, "GREATER", ">")
        return i + 1
    if c == "+":
        emit_char(tokens, "PLUS", "+")
        return i + 1
    if c in "^$*":
        return _tokenize_attr_op_star(c, selector, i, n, tokens)
    if c == "=":
        return _tokenize_attr_op_eq(c, selector, i, n, tokens)
    if c in "'\"":
        j = _scan_string(selector, i, n)
        tokens.append(("STRING", selector[i:j]))
        return j
    if c == "/":
        tokens.append(("SLASH", "/"))
        return i + 1
    if c == ":":
        return _tokenize_pseudo(selector, i, n, tokens)
    j = scan_ident(selector, i, n, extra="-_")
    if j == i:
        raise SelectorError("Untokenizable selector syntax", selector, selector[i])
    tokens.append(("IDENT", selector[i:j]))
    return j


def _tokenize(selector: str) -> list[tuple[str, str]]:
    """Turn a selector string into a token list."""
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(selector)
    while i < n:
        start = i
        i = _tokenize_char(selector, i, n, tokens)
        if i == start:
            raise SelectorError("Tokenizer stalled on token", selector, selector[start])
    return tokens


# Parser


def _simple_selector_part(tokens, pos, parts):
    """Handle one simple-selector part at pos; return (pos, keep_going)."""
    tok = peek(tokens, pos)
    if tok is None:
        return pos, False
    if tok[0] == "DOT":
        consume(tokens, pos, "DOT")
        pos += 1
        name_tok, pos = consume(tokens, pos, "IDENT")
        parts.append(("CLASS", name_tok[1]))
        return pos, True
    if tok[0] == "HASH":
        consume(tokens, pos, "HASH")
        pos += 1
        name_tok, pos = consume(tokens, pos, "IDENT")
        parts.append(("ID", name_tok[1]))
        return pos, True
    if tok[0] == "LBRACKET":
        consume(tokens, pos, "LBRACKET")
        pos += 1
        attr_name_tok, pos = consume(tokens, pos, "IDENT")
        attr_name = attr_name_tok[1]
        op_tok = peek(tokens, pos)
        if op_tok and op_tok[0] == "ATTR_OP":
            consume(tokens, pos, "ATTR_OP")
            pos += 1
            op = op_tok[1]
            value_tok, pos = consume(tokens, pos)
            value = value_tok[1].strip('"').strip("'")
            consume(tokens, pos, "RBRACKET")
            pos += 1
            parts.append(("ATTR", attr_name, op, value))
        else:
            consume(tokens, pos, "RBRACKET")
            pos += 1
            parts.append(("ATTR_EXISTS", attr_name))
        return pos, True
    if tok[0] == "PSEUDO":
        pseudo_tok, pos = consume(tokens, pos, "PSEUDO")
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
        return pos, True
    return pos, False


def _parse_simple_selector(tokens: list[tuple[str, str]], pos: int) -> tuple[list[tuple], int]:
    """Parse a simple selector (type + optional class/id/attr/pseudo parts)."""
    parts: list[tuple] = []

    tok = peek(tokens, pos)
    if tok and tok[0] == "IDENT":
        name_tok, pos = consume(tokens, pos, "IDENT")
        parts.append(("TYPE", name_tok[1]))
    elif tok and tok[0] == "STAR":
        consume(tokens, pos, "STAR")
        pos += 1
        parts.append(("UNIVERSAL",))

    while True:
        pos, keep_going = _simple_selector_part(tokens, pos, parts)
        if not keep_going:
            break

    return parts, pos


_AN_PLUS_B_RE = compile_bounded(r"^\s*([+-]?\d*)n(?:\s*([+-])\s*(\d+))?\s*$")
_INTEGER_RE = compile_bounded(r"^\s*([+-]?\d+)\s*$")


def _parse_an_plus_b(inner: str) -> tuple[int, int]:
    """Parse an :nth-child() An+B argument into (a, b); reject malformed input."""
    text = inner.strip()
    if text == "odd":
        return (2, 1)
    if text == "even":
        return (2, 2)
    integer = match_bounded(_INTEGER_RE, text, op="fullmatch")
    if integer:
        return (0, int(integer.group(1)))
    match = match_bounded(_AN_PLUS_B_RE, text, op="fullmatch")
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


def _parse_selector(tokens: list[tuple[str, str]], pos: int) -> tuple[SelectorChain, int]:
    """Parse a single selector chain (simple selectors separated by combinators)."""
    chain: SelectorChain = []
    while True:
        pos = skip_ws(tokens, pos)
        simple, pos = _parse_simple_selector(tokens, pos)
        if not simple:
            break
        pos = skip_ws(tokens, pos)
        combinator: str | None = None
        tok = peek(tokens, pos)
        if tok and tok[0] == "GREATER":
            consume(tokens, pos, "GREATER")
            pos += 1
            combinator = "child"
        elif tok and tok[0] == "PLUS":
            consume(tokens, pos, "PLUS")
            pos += 1
            combinator = "adjacent"
        elif tok is not None and tok[0] != "COMMA":
            combinator = "descendant"
        chain.append((simple, combinator))
        if combinator is None:
            break
    return chain, pos


def parse_selector_list(selector: str) -> list[SelectorChain]:
    """Parse a comma-separated selector list into selector chains.

    Each chain is a list of (simple_selector, combinator) pairs.
    The last pair in each chain has combinator None.
    """
    tokens = _tokenize(selector)
    pos = 0
    selectors: list[SelectorChain] = []
    while pos < len(tokens):
        chain, pos = _parse_selector(tokens, pos)
        selectors.append(chain)
        tok = peek(tokens, pos)
        if tok and tok[0] == "COMMA":
            consume(tokens, pos, "COMMA")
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
