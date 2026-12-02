"""CSS selector parser for schema-driven extraction.

Turns the supported selector subset (type, class, id, attribute, combinator and
pseudo selectors) into ``SelectorChain`` parts; matching lives in ``css_match``.
"""

from __future__ import annotations

from crawlutron_extract._select_common import (
    SelectorError,
    _consume,
    _emit_char,
    _peek,
    _scan_ident,
    _skip_ws,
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
