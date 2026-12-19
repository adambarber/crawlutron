"""Fenced-block extraction and finite citation scans for the generated-document scripts."""

from __future__ import annotations

from collections import namedtuple


def bounds_or_problem(
    document: str, header: str, fence: str
) -> tuple[tuple[int, int], None] | tuple[None, str]:
    """The first fenced block's bounds, or a problem string on failure."""
    try:
        start = document.index(header)
    except ValueError:
        return None, f"missing {header!r}"
    try:
        opening = document.index(fence, start) + len(fence)
    except ValueError:
        return None, "fence is missing"
    try:
        closing = document.index(fence, opening)
    except ValueError:
        return None, "fence is missing"
    return (opening, closing), None


def fenced_body(document: str, header: str, fence: str) -> str | None:
    """The body of the first fenced block after ``header``, fence lines excluded.

    Returns ``None`` when the header or fence is not found.
    """
    bounds, _problem = bounds_or_problem(document, header, fence)
    return None if bounds is None else document[bounds[0] : bounds[1]].strip("\n")


def replace_fenced_body(document: str, header: str, fence: str, body: str) -> str | None:
    """``document`` with the first fenced block after ``header`` replaced by ``body``.

    Returns ``None`` when the header or fence is not found.
    """
    bounds, _problem = bounds_or_problem(document, header, fence)
    if bounds is None:
        return None
    return document[: bounds[0]] + "\n" + body.strip("\n") + "\n" + document[bounds[1] :]


#: One accepted ``symbol` (`path:line`)`` citation and its source span.
CitationMatch = namedtuple("CitationMatch", ("start", "end", "symbol", "location", "span"))
#: One ``*.py[:line[-end]]`` mention and its optional backticks.
MentionMatch = namedtuple("MentionMatch", ("start", "end", "location", "start_line", "end_line"))
#: An identifier token next to a path mention with its full matched text.
AdjacentToken = namedtuple("AdjacentToken", ("text", "name", "ticked"))


_LETTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")
_DIGITS = frozenset("0123456789")
_IDENT_START_CHARS = _LETTERS | {"_"}
_IDENT_CONTINUE_CHARS = _IDENT_START_CHARS | _DIGITS
_PATH_CHARS = _IDENT_CONTINUE_CHARS | {".", "/", "-"}
_BOUNDARY_BLOCKERS = _IDENT_CONTINUE_CHARS | {"=", "/", "."}


def _is_ident_start(char: str) -> bool:
    """Whether a character starts an ASCII identifier."""
    return char in _IDENT_START_CHARS


def _is_ident_continue(char: str) -> bool:
    """Whether a character continues an ASCII identifier."""
    return char in _IDENT_CONTINUE_CHARS


def _is_path_char(char: str) -> bool:
    """Whether a character belongs to a path mention body."""
    return char in _PATH_CHARS


def _is_mention_start(char: str) -> bool:
    """Whether a character starts a path mention."""
    return char in _IDENT_CONTINUE_CHARS


def _is_boundary_blocker(char: str) -> bool:
    """Whether a character blocks an adjacent-symbol boundary."""
    return char in _BOUNDARY_BLOCKERS


def _digits_end(text: str, index: int) -> int | None:
    """End of a non-empty decimal digit run at ``index``, or None."""
    cursor = index
    while cursor < len(text) and text[cursor].isdecimal():
        cursor += 1
    return cursor if cursor > index else None


def _parse_line_suffix(text: str, index: int) -> tuple[str, str, int] | None:
    """Parse optional ``:start[-end]``; None when a colon starts the suffix."""
    if index >= len(text) or text[index] != ":":
        return "", "", index
    start_end = _digits_end(text, index + 1)
    if start_end is None:
        return None
    start_text = text[index + 1 : start_end]
    end_text = ""
    cursor = start_end
    if cursor < len(text) and text[cursor] == "-":
        end_end = _digits_end(text, cursor + 1)
        if end_end is not None:
            end_text = text[cursor + 1 : end_end]
            cursor = end_end
    return start_text, end_text, cursor


def _citation_at(text: str, start: int) -> CitationMatch | None:
    """Parse one citation starting at a backtick ``start``, or None."""
    cursor = start + 1
    if cursor >= len(text) or not _is_ident_start(text[cursor]):
        return None
    symbol_start = cursor
    cursor += 1
    while cursor < len(text) and _is_ident_continue(text[cursor]):
        cursor += 1
    symbol = text[symbol_start:cursor]
    if cursor >= len(text) or text[cursor] != "`":
        return None
    cursor += 1
    whitespace_start = cursor
    while cursor < len(text) and text[cursor].isspace():
        cursor += 1
    if cursor == whitespace_start or cursor >= len(text) or text[cursor] != "(":
        return None
    cursor += 1
    if cursor >= len(text) or text[cursor] != "`":
        return None
    cursor += 1
    path_start = cursor
    while cursor < len(text) and _is_path_char(text[cursor]):
        cursor += 1
    if cursor - path_start < 4 or text[cursor - 3 : cursor] != ".py":
        return None
    location = text[path_start:cursor]
    if cursor >= len(text) or text[cursor] != ":":
        return None
    start_end = _digits_end(text, cursor + 1)
    if start_end is None:
        return None
    start_text = text[cursor + 1 : start_end]
    cursor = start_end
    end_text = ""
    if cursor < len(text) and text[cursor] == "-":
        end_end = _digits_end(text, cursor + 1)
        if end_end is None:
            return None
        end_text = text[cursor + 1 : end_end]
        cursor = end_end
    if cursor + 1 >= len(text) or text[cursor] != "`" or text[cursor + 1] != ")":
        return None
    span = (int(start_text),) if not end_text else (int(start_text), int(end_text))
    return CitationMatch(start, cursor + 2, symbol, location, span)


def scan_citations(text: str) -> list[CitationMatch]:
    """Every accepted citation in ``text`` in source order, non-overlapping."""
    matches: list[CitationMatch] = []
    cursor = 0
    while True:
        tick = text.find("`", cursor)
        if tick < 0:
            return matches
        match = _citation_at(text, tick)
        if match is None:
            cursor = tick + 1
            continue
        matches.append(match)
        cursor = match.end


def _mention_at(text: str, start: int, path_start: int, run_end: int) -> MentionMatch | None:
    """Parse one mention inside a precomputed path-char run ending at run_end."""
    py_end = -1
    for index in range(run_end - 3, path_start, -1):
        if text[index : index + 3] == ".py":
            py_end = index + 3
            break
    if py_end < 0:
        return None
    location = text[path_start:py_end]
    suffix = _parse_line_suffix(text, py_end)
    if suffix is None:
        cursor = py_end
        start_line = ""
        end_line = ""
    else:
        start_line, end_line, cursor = suffix
    if cursor < len(text) and text[cursor] == "`":
        cursor += 1
    return MentionMatch(start, cursor, location, start_line, end_line)


def scan_mentions(text: str) -> list[MentionMatch]:
    """Every path mention in ``text`` in source order, non-overlapping."""
    matches: list[MentionMatch] = []
    cursor = 0
    run_end = 0
    while cursor < len(text):
        path_start = cursor + 1 if text[cursor] == "`" else cursor
        if path_start >= len(text) or not _is_mention_start(text[path_start]):
            cursor += 1
            continue
        if path_start >= run_end:
            run_end = path_start
            while run_end < len(text) and _is_path_char(text[run_end]):
                run_end += 1
        match = _mention_at(text, cursor, path_start, run_end)
        if match is None:
            cursor = run_end
            continue
        matches.append(match)
        cursor = match.end
    return matches


def mention_findall(text: str) -> list[tuple[str, str, str]]:
    """Every mention as ``(location, start_line, end_line)`` tuples."""
    return [(match.location, match.start_line, match.end_line) for match in scan_mentions(text)]


def mention_finditer(text: str) -> list[MentionMatch]:
    """Every mention match record in source order."""
    return scan_mentions(text)


def _name_at(text: str, index: int) -> tuple[str, bool, int] | None:
    """Parse optional backtick-wrapped ASCII identifier at ``index``."""
    cursor = index
    ticked = cursor < len(text) and text[cursor] == "`"
    if ticked:
        cursor += 1
    if cursor >= len(text) or not _is_ident_start(text[cursor]):
        return None
    name_start = cursor
    cursor += 1
    while cursor < len(text) and _is_ident_continue(text[cursor]):
        cursor += 1
    name = text[name_start:cursor]
    if ticked:
        if cursor >= len(text) or text[cursor] != "`":
            return None
        cursor += 1
    if cursor < len(text) and _is_boundary_blocker(text[cursor]):
        return None
    return name, ticked, cursor


def _before_tail_end(text: str, cursor: int) -> int | None:
    """The ``$`` end of a before-window tail of at most 16 non-newline chars."""
    endings = [len(text)]
    if text.endswith("\n"):
        endings.append(len(text) - 1)
    for end in endings:
        if end < cursor or end - cursor > 16:
            continue
        if "\n" in text[cursor:end]:
            continue
        return end
    return None


def before_path_token(window: str) -> AdjacentToken | None:
    """The nearest identifier token before a path window, if any."""
    for start in range(len(window)):
        if start > 0 and _is_ident_continue(window[start - 1]):
            continue
        parsed = _name_at(window, start)
        if parsed is None:
            continue
        name, ticked, cursor = parsed
        end = _before_tail_end(window, cursor)
        if end is None:
            continue
        return AdjacentToken(window[start:end], name, ticked)
    return None


def after_path_token(window: str) -> AdjacentToken | None:
    """The nearest identifier token after a path window, if any."""
    limit = min(16, len(window))
    for prefix in range(limit + 1):
        if prefix > 0 and window[prefix - 1] == "\n":
            break
        parsed = _name_at(window, prefix)
        if parsed is None:
            continue
        name, ticked, cursor = parsed
        return AdjacentToken(window[:cursor], name, ticked)
    return None


def index_symbols(text: str) -> set[str]:
    """Every symbol cell ``| `symbol` |`` in an index table."""
    found: set[str] = set()
    cursor = 0
    while True:
        opener = text.find("| `", cursor)
        if opener < 0:
            return found
        content_start = opener + 3
        close_tick = text.find("`", content_start)
        if close_tick > content_start and text.startswith(" |", close_tick + 1):
            found.add(text[content_start:close_tick])
            cursor = close_tick + 3
            continue
        cursor = opener + 1
