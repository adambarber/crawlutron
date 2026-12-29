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


#: Single-character tokens that map one-to-one to an emitted token kind.
_SINGLE_TOKEN_KINDS: dict[str, str] = {
    ".": "DOT",
    "#": "HASH",
    "[": "LBRACKET",
    "]": "RBRACKET",
    "(": "LPAREN",
    ")": "RPAREN",
    ",": "COMMA",
    ">": "GREATER",
    "+": "PLUS",
}
#: Characters that open a quoted string literal.
_QUOTE_CHARS = "'\""


def _emit_single(tokens: list[tuple[str, str]], c: str) -> None:
    """Emit a single-character token kind mapped from ``c``."""
    emit_char(tokens, _SINGLE_TOKEN_KINDS[c], c)


def _tokenize(selector: str) -> list[tuple[str, str]]:
    """Split a selector into tokens; unknown characters raise SelectorError."""
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(selector)
    while i < n:
        start = i
        i = _token_char(selector, i, n, tokens)
        # Structural guard: every iteration must consume at least one character,
        # or the tokenizer spins forever on the character at the cursor.
        if i == start:
            raise SelectorError("Tokenizer stalled on token", selector, selector[start])
    return tokens


def _token_char(selector: str, i: int, n: int, tokens: list[tuple[str, str]]) -> int:
    """Tokenize one character starting at ``i``; return the next index."""
    c = selector[i]
    if c.isspace():
        emit_char(tokens, "WS", " ")
        return i + 1
    if c in _SINGLE_TOKEN_KINDS:
        _emit_single(tokens, c)
        return i + 1
    if c in "^$*":
        return _token_attr_op_or_star(selector, i, n, tokens, c)
    if c == "=":
        return _token_equals(selector, i, n, tokens)
    if c in _QUOTE_CHARS:
        return _token_string(selector, i, n, tokens)
    if c == "/":
        tokens.append(("SLASH", "/"))
        return i + 1
    if c == ":":
        return _token_pseudo(selector, i, n, tokens)
    return _token_ident(selector, i, n, tokens)


def _token_attr_op_or_star(selector: str, i: int, n: int, tokens: list[tuple[str, str]], c: str) -> int:
    if i + 1 < n and selector[i + 1] == "=":
        tokens.append(("ATTR_OP", c + "="))
        return i + 2
    if c == "*":
        tokens.append(("STAR", "*"))
        return i + 1
    raise SelectorError("Untokenizable selector syntax", selector, selector[i])


def _token_equals(selector: str, i: int, n: int, tokens: list[tuple[str, str]]) -> int:
    if i + 1 < n and selector[i + 1] in "^$*":
        tokens.append(("ATTR_OP", selector[i : i + 2]))
        return i + 2
    emit_char(tokens, "ATTR_OP", "=")
    return i + 1


def _token_string(selector: str, i: int, n: int, tokens: list[tuple[str, str]]) -> int:
    j = _scan_string(selector, i, n)
    tokens.append(("STRING", selector[i:j]))
    return j


def _token_pseudo(selector: str, i: int, n: int, tokens: list[tuple[str, str]]) -> int:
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


def _token_ident(selector: str, i: int, n: int, tokens: list[tuple[str, str]]) -> int:
    j = scan_ident(selector, i, n, extra="-_")
    if j == i:
        raise SelectorError("Untokenizable selector syntax", selector, selector[i])
    tokens.append(("IDENT", selector[i:j]))
    return j


# Parser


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

    pos = _parse_simple_selector_parts(tokens, pos, parts)
    return parts, pos


def _parse_simple_selector_parts(tokens: list[tuple[str, str]], pos: int, parts: list[tuple]) -> int:
    """Parse the parts following a simple selector's head (class/id/attr/pseudo)."""
    while True:
        pos, keep_going = _handle_part(tokens, pos, parts)
        if not keep_going:
            break
    return pos


def _handle_part(tokens: list[tuple[str, str]], pos: int, parts: list[tuple]) -> tuple[int, bool]:
    """Handle one selector part at ``pos``; return (next pos, whether to continue)."""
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
            return pos, True
        consume(tokens, pos, "RBRACKET")
        pos += 1
        parts.append(("ATTR_EXISTS", attr_name))
        return pos, True
    if tok[0] == "PSEUDO":
        return _handle_pseudo(tokens, pos, parts)
    return pos, False


def _handle_pseudo(tokens: list[tuple[str, str]], pos: int, parts: list[tuple]) -> tuple[int, bool]:
    """Handle one pseudo-class part; return (next pos, whether to continue)."""
    pseudo_tok, pos = consume(tokens, pos, "PSEUDO")
    pseudo = pseudo_tok[1]
    if pseudo == ":first-child":
        parts.append(("PSEUDO_FIRST_CHILD",))
        return pos, True
    if pseudo == ":last-child":
        parts.append(("PSEUDO_LAST_CHILD",))
        return pos, True
    if pseudo.startswith(":nth-child("):
        inner = pseudo[len(":nth-child(") : -1]
        a, b = _parse_an_plus_b(inner)
        parts.append(("PSEUDO_NTH_CHILD", a, b))
        return pos, True
    if pseudo.startswith(":not("):
        inner = pseudo[len(":not(") : -1]
        inner_tokens = _tokenize(inner)
        inner_parts, inner_pos = _parse_simple_selector(inner_tokens, 0)
        if inner_pos < len(inner_tokens):
            raise SelectorError(f"Invalid :not() selector: {inner}")
        parts.append(("PSEUDO_NOT", inner_parts))
        return pos, True
    raise SelectorError(f"Unknown pseudo-class: {pseudo}")


def _parse_int_token(text: str) -> int | None:
    """Parse a full integer token (optional sign, decimal digits) or None."""
    if not text:
        return None
    index = 0
    sign = 1
    if text[index] in "+-":
        if text[index] == "-":
            sign = -1
        index += 1
    if index == len(text):
        return None
    digits = text[index:]
    if not digits or not all(ch.isdecimal() for ch in digits):
        return None
    return sign * int(digits)


def _parse_a_part(text: str) -> int | None:
    """Parse the A coefficient from an An+B token (before 'n')."""
    if text == "" or text == "+":
        return 1
    if text == "-":
        return -1
    index = 0
    sign = 1
    if text[index] in "+-":
        if text[index] == "-":
            sign = -1
        index += 1
    if index == len(text):
        return None
    digits = text[index:]
    if not all(ch.isdecimal() for ch in digits):
        return None
    return sign * int(digits)


def _parse_b_part(text: str) -> int | None:
    """Parse the B offset from an An+B token (after 'n')."""
    rest = text.strip()
    if rest == "":
        return 0
    sign_char = rest[0]
    if sign_char not in "+-":
        return None
    digits = rest[1:].strip()
    if not digits or not all(ch.isdecimal() for ch in digits):
        return None
    return int(sign_char + digits)


def _parse_an_plus_b(inner: str) -> tuple[int, int]:
    """Parse an :nth-child() An+B argument into (a, b); reject malformed input."""
    text = inner.strip()
    if text == "odd":
        return (2, 1)
    if text == "even":
        return (2, 2)
    integer = _parse_int_token(text)
    if integer is not None:
        return (0, integer)
    n_index = text.find("n")
    if n_index == -1:
        raise SelectorError(f":nth-child() argument {inner!r} is not a valid An+B form")
    a_value = _parse_a_part(text[:n_index])
    b_value = _parse_b_part(text[n_index + 1 :])
    if a_value is None or b_value is None:
        raise SelectorError(f":nth-child() argument {inner!r} is not a valid An+B form")
    return (a_value, b_value)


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
    """Validate a CSS selector; raise SelectorError if outside the supported subset.

    A blank selector matches nothing a caller could mean, so it is refused like a
    blank xpath instead of silently parsing to an empty chain.
    """
    if not selector or not selector.strip():
        raise SelectorError("Empty selector", selector)
    parse_selector_list(selector)
